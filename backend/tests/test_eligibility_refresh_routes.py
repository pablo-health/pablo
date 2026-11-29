# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who may start a refresh, and what a second start gets. The run itself is
proven on a real schema in ``tests_integration/api/test_eligibility_refresh.py``."""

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
)
from app.claims.eligibility_refresh import RefreshRunOpenError
from app.db import get_db_session
from app.models import User
from app.repositories import (
    get_patient_coverage_repository,
    get_patient_repository,
    get_payer_repository,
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


def test_a_second_start_while_a_run_is_open_is_409(harness: dict[str, Any]) -> None:
    resp = harness["client"].post("/api/eligibility/refresh-runs")
    assert resp.status_code == 409
    assert harness["started"] == ["start"]
