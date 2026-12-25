# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who may start a refresh, what a second start gets, and how the worker keeps a run
moving or closes it. The run itself is proven on a real schema in
``tests_integration/api/test_eligibility_refresh.py``."""

from __future__ import annotations

import logging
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
from app.claims.clearinghouse import (
    ClearinghouseAccessDeniedError,
    ClearinghouseError,
    ClearinghouseNotFoundError,
    ClearinghouseNotProvisionedError,
    ClearinghouseRateLimitedError,
    ClearinghouseTransactionSettingError,
    ClearinghouseUnavailableError,
    ClearinghouseValidationError,
)
from app.claims.eligibility import EligibilityNotPossibleError
from app.claims.eligibility_refresh import (
    Disclosure,
    RefreshInterruptedError,
    RefreshRunOpenError,
)
from app.db import get_db_session
from app.models import User
from app.models.coverage import PatientCoverage
from app.models.eligibility_refresh import (
    RefreshReportResponse,
    RefreshReportRow,
    RefreshRunResponse,
)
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
from google.api_core.exceptions import AlreadyExists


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
        id="practice-1",
        owner_user_id=None,
        owner_email="therapist@example.com",
        schema_name="practice_x",
    )
    monkeypatch.setattr(
        "app.auth.service._resolve_practice", lambda *_a: ("practice-1", "practice_x")
    )
    monkeypatch.setattr("app.db.get_db_session", lambda: practice_session)
    app.dependency_overrides[get_db_session] = lambda: practice_session
    stub = MagicMock()
    for dep in (get_payer_repository, get_patient_coverage_repository, get_patient_repository):
        app.dependency_overrides[dep] = lambda: stub
    audit_repo = InMemoryAuditRepository()
    app.dependency_overrides[get_audit_service] = lambda: AuditService(audit_repo)
    app.dependency_overrides[coverage_routes.get_clearinghouse_client] = lambda: stub
    app.dependency_overrides[coverage_routes.get_billing_identity] = lambda: stub
    started: list[str] = []

    def start_run(*_args: Any) -> Any:
        started.append("start")
        raise RefreshRunOpenError

    monkeypatch.setattr(routes, "start_run", start_run)
    return {
        "client": TestClient(app),
        "acting": acting,
        "started": started,
        "audit": audit_repo,
    }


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
        ("get", "/api/eligibility/refresh-runs/run-1/report"),
        ("get", "/api/eligibility/refresh-runs/latest"),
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


def _report(*patient_ids: str) -> RefreshReportResponse:
    started = datetime(2027, 1, 4, tzinfo=UTC)
    rows = [
        RefreshReportRow(
            patient_id=pid,
            first_name="Client",
            last_name="One",
            group="coverage_ended",
            also=[],
            answered_by="primary",
            answered_service_type="MH",
            checked_at=started,
            plan_name=None,
            plan_on_file=None,
            copay_cents=None,
            coinsurance_pct=None,
            deductible_remaining_cents=None,
            carveout_name=None,
            error_code=None,
            error_detail=None,
        )
        for pid in patient_ids
    ]
    return RefreshReportResponse(
        run_id="run-1",
        started_at=started,
        finished_at=started,
        clients_checked=len(rows),
        check_count=len(rows),
        needs_action=len(rows),
        rows=rows,
    )


def test_the_report_audits_each_client_it_shows_and_logs_only_counts(
    harness: dict[str, Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(routes, "report_view", lambda _s, _id: _report("pat-a", "pat-b"))
    with caplog.at_level(logging.INFO, logger=routes.logger.name):
        resp = harness["client"].get("/api/eligibility/refresh-runs/run-1/report")
    assert resp.status_code == 200
    assert [r["patient_id"] for r in resp.json()["rows"]] == ["pat-a", "pat-b"]
    audited = [(e.action, e.resource_id, e.changes, e.via) for e in harness["audit"].all()]
    assert audited == [
        (
            "patient_coverage_viewed",
            p,
            {"run_id": "run-1", "report_group": "coverage_ended"},
            "list",
        )
        for p in ("pat-a", "pat-b")
    ]
    assert "Client" not in caplog.text
    assert "pat-a" not in caplog.text


def test_the_report_of_a_run_still_open_is_409_and_of_no_run_404(
    harness: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def still_running(_s: object, _id: str) -> None:
        raise RefreshRunOpenError

    monkeypatch.setattr(routes, "report_view", still_running)
    resp = harness["client"].get("/api/eligibility/refresh-runs/run-1/report")
    assert (resp.status_code, resp.json()["detail"]) == (409, routes._STILL_RUNNING)
    monkeypatch.setattr(routes, "report_view", lambda _s, _id: None)
    assert harness["client"].get("/api/eligibility/refresh-runs/run-1/report").status_code == 404


def test_latest_is_null_before_the_first_run(
    harness: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routes, "latest_run_id", lambda _s: None)
    resp = harness["client"].get("/api/eligibility/refresh-runs/latest")
    assert (resp.status_code, resp.json()) == (200, None)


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
    order: list[str] = []
    session = MagicMock()
    session.commit.side_effect = lambda: order.append("commit")
    session.rollback.side_effect = lambda: order.append("rollback")
    monkeypatch.setattr(routes, "get_db_session", lambda: session)
    for name in ("set_tenant_schema", "arm_current_user_id", "clearinghouse_client_for_practice"):
        monkeypatch.setattr(routes, name, MagicMock())
    monkeypatch.setattr(routes, "load_billing_identity", MagicMock())
    monkeypatch.setattr(routes, "next_collect", lambda *_a, **_kw: (_TASK, 240))
    queued: list[dict[str, Any]] = []

    def enqueue(_q: str, _p: str, payload: dict[str, Any], **kw: Any) -> None:
        if any(q["dedup_key"] == kw["dedup_key"] for q in queued):
            raise AlreadyExists(kw["dedup_key"])
        queued.append(payload | kw)
        order.append("enqueue")

    monkeypatch.setattr("app.jobs.task_queue.enqueue", enqueue)
    failed: list[str] = []
    reasons: list[str] = []

    def fail_run(_s: object, run_id: str, _now: datetime, why: str) -> None:
        failed.append(run_id)
        reasons.append(why)
        order.append("fail_run")

    monkeypatch.setattr(routes, "fail_run", fail_run)
    return {
        "client": TestClient(app),
        "users": users,
        "queued": queued,
        "failed": failed,
        "reasons": reasons,
        "order": order,
    }


_JOB = {"run_id": "run-1", "user_id": "user-1"}
_TASK = "eligibility-refresh-run-1-1-submitted-0"


def test_a_pass_still_running_queues_the_next_poll_and_answers_200(
    worker: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routes, "collect", lambda *_a, **_kw: ("waiting", []))
    resp = worker["client"].post("/api/internal/jobs/collect-eligibility-refresh", json=_JOB)
    assert (resp.status_code, resp.json()) == (200, {"status": "waiting"})
    assert worker["queued"] == [_JOB | {"dedup_key": _TASK, "delay_seconds": 240}]


def test_the_next_poll_is_queued_only_after_the_run_is_committed(
    worker: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routes, "collect", lambda *_a, **_kw: ("waiting", []))
    worker["client"].post("/api/internal/jobs/collect-eligibility-refresh", json=_JOB)
    assert worker["order"] == ["commit", "enqueue"]


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (ClearinghouseValidationError("bad request"), routes._VENDOR_ERROR),
        (ClearinghouseNotFoundError("no such batch"), routes._VENDOR_ERROR),
        (ClearinghouseError("something else"), routes._VENDOR_ERROR),
        (ClearinghouseNotProvisionedError("not enrolled"), routes._VENDOR_REFUSED),
        (ClearinghouseAccessDeniedError("key refused"), routes._VENDOR_REFUSED),
        (ClearinghouseTransactionSettingError("setting off"), routes._VENDOR_REFUSED),
    ],
)
def test_any_other_vendor_error_fails_the_run_with_a_reason_and_stops_the_queue(
    worker: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: ClearinghouseError,
    reason: str,
) -> None:
    def vendor_error(*_a: Any, **_kw: Any) -> Any:
        raise error

    monkeypatch.setattr(routes, "collect", vendor_error)
    with caplog.at_level(logging.INFO, logger=routes.logger.name):
        resp = worker["client"].post("/api/internal/jobs/collect-eligibility-refresh", json=_JOB)
    assert (resp.status_code, resp.json()) == (200, {"status": "failed"})
    assert (worker["failed"], worker["reasons"], worker["queued"]) == (["run-1"], [reason], [])
    assert worker["order"] == ["rollback", "fail_run", "commit"]
    assert type(error).__name__ in caplog.text
    assert str(error) not in caplog.text


@pytest.mark.parametrize(
    "error", [ClearinghouseUnavailableError("timed out"), ClearinghouseRateLimitedError("429")]
)
def test_an_unreachable_or_busy_vendor_is_503_and_leaves_the_run_open(
    worker: dict[str, Any], monkeypatch: pytest.MonkeyPatch, error: ClearinghouseError
) -> None:
    def vendor_error(*_a: Any, **_kw: Any) -> Any:
        raise error

    monkeypatch.setattr(routes, "collect", vendor_error)
    resp = worker["client"].post("/api/internal/jobs/collect-eligibility-refresh", json=_JOB)
    assert resp.status_code == 503
    assert (worker["failed"], worker["queued"]) == ([], [])


def test_a_duplicate_delivery_queues_one_successor_and_logs_no_failure(
    worker: dict[str, Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(routes, "collect", lambda *_a, **_kw: ("waiting", []))
    path = "/api/internal/jobs/collect-eligibility-refresh"
    with caplog.at_level(logging.INFO, logger=routes.logger.name):
        answers = [worker["client"].post(path, json=_JOB).status_code for _ in range(2)]
    assert answers == [200, 200]
    assert [q["dedup_key"] for q in worker["queued"]] == [_TASK]
    assert [r.levelno for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_the_worker_tells_collect_which_queue_task_it_is(
    worker: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str | None] = []

    def collect(*_a: Any, delivered_as: str | None) -> tuple[str, list[Any]]:
        seen.append(delivered_as)
        return "waiting", []

    def next_collect(*_a: Any, delivered_as: str | None) -> tuple[str, int]:
        seen.append(delivered_as)
        return _TASK, 240

    monkeypatch.setattr(routes, "collect", collect)
    monkeypatch.setattr(routes, "next_collect", next_collect)
    path = "/api/internal/jobs/collect-eligibility-refresh"
    worker["client"].post(path, json=_JOB, headers={"X-CloudTasks-TaskName": _TASK})
    assert seen == [_TASK, _TASK]


def test_a_run_whose_admin_left_is_failed_not_left_open(worker: dict[str, Any]) -> None:
    worker["users"].get.return_value = None
    resp = worker["client"].post("/api/internal/jobs/collect-eligibility-refresh", json=_JOB)
    assert resp.json() == {"status": "unknown_user"}
    assert (worker["failed"], worker["queued"]) == (["run-1"], [])


def test_a_practice_that_can_no_longer_ask_has_its_run_failed(
    worker: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def cannot_ask(*_a: Any, **_kw: Any) -> Any:
        raise EligibilityNotPossibleError("no clearinghouse account")

    monkeypatch.setattr(routes, "collect", cannot_ask)
    resp = worker["client"].post("/api/internal/jobs/collect-eligibility-refresh", json=_JOB)
    assert resp.json() == {"status": "skipped"}
    assert (worker["failed"], worker["queued"]) == (["run-1"], [])


def _started(monkeypatch: pytest.MonkeyPatch, enqueue: Any) -> None:
    """A start that sends one carve-out check, with the queue replaced by ``enqueue``."""
    now = datetime.now(UTC)
    coverage = PatientCoverage(
        id="cov-1",
        patient_id="patient-1",
        payer_id="payer-row-1",
        member_id="M1",
        created_at=now,
        updated_at=now,
    )
    sent = Disclosure(coverage, "BHADM", "carveout", "MH")
    run = SimpleNamespace(id="run-1", status="running")
    view = RefreshRunResponse(
        id="run-1",
        status="running",
        total=1,
        check_count=1,
        started_at=now,
        finished_at=None,
        passes=[],
    )
    monkeypatch.setattr(routes, "start_run", lambda *_a: (run, [sent]))
    monkeypatch.setattr(routes, "run_view", lambda *_a: view)
    monkeypatch.setattr(routes, "next_collect", lambda *_a, **_kw: (_TASK, 120))
    monkeypatch.setattr("app.jobs.task_queue.enqueue", enqueue)


def test_the_audit_row_names_the_payer_the_check_went_to(
    harness: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _started(monkeypatch, lambda *_a, **_kw: None)
    resp = harness["client"].post("/api/eligibility/refresh-runs")
    assert resp.status_code == 201
    [entry] = harness["audit"].list_for_user("user-1")
    assert entry.changes is not None
    sent_to = (entry.changes["payer_id"], entry.changes["sent_to_payer_id"])
    assert sent_to == ("payer-row-1", "BHADM")


def test_a_queue_failure_still_answers_201_with_the_run(
    harness: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def queue_down(*_a: Any, **_kw: Any) -> None:
        raise RuntimeError("queue unavailable")

    _started(monkeypatch, queue_down)
    resp = harness["client"].post("/api/eligibility/refresh-runs")
    assert (resp.status_code, resp.json()["id"]) == (201, "run-1")


@pytest.mark.parametrize(
    ("engine", "path"),
    [
        ("start_run", "/api/eligibility/refresh-runs"),
        ("recheck", "/api/eligibility/refresh-runs/run-1/recheck"),
    ],
)
@pytest.mark.parametrize(("left", "queued"), [("running", ["run-1"]), ("complete", [])])
def test_a_request_that_dies_mid_send_queues_the_collect_for_a_run_it_left_open(
    harness: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    engine: str,
    path: str,
    left: str,
    queued: list[str],
) -> None:
    def dies(*_a: Any) -> Any:
        raise RefreshInterruptedError("run-1") from RuntimeError("connection lost")

    enqueued: list[str] = []
    _started(monkeypatch, lambda _q, _p, payload, **_kw: enqueued.append(payload["run_id"]))
    monkeypatch.setattr(routes, engine, dies)
    view = routes.run_view(MagicMock(), "run-1")
    monkeypatch.setattr(routes, "run_view", lambda *_a: view.model_copy(update={"status": left}))

    with pytest.raises(RefreshInterruptedError):
        harness["client"].post(path)
    assert enqueued == queued
