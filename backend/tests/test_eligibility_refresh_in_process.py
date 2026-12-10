# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The local stack has no task queue, so its refresh's collect chain runs on timers here."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, ClassVar
from unittest.mock import MagicMock

import pytest
from app.routes import eligibility_refresh as routes
from app.settings import get_settings

from tests.test_eligibility_refresh_routes import (  # noqa: F401 — a fixture, used by name
    _TASK,
    _started,
    harness,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_NEXT = "eligibility-refresh-run-1-1-submitted-1"


class _Timer:
    """``threading.Timer`` that records its delay and runs at ``start``, synchronously."""

    def __init__(self, interval: float, function: Callable[..., None], args: tuple[Any, ...]):
        self.interval, self.function, self.args = interval, function, args
        self.daemon = False

    def start(self) -> None:
        _Timer.armed.append((self.interval, self.args[1]))
        self.function(*self.args)

    armed: ClassVar[list[tuple[float, str]]] = []


@pytest.fixture
def local_stack(monkeypatch: pytest.MonkeyPatch, harness: dict[str, Any]) -> dict[str, Any]:  # noqa: F811
    """The start route on a development stack whose clearinghouse is the stand-in."""
    settings = get_settings()
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "clearinghouse_base_url", "http://fake-clearinghouse:8080")
    monkeypatch.setattr(routes, "_in_process_names", set())
    monkeypatch.setattr(routes.threading, "Timer", _Timer)
    monkeypatch.setattr(_Timer, "armed", [])
    enqueued: list[dict[str, Any]] = []
    _started(monkeypatch, lambda *_a, **kw: enqueued.append(kw))
    names = iter([_TASK, _NEXT])
    monkeypatch.setattr(routes, "next_collect", lambda *_a, **_kw: (next(names), 120))
    monkeypatch.setattr(routes, "resolve_tenant_for_user", lambda _u: ("practice-1", "practice_x"))
    tenant_session = MagicMock()

    @contextmanager
    def tenant_db_session(_schema: str, _user_id: str) -> Iterator[MagicMock]:
        yield tenant_session

    monkeypatch.setattr(routes, "tenant_db_session", tenant_db_session)
    users = MagicMock()
    users.get.return_value = MagicMock(id="user-1")
    for name in ("get_patient_coverage_repository", "get_payer_repository"):
        monkeypatch.setattr(routes, name, MagicMock())
    monkeypatch.setattr(routes, "get_patient_repository", MagicMock())
    monkeypatch.setattr(routes, "get_user_repository", lambda: users)
    monkeypatch.setattr(routes, "get_audit_service", MagicMock())
    for name in (
        "clearinghouse_client_for_practice",
        "load_billing_identity",
        "set_tenant_schema",
        "arm_current_user_id",
        "get_db_session",
    ):
        monkeypatch.setattr(routes, name, MagicMock())
    return harness | {"enqueued": enqueued, "settings": settings}


def _collect_answers(monkeypatch: pytest.MonkeyPatch, *states: str) -> list[str | None]:
    """Each collect answers the next of ``states``; returns the task names it was delivered as."""
    answers = iter(states)
    delivered: list[str | None] = []

    def collect(*_a: Any, delivered_as: str | None) -> tuple[str, list[Any]]:
        delivered.append(delivered_as)
        return next(answers), []

    monkeypatch.setattr(routes, "collect", collect)
    return delivered


def test_a_started_run_collects_to_the_end_with_no_queue(
    local_stack: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    delivered = _collect_answers(monkeypatch, "waiting", "complete")
    resp = local_stack["client"].post("/api/eligibility/refresh-runs")
    assert resp.status_code == 201
    assert delivered == [_TASK, _NEXT]
    assert _Timer.armed == [(2, _TASK), (2, _NEXT)]
    assert local_stack["enqueued"] == []


def test_the_run_is_committed_before_its_timer_is_armed(
    local_stack: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    session = MagicMock()
    session.commit.side_effect = lambda: order.append("commit")
    monkeypatch.setattr(_Timer, "start", lambda _self: order.append("arm"))
    monkeypatch.setattr(routes, "next_collect", lambda *_a, **_kw: (_TASK, 120))
    routes._schedule_collect(session, "run-1", "user-1", MagicMock())
    assert order == ["commit", "arm"]


def test_a_second_schedule_for_the_same_state_arms_no_second_timer(
    local_stack: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_Timer, "start", lambda self: _Timer.armed.append((0, self.args[1])))
    monkeypatch.setattr(routes, "next_collect", lambda *_a, **_kw: (_TASK, 120))
    for _ in range(2):
        routes._schedule_collect(MagicMock(), "run-1", "user-1", MagicMock())
    assert _Timer.armed == [(0, _TASK)]


def test_a_failed_in_process_collect_is_logged_and_ends_the_chain(
    local_stack: dict[str, Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("vendor double down")

    monkeypatch.setattr(routes, "collect", broken)
    resp = local_stack["client"].post("/api/eligibility/refresh-runs")
    assert resp.status_code == 201
    assert [r.message for r in caplog.records if "in_process_collect_failed" in r.message] == [
        "eligibility_refresh_in_process_collect_failed run_id=run-1"
    ]
    assert [name for _, name in _Timer.armed] == [_TASK]


@pytest.mark.parametrize(
    ("environment", "stand_in"),
    [("production", "http://fake-clearinghouse:8080"), ("development", None)],
)
def test_elsewhere_a_start_only_enqueues(
    local_stack: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    environment: str,
    stand_in: str | None,
) -> None:
    monkeypatch.setattr(local_stack["settings"], "environment", environment)
    monkeypatch.setattr(local_stack["settings"], "clearinghouse_base_url", stand_in)
    delivered = _collect_answers(monkeypatch)
    resp = local_stack["client"].post("/api/eligibility/refresh-runs")
    assert resp.status_code == 201
    assert [q["dedup_key"] for q in local_stack["enqueued"]] == [_TASK]
    assert (_Timer.armed, delivered) == ([], [])
