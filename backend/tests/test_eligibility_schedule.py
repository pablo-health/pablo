# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""When a visit's scheduled eligibility check may go, and the job dropping one whose visit is gone.

What is due on real rows is in ``tests_integration/database/test_eligibility_schedule_db.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
from app.auth.service import require_cloud_tasks_invoker
from app.claims.eligibility import EligibilityNotPossibleError
from app.claims.eligibility_schedule import _doubtful, window_start, year_start
from app.repositories import (
    get_patient_coverage_repository,
    get_patient_repository,
    get_payer_repository,
    get_user_repository,
)
from app.repositories.audit import InMemoryAuditRepository
from app.routes import coverage as routes
from app.services import AuditService, get_audit_service
from fastapi import FastAPI
from fastapi.testclient import TestClient

NOON = datetime(2027, 1, 1, 12, tzinfo=UTC)
LAST_YEAR = datetime(2026, 1, 1, 12, tzinfo=UTC)
NEW_YORK = ZoneInfo("America/New_York")
PACIFIC = ZoneInfo("America/Los_Angeles")


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2027, 1, 1, 4, tzinfo=UTC), LAST_YEAR),  # Dec 31, 11 pm Eastern
        (datetime(2027, 1, 1, 11, 59, tzinfo=UTC), LAST_YEAR),  # Dec 31, 1:59 am in Hawaii
        (NOON, NOON),
        (datetime(2027, 1, 1, 13, tzinfo=UTC), NOON),
        (datetime(2027, 7, 15, tzinfo=UTC), NOON),
        (datetime(2027, 12, 31, 23, 59, tzinfo=UTC), NOON),
    ],
)
def test_year_start(now: datetime, expected: datetime) -> None:
    assert year_start(now) == expected


@pytest.mark.parametrize(
    ("visit", "zone", "expected"),
    [
        # Monday visit: the previous Wednesday, at midnight in the clinician's zone.
        (
            datetime(2027, 3, 15, 10, tzinfo=NEW_YORK),
            NEW_YORK,
            datetime(2027, 3, 10, tzinfo=NEW_YORK),
        ),
        (datetime(2027, 3, 15, 10, tzinfo=PACIFIC), PACIFIC, datetime(2027, 3, 10, 8, tzinfo=UTC)),
        # Juneteenth observed Fri 2027-06-18 and July 4 observed Mon 2027-07-05.
        (
            datetime(2027, 6, 22, 10, tzinfo=NEW_YORK),
            NEW_YORK,
            datetime(2027, 6, 16, tzinfo=NEW_YORK),
        ),
        (
            datetime(2027, 7, 6, 10, tzinfo=NEW_YORK),
            NEW_YORK,
            datetime(2027, 6, 30, tzinfo=NEW_YORK),
        ),
        # Never in the plan year before the visit's.
        (datetime(2027, 1, 4, 10, tzinfo=NEW_YORK), NEW_YORK, NOON),
        (datetime(2027, 1, 2, 10, tzinfo=NEW_YORK), NEW_YORK, NOON),
        (datetime(2027, 1, 1, 13, tzinfo=NEW_YORK), NEW_YORK, NOON),
    ],
)
def test_window_start(visit: datetime, zone: ZoneInfo, expected: datetime) -> None:
    assert window_start(visit, zone) == expected


def _answer(status_code: str, plan_begin: str | None = None) -> dict[str, Any]:
    dates = {"planDateInformation": {"planBegin": plan_begin}} if plan_begin else {}
    return {"planStatus": [{"statusCode": status_code, "serviceTypeCodes": ["30"]}], **dates}


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (_answer("6"), True),
        (_answer("1", "20261231"), True),
        (_answer("1", "20270101"), False),
        (_answer("1"), False),  # a missing plan date is never compared
        (_answer("9"), False),  # unknown is not inactive
        (None, False),
    ],
)
def test_a_new_year_answer_is_doubtful_when_inactive_or_on_last_years_plan(
    answer: dict[str, Any] | None, expected: bool
) -> None:
    assert _doubtful(answer, 2027) is expected


@pytest.fixture
def job(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The check-eligibility job, with the visit read and the check replaced by recorders."""
    app = FastAPI()
    app.include_router(routes.jobs_router)
    app.dependency_overrides[require_cloud_tasks_invoker] = lambda: None
    stub = MagicMock()
    for dep in (
        get_payer_repository,
        get_patient_coverage_repository,
        get_patient_repository,
        get_user_repository,
    ):
        app.dependency_overrides[dep] = lambda: stub
    app.dependency_overrides[get_audit_service] = lambda: AuditService(InMemoryAuditRepository())
    monkeypatch.setattr(routes, "resolve_tenant_for_user", lambda _u: ("practice-1", "practice_x"))
    for name in (
        "get_db_session",
        "set_tenant_schema",
        "arm_current_user_id",
        "clearinghouse_client_for_practice",
        "load_billing_identity",
    ):
        monkeypatch.setattr(routes, name, MagicMock())
    monkeypatch.setattr(routes, "has_upcoming_visit", lambda *_a: False)
    asked: list[str] = []

    def run_eligibility(coverage_id: str, *_a: Any) -> None:
        asked.append(coverage_id)
        raise EligibilityNotPossibleError("stop after the ask")

    monkeypatch.setattr(routes, "run_eligibility", run_eligibility)
    return {"client": TestClient(app), "asked": asked}


def _post(job: dict[str, Any], trigger: str) -> Any:
    payload = {"coverage_id": "cov-1", "user_id": "user-1", "trigger": trigger}
    return job["client"].post("/api/internal/jobs/check-eligibility", json=payload).json()


def test_a_scheduled_check_whose_visit_was_cancelled_is_dropped_unsent(
    job: dict[str, Any],
) -> None:
    assert _post(job, "scheduled") == {"status": "no_visit"}
    assert job["asked"] == []


@pytest.mark.parametrize("trigger", ["save", "manual"])
def test_a_save_or_manual_check_runs_without_a_visit(job: dict[str, Any], trigger: str) -> None:
    assert _post(job, trigger) == {"status": "skipped"}
    assert job["asked"] == ["cov-1"]
