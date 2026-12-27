# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who may set a visit's billing codes, and what the routes send and audit.

The writer is a fake recording what it was asked; its SQL runs under the row
policies in ``tests_integration`` (``test_visit_codes_chosen.py``).
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from app.claims.visit_coding import CHOSEN_FIELDS, VisitCodes, VisitCoding, get_visit_coding
from app.main import app
from app.models.audit import AuditAction
from app.models.enums import ClinicianRole
from app.permissions import clinician_roles
from app.routes import visit_codes
from app.routes.scheduling import get_scheduling_service
from app.scheduling_engine.models.appointment import Appointment
from app.scheduling_engine.services.scheduling import AppointmentNotFoundError

from tests.conftest import audited_entries

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from app.services import AuditService
    from fastapi.testclient import TestClient

_QUESTION = VisitCodes(
    service_code="99214",
    add_on_code=None,
    codes_source="note",
    note_em_code="99214",
    note_add_on_code=None,
    billing_question="add_on_undecided",
    billing_question_codes=None,
    codes_reopened=False,
)
_URL = "/api/appointments/appt-1/billing-codes"


class _Recording(VisitCoding):
    def __init__(self) -> None:
        self.chosen: list[tuple[str, str, str | None]] = []
        self.hand_edits: list[tuple[str, str | None, dict[str, object]]] = []
        self.reopened = False

    def write_chosen(
        self, appointment_id: str, em_code: str, add_on: str | None, now: datetime
    ) -> VisitCodes | None:
        self.chosen.append((appointment_id, em_code, add_on))
        if self.reopened:
            return None
        return dataclasses.replace(
            _QUESTION, service_code=em_code, add_on_code=add_on, billing_question=None
        )

    def write_hand_edit(
        self, appointment_id: str, was: str | None, updates: Mapping[str, object], now: datetime
    ) -> tuple[str, ...]:
        self.hand_edits.append((appointment_id, was, dict(updates)))
        return ("codes_source", "codes_changed_at")


def _visit(user_id: str) -> Appointment:
    return Appointment(
        id="appt-1",
        user_id=user_id,
        patient_id="patient-1",
        title="Follow-up",
        start_at=datetime(2026, 12, 1, 14, 0, tzinfo=UTC),
        end_at=datetime(2026, 12, 1, 14, 50, tzinfo=UTC),
        duration_minutes=50,
        status="completed",
        session_type="individual",
        service_code="99214",
    )


@pytest.fixture
def writer(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Recording]:
    recording = _Recording()
    app.dependency_overrides[get_visit_coding] = lambda: recording
    monkeypatch.setattr(visit_codes, "read_visit_codes", lambda _id: _QUESTION)
    monkeypatch.setattr(
        clinician_roles, "roles_held", lambda _u, ids: dict.fromkeys(ids, ClinicianRole.PRIMARY)
    )
    yield recording
    app.dependency_overrides.pop(get_visit_coding, None)
    app.dependency_overrides.pop(get_scheduling_service, None)


def _seen(visit: Appointment | None) -> None:
    service = MagicMock()
    if visit is None:
        service.get_appointment.side_effect = AppointmentNotFoundError("appt-1")
    else:
        service.get_appointment.return_value = visit
    app.dependency_overrides[get_scheduling_service] = lambda: service


@pytest.mark.parametrize("add_on", ["90836", None])
def test_the_visits_clinician_answers_the_question(
    client: TestClient,
    writer: _Recording,
    mock_user_id: str,
    mock_audit_service: AuditService,
    add_on: str | None,
) -> None:
    _seen(_visit(mock_user_id))

    response = client.put(_URL, json={"service_code": " 99214", "add_on_code": add_on})

    assert response.status_code == 200, response.text
    assert writer.chosen == [("appt-1", "99214", add_on)]
    body = response.json()
    assert set(body) == {f.name for f in dataclasses.fields(VisitCodes)} | {"may_choose"}
    assert (body["add_on_code"], body["billing_question"]) == (add_on, None)
    updated = [e for e in audited_entries(mock_audit_service) if e.action == "appointment_updated"]
    assert [e.changes for e in updated] == [{"changed_fields": sorted(CHOSEN_FIELDS)}]


