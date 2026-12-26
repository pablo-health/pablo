# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Unit tests for ``GET /api/billing/reports/balance-adjustments``.

Each write-off of a balance a claim produced, in the period, with its reason,
note, date and approver; a practice admin or a biller may read it, nobody else.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from app.api_errors import register_exception_handlers
from app.auth.service import require_baa_acceptance
from app.models.patient import Patient
from app.permissions import clinician_roles, practice_roles
from app.repositories import (
    get_patient_payment_repository,
    get_patient_repository,
    get_user_repository,
)
from app.repositories.audit import InMemoryAuditRepository
from app.routes import billing_report
from app.services import AuditService, get_audit_service
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.claims_fixtures import PATIENT_ID, USER_ID
from tests.test_billing_report_route import _charge, _FakePayments, _FakeUsers, _user

if TYPE_CHECKING:
    from app.models import User

_ADMIN_ID = "admin-1"
_URL = "/api/billing/reports/balance-adjustments"
_SEPTEMBER = {"start": "2026-09-01", "end": "2026-09-30"}


class _Users(_FakeUsers):
    def get(self, user_id: str) -> User | None:
        if user_id != _ADMIN_ID:
            return None
        admin = _user()
        admin.id, admin.name = _ADMIN_ID, "Pat Admin"
        return admin


class _Patients:
    def get(self, patient_id: str, user_id: str) -> Patient | None:
        now = datetime.now(UTC)
        return Patient(
            id=patient_id, first_name="Ada", last_name="Early", created_at=now, updated_at=now
        )


def _write_off(**overrides: Any) -> Any:
    fields: dict[str, Any] = {
        "id": "wo-1",
        "kind": "write_off",
        "appointment_id": None,
        "status": "succeeded",
        "amount_cents": 4_000,
        "write_off_reason": "hardship",
        "note": "lost work in August",
        "insured_balance": True,
        "approved_by": _ADMIN_ID,
    }
    fields.update(overrides)
    return _charge(**fields)


def _client(charges: list[Any], audit: AuditService | None = None) -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(billing_report.router)
    app.dependency_overrides[require_baa_acceptance] = _user
    app.dependency_overrides[get_patient_payment_repository] = lambda: _FakePayments(charges)
    app.dependency_overrides[get_patient_repository] = _Patients
    app.dependency_overrides[get_user_repository] = _Users
    audit_service = audit or AuditService(InMemoryAuditRepository())
    app.dependency_overrides[get_audit_service] = lambda: audit_service
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def roles(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """Which of practice admin and biller the caller is; neither by default."""
    held = {"admin": False, "biller": False}
    monkeypatch.setattr(clinician_roles, "caller_is_owner_or_admin", lambda _u: held["admin"])
    monkeypatch.setattr(practice_roles, "holds_role_here", lambda _uid, role: held.get(role, False))
    return held


@pytest.mark.parametrize("role", ["admin", "biller"])
def test_lists_each_insured_write_off_in_the_period(roles: dict[str, bool], role: str) -> None:
    roles[role] = True
    charges = [
        _write_off(),
        _write_off(
            id="self-pay", insured_balance=False, approved_by=None, write_off_reason="courtesy"
        ),
        _write_off(id="october", created_at=datetime(2026, 10, 2, 15, 0, tzinfo=UTC)),
        _charge(id="resp", kind="patient_resp", status="succeeded"),
    ]

    response = _client(charges).get(_URL, params=_SEPTEMBER)

    assert response.status_code == 200, response.text
    assert response.json()["adjustments"] == [
        {
            "charge_id": "wo-1",
            "written_off_at": "2026-09-15T17:00:00Z",
            "written_off_on": "2026-09-15",
            "patient_id": PATIENT_ID,
            "client_name": "Ada Early",
            "amount_cents": 4_000,
            "reason": "hardship",
            "note": "lost work in August",
            "approved_by": _ADMIN_ID,
            "approver_name": "Pat Admin",
        }
    ]


def test_a_clinician_without_admin_or_biller_is_403(roles: dict[str, bool]) -> None:
    response = _client([_write_off()]).get(_URL, params=_SEPTEMBER)
    assert response.status_code == 403
    assert "lost work" not in response.text


def test_a_backwards_period_is_422(roles: dict[str, bool]) -> None:
    roles["admin"] = True
    response = _client([]).get(_URL, params={"start": "2026-09-30", "end": "2026-09-01"})
    assert response.status_code == 422


def test_the_read_is_audited_with_ids_and_no_note(roles: dict[str, bool]) -> None:
    roles["biller"] = True
    audit = AuditService(InMemoryAuditRepository())

    assert _client([_write_off()], audit).get(_URL, params=_SEPTEMBER).status_code == 200

    entry = next(
        e for e in audit._repo.list_for_user(USER_ID) if e.action == "billing_report_viewed"
    )
    assert entry.changes == {"charge_ids": ["wo-1"], "patient_ids": [PATIENT_ID]}


def test_the_period_is_cut_in_the_practice_timezone_through_its_last_day(
    roles: dict[str, bool],
) -> None:
    roles["admin"] = True
    charges = [
        _write_off(id="aug-31-eastern", created_at=datetime(2026, 9, 1, 3, 0, tzinfo=UTC)),
        _write_off(id="sep-30-afternoon", created_at=datetime(2026, 9, 30, 15, 0, tzinfo=UTC)),
        _write_off(id="sep-30-21h-eastern", created_at=datetime(2026, 10, 1, 1, 0, tzinfo=UTC)),
        _write_off(id="oct-1-eastern", created_at=datetime(2026, 10, 1, 5, 0, tzinfo=UTC)),
    ]

    response = _client(charges).get(_URL, params=_SEPTEMBER)

    listed = [(row["charge_id"], row["written_off_on"]) for row in response.json()["adjustments"]]
    assert listed == [("sep-30-afternoon", "2026-09-30"), ("sep-30-21h-eastern", "2026-09-30")]
