# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who may start a refresh, what a second start gets, and how the worker keeps a run
moving or closes it. The run itself is proven on a real schema in
``tests_integration/api/test_eligibility_refresh.py``."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from app.api_errors import register_exception_handlers
from app.auth.service import (
    TenantContext,
    get_current_user,
    get_tenant_context,
    require_active_subscription,
    require_baa_acceptance,
    require_cloud_tasks_invoker,
)
from app.claims.eligibility import EligibilityNotPossibleError
from app.claims.eligibility_refresh import RefreshRunOpenError
from app.db import get_db_session
from app.models import User
from app.repositories import (
    get_patient_coverage_repository,
    get_patient_repository,
    get_payer_repository,
    get_user_repository,
)
from app.repositories.audit import InMemoryAuditRepository
from app.routes import coverage as coverage_routes
from app.routes import eligibility_refresh as routes
from app.services import AuditService, get_audit_service
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _user(user_id: str, email: str) -> User:
    now = datetime.now(UTC)
    return User(id=user_id, email=email, name="Clinician", created_at=now, baa_accepted_at=now)


_OWNER = _user("user-1", "therapist@example.com")
_COLLEAGUE = _user("user-2", "colleague@example.com")


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(routes.router)
    acting = {"user": _OWNER}
    app.dependency_overrides[require_baa_acceptance] = lambda: acting["user"]
    app.dependency_overrides[require_active_subscription] = lambda: acting["user"]
    app.dependency_overrides[get_current_user] = lambda: acting["user"]
    app.dependency_overrides[get_tenant_context] = lambda: TenantContext(
        user_id="user-1", practice_id="practice-1", practice_schema="practice_x"
    )
    practice_session = MagicMock()
    practice_session.get.return_value = SimpleNamespace(
        id="practice-1", owner_email="therapist@example.com", schema_name="practice_x"
    )
    monkeypatch.setattr(
        "app.auth.service._resolve_practice", lambda *_a: ("practice-1", "practice_x")
    )
    monkeypatch.setattr("app.db.get_db_session", lambda: practice_session)
    app.dependency_overrides[get_db_session] = lambda: practice_session
    stub = MagicMock()
    for dep in (get_payer_repository, get_patient_coverage_repository, get_patient_repository):
        app.dependency_overrides[dep] = lambda: stub
    app.dependency_overrides[get_audit_service] = lambda: AuditService(InMemoryAuditRepository())
    app.dependency_overrides[coverage_routes.get_clearinghouse_client] = lambda: stub
    app.dependency_overrides[coverage_routes.get_billing_identity] = lambda: stub
    started: list[str] = []

    def start_run(*_args: Any) -> Any:
        started.append("start")
        raise RefreshRunOpenError

    monkeypatch.setattr(routes, "start_run", start_run)
    return {"client": TestClient(app), "acting": acting, "started": started}


def test_a_clinician_who_is_not_an_admin_gets_403_and_nothing_starts(
    harness: dict[str, Any],
) -> None:
    harness["acting"]["user"] = _COLLEAGUE
    resp = harness["client"].post("/api/eligibility/refresh-runs")
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "NOT_PRACTICE_ADMIN"
    assert harness["started"] == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/api/eligibility/refresh-runs"),
        ("get", "/api/eligibility/refresh-runs/run-1"),
        ("post", "/api/eligibility/refresh-runs/run-1/recheck"),
    ],
)
def test_a_plain_clinician_can_neither_start_nor_read_nor_recheck(
    harness: dict[str, Any], method: str, path: str
) -> None:
    harness["acting"]["user"] = _COLLEAGUE
    resp = getattr(harness["client"], method)(path)
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "NOT_PRACTICE_ADMIN"


def test_a_practice_admin_who_is_not_the_owner_may_start(
    harness: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    admins = MagicMock()
    admins.is_admin.side_effect = lambda user_id: user_id == _COLLEAGUE.id
    monkeypatch.setattr("app.repositories.get_practice_admin_repository", lambda: admins)
    harness["acting"]["user"] = _COLLEAGUE
    resp = harness["client"].post("/api/eligibility/refresh-runs")
    assert resp.status_code == 409  # reached the engine, which the harness stubs to "open"
    assert harness["started"] == ["start"]


def test_a_second_start_while_a_run_is_open_is_409(harness: dict[str, Any]) -> None:
    resp = harness["client"].post("/api/eligibility/refresh-runs")
    assert resp.status_code == 409
    assert harness["started"] == ["start"]


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The collect job, with the engine and the queue replaced by recorders."""
    app = FastAPI()
    app.include_router(routes.jobs_router)
    app.dependency_overrides[require_cloud_tasks_invoker] = lambda: None
    stub = MagicMock()
    for dep in (get_payer_repository, get_patient_coverage_repository, get_patient_repository):
        app.dependency_overrides[dep] = lambda: stub
    users = MagicMock()
    users.get.return_value = _OWNER
    app.dependency_overrides[get_user_repository] = lambda: users
    app.dependency_overrides[get_audit_service] = lambda: AuditService(InMemoryAuditRepository())
    monkeypatch.setattr(routes, "resolve_tenant_for_user", lambda _u: ("practice-1", "practice_x"))
    monkeypatch.setattr(routes, "get_db_session", MagicMock)
    for name in ("set_tenant_schema", "arm_current_user_id", "clearinghouse_client_for_practice"):
        monkeypatch.setattr(routes, name, MagicMock())
    monkeypatch.setattr(routes, "load_billing_identity", MagicMock())
    monkeypatch.setattr(routes, "collect_delay_seconds", lambda *_a: 240)
    queued: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "app.jobs.task_queue.enqueue",
        lambda _q, _p, payload, **kw: queued.append(payload | kw),
    )
    failed: list[str] = []
    monkeypatch.setattr(routes, "fail_run", lambda _s, run_id, _now, _why: failed.append(run_id))
    return {"client": TestClient(app), "users": users, "queued": queued, "failed": failed}


_JOB = {"run_id": "run-1", "user_id": "user-1"}


def test_a_pass_still_running_queues_the_next_poll_and_answers_200(
    worker: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routes, "collect", lambda *_a: ("waiting", []))
    resp = worker["client"].post("/api/internal/jobs/collect-eligibility-refresh", json=_JOB)
    assert (resp.status_code, resp.json()) == (200, {"status": "waiting"})
    assert worker["queued"] == [_JOB | {"delay_seconds": 240}]


def test_a_run_whose_admin_left_is_failed_not_left_open(worker: dict[str, Any]) -> None:
    worker["users"].get.return_value = None
    resp = worker["client"].post("/api/internal/jobs/collect-eligibility-refresh", json=_JOB)
    assert resp.json() == {"status": "unknown_user"}
    assert (worker["failed"], worker["queued"]) == (["run-1"], [])


def test_a_practice_that_can_no_longer_ask_has_its_run_failed(
    worker: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def cannot_ask(*_a: Any) -> Any:
        raise EligibilityNotPossibleError("no clearinghouse account")

    monkeypatch.setattr(routes, "collect", cannot_ask)
    resp = worker["client"].post("/api/internal/jobs/collect-eligibility-refresh", json=_JOB)
    assert resp.json() == {"status": "skipped"}
    assert (worker["failed"], worker["queued"]) == (["run-1"], [])