@pytest.mark.parametrize("owner_or_admin", [False, True])
def test_a_colleagues_visit_is_refused(
    client: TestClient,
    writer: _Recording,
    monkeypatch: pytest.MonkeyPatch,
    owner_or_admin: bool,
) -> None:
    """Whoever bills the practice too, until the biller's writer exists."""
    monkeypatch.setattr(clinician_roles, "caller_is_owner_or_admin", lambda _u: owner_or_admin)
    _seen(_visit("a-colleague"))

    response = client.put(_URL, json={"service_code": "99213", "add_on_code": None})

    assert response.status_code == 403, response.text
    assert writer.chosen == []
    assert client.get(_URL).json()["may_choose"] is False


def test_a_visit_the_caller_cannot_see_is_not_found(client: TestClient, writer: _Recording) -> None:
    _seen(None)

    assert client.put(_URL, json={"service_code": "99213"}).status_code == 404
    assert client.get(_URL).status_code == 404
    assert writer.chosen == []


def test_a_reopened_visit_is_refused_with_the_reason(
    client: TestClient, writer: _Recording, mock_user_id: str
) -> None:
    _seen(_visit(mock_user_id))
    writer.reopened = True

    response = client.put(_URL, json={"service_code": "99214", "add_on_code": "90836"})

    assert response.status_code == 409
    assert "The note is unlocked; sign it again first" in response.text


@pytest.mark.parametrize(
    "body",
    [
        {"service_code": "90837", "add_on_code": "90836"},
        {"service_code": "99214", "add_on_code": "90840"},
        {"service_code": "", "add_on_code": None},
        {"service_code": "   ", "add_on_code": None},
    ],
)
def test_an_add_on_rides_only_on_an_em_code(
    client: TestClient, writer: _Recording, mock_user_id: str, body: dict[str, Any]
) -> None:
    _seen(_visit(mock_user_id))

    assert client.put(_URL, json=body).status_code == 422
    assert writer.chosen == []


def test_the_clinician_reads_the_question_and_may_answer_it(
    client: TestClient, writer: _Recording, mock_user_id: str, mock_audit_service: AuditService
) -> None:
    _seen(_visit(mock_user_id))

    response = client.get(_URL)

    assert response.status_code == 200
    assert response.json() == {**dataclasses.asdict(_QUESTION), "may_choose": True}
    assert AuditAction.APPOINTMENT_VIEWED in [e.action for e in audited_entries(mock_audit_service)]


def test_a_clinician_whose_role_may_not_code_reads_their_own_visit_without_choices(
    client: TestClient, writer: _Recording, mock_user_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        clinician_roles, "roles_held", lambda _u, ids: dict.fromkeys(ids, ClinicianRole.SUPERVISOR)
    )
    _seen(_visit(mock_user_id))

    assert client.get(_URL).json()["may_choose"] is False


def test_the_appointment_edit_hands_the_writer_the_code_it_replaced(
    client: TestClient, writer: _Recording, mock_user_id: str, mock_audit_service: AuditService
) -> None:
    service = MagicMock()
    service.get_appointment.return_value = _visit(mock_user_id)
    service.update_appointment.return_value = dataclasses.replace(
        _visit(mock_user_id), service_code="99213"
    )
    service.rule_warnings = []
    service.overridden_rules = []
    app.dependency_overrides[get_scheduling_service] = lambda: service

    response = client.patch("/api/appointments/appt-1", json={"service_code": "99213"})

    assert response.status_code == 200, response.text
    assert writer.hand_edits == [("appt-1", "99214", {"service_code": "99213"})]
    updated = [e for e in audited_entries(mock_audit_service) if e.action == "appointment_updated"]
    assert updated[0].changes is not None
    assert updated[0].changes["changed_fields"] == [
        "codes_changed_at",
        "codes_source",
        "service_code",
    ]
