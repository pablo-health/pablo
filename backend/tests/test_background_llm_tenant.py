# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Model calls made off-request carry the practice id in their usage record.

The ``llm_call`` usage line is what a cost report sums per practice. On a
request the practice is bound by the auth chain; a background job has no such
chain, so each entry point below must bind it once it knows the practice. Each
test runs one entry point with a model call inside it and reads the record the
way the log sink receives it: formatted at emit time, from the context the call
ran in.
"""

from __future__ import annotations

import contextvars
import json
import logging
from contextlib import nullcontext
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import pytest
from app.jobs import hipaa_log_review, log_review_practice
from app.logging_config import (
    JSONFormatter,
    bind_log_tenant_id,
    current_log_tenant_id,
    log_tenant_scope,
    tenant_id_var,
)
from app.routes import note_redraft, session_dictations, sessions
from app.routes.note_redraft import RedraftNoteJob
from app.routes.session_dictations import SessionDictationJob
from app.routes.sessions import GenerateSoapJob
from app.services import llm_telemetry, session_generation_worker
from app.services.llm_telemetry import LLMSpanRequest, llm_span

from .test_hipaa_log_review import _DAY

if TYPE_CHECKING:
    from collections.abc import Iterator

PRACTICE_ID = "practice-42"


class _UsageLines(logging.Handler):
    """Formats each usage record as it is emitted, as the log sink does."""

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.setFormatter(JSONFormatter())
        self.lines: list[dict[str, Any]] = []

    def emit(self, record: logging.LogRecord) -> None:
        if record.getMessage() == llm_telemetry.USAGE_LOG_MESSAGE:
            self.lines.append(json.loads(self.format(record)))


@pytest.fixture
def usage_lines() -> Iterator[list[dict[str, Any]]]:
    handler = _UsageLines()
    telemetry_logger = logging.getLogger(llm_telemetry.__name__)
    level = telemetry_logger.level
    telemetry_logger.addHandler(handler)
    telemetry_logger.setLevel(logging.INFO)
    try:
        with log_tenant_scope():
            # Start unbound: a test that calls the auth chain directly leaves
            # its practice bound, with no request to unbind it.
            tenant_id_var.set(None)
            yield handler.lines
    finally:
        telemetry_logger.removeHandler(handler)
        telemetry_logger.setLevel(level)


def _model_call(*_args: Any, **_kwargs: Any) -> None:
    with llm_span(LLMSpanRequest(operation="structured", model="test-model")):
        pass


@pytest.fixture
def practice_resolves() -> Iterator[None]:
    """The platform lookup a worker makes, answering with one practice."""
    db = MagicMock()
    db.get.return_value = SimpleNamespace(email="owner@example.test")
    standalone = MagicMock()
    standalone.return_value.__enter__.return_value = db
    with (
        patch("app.db.create_standalone_session", standalone),
        patch(
            "app.auth.service._resolve_practice",
            return_value=(PRACTICE_ID, "practice_abc"),
        ),
    ):
        yield


class TestTheWorkerResolver:
    def test_resolving_a_jobs_practice_binds_it(
        self, practice_resolves: None, usage_lines: list[dict[str, Any]]
    ) -> None:
        session_generation_worker.resolve_tenant_for_user("u-1")
        _model_call()
        assert [line.get("tenant_id") for line in usage_lines] == [PRACTICE_ID]

    def test_a_user_with_no_practice_binds_nothing(self, usage_lines: list[dict[str, Any]]) -> None:
        with (
            patch("app.db.create_standalone_session"),
            patch("app.auth.service._resolve_practice", return_value=None),
        ):
            session_generation_worker.resolve_tenant_for_user("u-1")
        assert current_log_tenant_id() is None


def test_the_queued_note_draft(
    practice_resolves: None,
    usage_lines: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("get_db_session", "set_tenant_schema", "arm_current_user_id"):
        monkeypatch.setattr(session_generation_worker, name, MagicMock())
    service = MagicMock()

    def _generate(**_kwargs: Any) -> tuple[Any, Any, Any]:
        _model_call()
        return (MagicMock(), MagicMock(), MagicMock())

    service.generate_session_note.side_effect = _generate

    session_generation_worker.run_soap_generation_job(
        session_id="s-1", user_id="u-1", session_service=service
    )

    assert [line.get("tenant_id") for line in usage_lines] == [PRACTICE_ID]


# The in-process stand-ins for the queued jobs, where no queue delivers them:
# (module, entry point, the job it runs, the service getters it calls, a job).
_IN_PROCESS = [
    pytest.param(
        sessions,
        "_draft_in_process",
        "generate_soap_job",
        ("get_worker_session_service",),
        GenerateSoapJob(session_id="s-1", user_id="u-1"),
        id="note-draft",
    ),
    pytest.param(
        session_dictations,
        "_run_in_process",
        "session_dictation_job",
        ("get_worker_session_dictation_service", "get_worker_proposal_step"),
        SessionDictationJob(dictation_id="d-1", user_id="u-1", keep_edits=False),
        id="dictation",
    ),
    pytest.param(
        note_redraft,
        "_run_redraft_in_process",
        "redraft_note_job",
        ("get_worker_note_redraft_service", "get_worker_proposal_step"),
        RedraftNoteJob(session_id="s-1", user_id="u-1", keep_edits=False),
        id="redraft",
    ),
]


@pytest.mark.parametrize(("module", "entry", "job_fn", "getters", "job"), _IN_PROCESS)
def test_an_in_process_job(
    module: Any,
    entry: str,
    job_fn: str,
    getters: tuple[str, ...],
    job: Any,
    practice_resolves: None,
    usage_lines: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module, "tenant_db_session", lambda *_: nullcontext())
    monkeypatch.setattr(module, job_fn, _model_call)
    for name in (*getters, "get_user_repository", "get_audit_service"):
        monkeypatch.setattr(module, name, MagicMock())

    # Each runs in a context of its own, as its caller schedules it.
    contextvars.Context().run(getattr(module, entry), job, MagicMock(), MagicMock())

    assert [line.get("tenant_id") for line in usage_lines] == [PRACTICE_ID]
    assert current_log_tenant_id() is None


class TestTheScheduledLogReview:
    def _payload(self) -> dict[str, Any]:
        registry = MagicMock()
        registry.execute.return_value.first.return_value = SimpleNamespace(
            id=PRACTICE_ID,
            name="Quiet Pines Counseling",
            owner_email="owner@example.test",
            is_pentest=False,
            deleted_at=None,
        )
        log_review_practice.practice_record(registry, "practice_abc")
        return {
            "summary": {"total_entries": 3, "entries_sent": 3, "needs_model_review": True},
            "user_aggregates": [],
        }

    def _review(self) -> None:
        with (
            patch.object(
                hipaa_log_review, "_load_review_payload", side_effect=lambda *_: self._payload()
            ),
            patch.object(
                hipaa_log_review,
                "_ask_model",
                side_effect=lambda *_a, **_k: _model_call() or "Severity: LOW\n",
            ),
            patch.object(hipaa_log_review, "report_header", return_value=""),
            patch.object(hipaa_log_review, "_write_report", return_value="stdout://r"),
        ):
            hipaa_log_review._review_tenant(
                practice_schema="practice_abc", window=_DAY, review_mode="daily", gcs_bucket=None
            )

    def test_the_model_call_names_the_practice_under_review(
        self, usage_lines: list[dict[str, Any]]
    ) -> None:
        self._review()
        assert [line.get("tenant_id") for line in usage_lines] == [PRACTICE_ID]

    def test_the_next_practice_does_not_inherit_it(self, usage_lines: list[dict[str, Any]]) -> None:
        bind_log_tenant_id("practice-before")
        self._review()
        assert current_log_tenant_id() == "practice-before"
