# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A generate-soap delivery drafts a note at most once.

The queue can deliver the job again: a retry after a transient failure, or a
redelivery after its dispatch deadline while the first attempt is still
drafting. A delivery for a session an earlier attempt settled makes no model
call and writes no audit row; one that arrives while another attempt holds the
session answers 503, even on the final attempt, and leaves the session alone.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from app.models import SessionStatus, TherapySession, Transcript
from app.routes import _generate_soap_delivery as delivery
from app.routes import sessions as sessions_routes
from app.routes.sessions import GenerateSoapJob, _draft_in_process
from app.services import NoteService, SessionService
from app.services.note_generation_service import (
    MockNoteGenerationService,
    TransientNoteGenerationError,
)
from fastapi import HTTPException
from google.api_core.exceptions import AlreadyExists

from tests.patient_seeds import seed_patient

if TYPE_CHECKING:
    from app.repositories import (
        InMemoryNotesRepository,
        InMemoryPatientRepository,
        InMemoryTherapySessionRepository,
    )

FINAL_RETRY = "4"  # soap_generation_max_attempts defaults to 5


class _CountingGenerator(MockNoteGenerationService):
    def __init__(self, *, transient: bool = False) -> None:
        super().__init__()
        self.calls = 0
        self.transient = transient

    def generate_note(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        if self.transient:
            raise TransientNoteGenerationError("429")
        return super().generate_note(*args, **kwargs)


class _Harness:
    def __init__(
        self,
        sessions: InMemoryTherapySessionRepository,
        patients: InMemoryPatientRepository,
        notes: InMemoryNotesRepository,
        user_id: str,
    ) -> None:
        self.sessions = sessions
        self.user_id = user_id
        self.patient = seed_patient(patients, user_id)
        self.generator = _CountingGenerator()
        self.service = SessionService(sessions, patients, self.generator, NoteService(notes))
        self.audit = MagicMock()

    def seed(
        self,
        status: SessionStatus,
        stamp: datetime | None = None,
        *,
        queued_at: datetime | None = None,
        updated_at: datetime | None = None,
    ) -> TherapySession:
        now = datetime.now(UTC)
        queued_at = queued_at or now - timedelta(hours=1)
        return self.sessions.create(
            TherapySession(
                id=str(uuid.uuid4()),
                user_id=self.user_id,
                patient_id=self.patient.id,
                session_date=now,
                session_number=1,
                status=status,
                transcript=Transcript(format="txt", content="Therapist: Hello. Client: Hi."),
                created_at=queued_at,
                updated_at=updated_at,
                processing_started_at=stamp,
            )
        )

    def deliver(
        self, session: TherapySession, retry: str = "0", recheck: int = 0
    ) -> dict[str, str]:
        request = MagicMock()
        request.headers = {"X-CloudTasks-TaskRetryCount": retry}
        return sessions_routes.generate_soap_job(
            GenerateSoapJob(session_id=session.id, user_id=self.user_id, recheck=recheck),
            request,
            None,
            self.service,
            MagicMock(),
            self.audit,
        )


@pytest.fixture
def harness(
    mock_session_repo: InMemoryTherapySessionRepository,
    mock_repo: InMemoryPatientRepository,
    mock_notes_repo: InMemoryNotesRepository,
    mock_user_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> _Harness:
    # The tenant scoping in run_soap_generation_job is not what is under test.
    def _run(*, session_id: str, user_id: str, session_service: Any, **kw: Any) -> Any:
        return session_service.generate_session_note(session_id, user_id, **kw)

    monkeypatch.setattr(delivery, "run_soap_generation_job", _run)
    return _Harness(mock_session_repo, mock_repo, mock_notes_repo, mock_user_id)


@pytest.mark.parametrize("status", [SessionStatus.PENDING_REVIEW, SessionStatus.FAILED])
def test_a_settled_session_is_not_drafted_again(harness: _Harness, status: SessionStatus) -> None:
    session = harness.seed(status)

    assert harness.deliver(session) == {"status": f"already_{status.value}"}

    assert harness.generator.calls == 0
    harness.audit.log_note_action.assert_not_called()
    assert session.status == status


@pytest.mark.parametrize(
    "updated_at",
    [None, "edited"],  # "edited": the session was edited while its note drafts
)
def test_a_delivery_while_another_attempt_drafts_answers_503(
    harness: _Harness, updated_at: str | None
) -> None:
    now = datetime.now(UTC)
    held = now - timedelta(minutes=7)
    edited = now - timedelta(minutes=1) if updated_at else None
    session = harness.seed(SessionStatus.PROCESSING, stamp=held, updated_at=edited)

    with pytest.raises(HTTPException) as raised:
        harness.deliver(session, retry="3")

    assert raised.value.status_code == 503
    assert harness.generator.calls == 0
    assert session.status == SessionStatus.PROCESSING
    assert session.processing_started_at == held


@pytest.fixture
def queued(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    enqueue = MagicMock()
    monkeypatch.setattr(delivery, "enqueue", enqueue)
    return enqueue


@pytest.mark.parametrize("already_queued", [False, True])
def test_a_final_attempt_that_finds_a_hold_queues_a_check_for_when_it_ends(
    harness: _Harness, queued: MagicMock, already_queued: bool
) -> None:
    held = datetime.now(UTC) - timedelta(seconds=300)
    session = harness.seed(SessionStatus.PROCESSING, stamp=held)
    if already_queued:
        queued.side_effect = AlreadyExists("dup")

    assert harness.deliver(session, retry=FINAL_RETRY) == {"status": "recheck_queued"}

    assert harness.generator.calls == 0
    assert session.processing_started_at == held
    [call] = queued.call_args_list
    assert call.args[2] == {"session_id": session.id, "user_id": harness.user_id, "recheck": 1}
    assert call.kwargs["dedup_key"] == f"{session.id}-recheck-1"
    # The hold is the 900 s deadline plus 60 s; 300 s of it are spent.
    assert 660 <= call.kwargs["delay_seconds"] <= 666
    assert call.kwargs["dispatch_deadline_seconds"] == 900


def test_the_check_drafts_a_session_whose_holder_never_settled_it(
    harness: _Harness, queued: MagicMock
) -> None:
    expired = datetime.now(UTC) - timedelta(seconds=961)
    session = harness.seed(SessionStatus.PROCESSING, stamp=expired)

    assert harness.deliver(session, recheck=1) == {"status": "ok"}

    assert harness.generator.calls > 0
    assert session.status == SessionStatus.PENDING_REVIEW
    queued.assert_not_called()


@pytest.mark.parametrize("cause", ["cap", "enqueue_failed"])
def test_a_hold_nothing_will_check_is_reported(
    harness: _Harness, queued: MagicMock, caplog: pytest.LogCaptureFixture, cause: str
) -> None:
    session = harness.seed(SessionStatus.PROCESSING, stamp=datetime.now(UTC))
    recheck = delivery.MAX_HOLD_RECHECKS if cause == "cap" else 0
    if cause == "enqueue_failed":
        queued.side_effect = RuntimeError("queue down")

    with caplog.at_level(logging.ERROR, logger=delivery.logger.name):
        result = harness.deliver(session, retry=FINAL_RETRY, recheck=recheck)

    assert result == {"status": "held_unchecked"}
    assert queued.call_count == (0 if cause == "cap" else 1)
    [record] = [r for r in caplog.records if getattr(r, "event", None) == "session_audio_failure"]
    assert (record.levelno, record.stage) == (logging.ERROR, "note")  # type: ignore[attr-defined]


@pytest.mark.parametrize("stamp", ["none", "stale", "queue_time"])
def test_a_free_or_stale_session_is_taken_and_drafted_once(harness: _Harness, stamp: str) -> None:
    now = datetime.now(UTC)
    # "queue_time": the stamp older releases wrote when they queued the job.
    stamps = {"none": None, "stale": now - timedelta(hours=2), "queue_time": now}
    session = harness.seed(SessionStatus.PROCESSING, stamps[stamp], queued_at=now)

    assert harness.deliver(session) == {"status": "ok"}
    first = harness.generator.calls
    assert harness.deliver(session) == {"status": "already_pending_review"}

    assert first > 0
    assert harness.generator.calls == first
    assert session.status == SessionStatus.PENDING_REVIEW
    harness.audit.log_note_action.assert_called_once()


def test_a_transient_failure_frees_the_session_for_the_retry(harness: _Harness) -> None:
    session = harness.seed(SessionStatus.PROCESSING)
    harness.generator.transient = True

    with pytest.raises(HTTPException):
        harness.deliver(session)
    assert session.status == SessionStatus.PROCESSING
    assert session.processing_started_at is None

    harness.generator.transient = False
    assert harness.deliver(session, retry="1") == {"status": "ok"}


def test_each_attempt_logs_one_line_of_ids(
    harness: _Harness, caplog: pytest.LogCaptureFixture
) -> None:
    drafted = harness.seed(SessionStatus.PROCESSING)
    leased = harness.seed(SessionStatus.PROCESSING, stamp=datetime.now(UTC))

    with caplog.at_level(logging.INFO, logger=delivery.logger.name):
        harness.deliver(drafted)
        harness.deliver(drafted, retry="1")
        with pytest.raises(HTTPException):
            harness.deliver(leased, retry="2")

    lines = [r.getMessage() for r in caplog.records if "generate-soap attempt" in r.getMessage()]
    assert [line.split(" duration_s=")[0] for line in lines] == [
        f"generate-soap attempt: session={drafted.id} retry=0 recheck=0 outcome=drafted",
        f"generate-soap attempt: session={drafted.id} retry=1 recheck=0 outcome=skipped_done",
        f"generate-soap attempt: session={leased.id} retry=2 recheck=0 outcome=skipped_leased",
    ]


@pytest.mark.parametrize(
    ("status", "stamp", "drafts"),
    [
        (SessionStatus.PENDING_REVIEW, None, False),
        (SessionStatus.PROCESSING, "live", False),
        (SessionStatus.PROCESSING, None, True),
    ],
)
def test_the_in_process_draft_takes_the_same_guard(
    harness: _Harness,
    monkeypatch: pytest.MonkeyPatch,
    status: SessionStatus,
    stamp: str | None,
    drafts: bool,
) -> None:
    session = harness.seed(status, stamp=datetime.now(UTC) if stamp == "live" else None)
    monkeypatch.setattr(sessions_routes, "resolve_tenant_schema_for_user", lambda _uid: "p")
    monkeypatch.setattr(sessions_routes, "tenant_db_session", lambda *_a: MagicMock())
    monkeypatch.setattr(sessions_routes, "get_worker_session_service", lambda _g: harness.service)
    monkeypatch.setattr(sessions_routes, "get_user_repository", MagicMock)
    monkeypatch.setattr(sessions_routes, "get_audit_service", MagicMock)
    job = GenerateSoapJob(session_id=session.id, user_id=harness.user_id)

    if stamp == "live":
        with pytest.raises(HTTPException):
            _draft_in_process(job, MagicMock(headers={}), harness.generator)
    else:
        _draft_in_process(job, MagicMock(headers={}), harness.generator)

    assert (harness.generator.calls > 0) is drafts


# --- The dispatch deadline -------------------------------------------------------


@pytest.mark.parametrize("deadline", [900, None])
def test_the_task_carries_a_deadline_only_when_given(
    monkeypatch: pytest.MonkeyPatch, deadline: int | None
) -> None:
    from app.services import cloud_tasks_service

    client = MagicMock()
    monkeypatch.setattr(cloud_tasks_service, "_cloud_tasks_client", lambda: client)
    monkeypatch.setattr(
        cloud_tasks_service,
        "get_settings",
        lambda: SimpleNamespace(
            is_development=False,
            gcp_project_id="p",
            transcription_queue_location="us-central1",
            transcription_backend_callback_url="https://backend",
        ),
    )

    cloud_tasks_service.enqueue_cloud_task(
        "q", "/api/internal/jobs/generate-soap", {}, dispatch_deadline_seconds=deadline
    )

    task = client.create_task.call_args.kwargs["task"]
    assert ("dispatch_deadline" in task) is (deadline is not None)
    if deadline is not None:
        assert task.dispatch_deadline == timedelta(seconds=deadline)


def _settings_with_deadline(seconds: int) -> Any:
    from app.settings import get_settings

    return get_settings().model_copy(update={"soap_generation_dispatch_deadline_seconds": seconds})


def test_both_upload_routes_enqueue_with_the_deadline_setting(
    client: Any,
    harness: _Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sessions_routes, "get_settings", lambda: _settings_with_deadline(777))
    enqueue = MagicMock()
    monkeypatch.setattr(sessions_routes, "enqueue", enqueue)
    existing = harness.seed(SessionStatus.RECORDING_COMPLETE)

    uploaded = client.post(
        f"/api/patients/{harness.patient.id}/sessions/upload",
        json={
            "patient_id": harness.patient.id,
            "session_date": "2026-10-05T14:00:00",
            "transcript": {"format": "txt", "content": "[00:01] Therapist: Hello"},
        },
    )
    added = client.post(
        f"/api/sessions/{existing.id}/transcript",
        json={"format": "txt", "content": "[00:01] Therapist: Hello"},
    )

    assert (uploaded.status_code, added.status_code) == (202, 202)
    assert [c.args[1] for c in enqueue.call_args_list] == ["/api/internal/jobs/generate-soap"] * 2
    assert [c.kwargs["dispatch_deadline_seconds"] for c in enqueue.call_args_list] == [777, 777]


def test_a_finished_recording_enqueues_with_the_deadline_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.routes import internal_transcription as it

    session = MagicMock(id="s1", status=SessionStatus.PROCESSING)
    repo = MagicMock()
    repo.get.return_value = session
    for name in ("create_standalone_session", "publish_request_session", "arm_current_user_id"):
        monkeypatch.setattr(it, name, MagicMock())
    monkeypatch.setattr(it, "restore_request_session", MagicMock())
    monkeypatch.setattr(it, "_resolve_schema_for_user", lambda _uid: None)
    monkeypatch.setattr(it, "get_session_repository", lambda: repo)
    monkeypatch.setattr(it, "get_patient_repository", MagicMock)
    monkeypatch.setattr(it, "get_notes_repository", MagicMock)
    monkeypatch.setattr(it, "get_settings", lambda: _settings_with_deadline(777))
    enqueue = MagicMock()
    monkeypatch.setattr(it, "enqueue_cloud_task", enqueue)

    it.process_transcription_result(session_id="s1", user_id="u1", transcript_content="hi")

    assert enqueue.call_args.kwargs["endpoint_path"] == "/api/internal/jobs/generate-soap"
    assert enqueue.call_args.kwargs["dispatch_deadline_seconds"] == 777
