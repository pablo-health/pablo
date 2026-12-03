# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""An outcome measure or diagnostic assessment may only cite a visit on its own client.

The session or appointment a create body names is read as the caller, and one
on another client is refused exactly like an id that does not exist.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from app.diagnostics.definition_provider import BaselineDefinitionProvider
from app.diagnostics.router import get_diagnostic_service
from app.diagnostics.service import DiagnosticService
from app.main import app
from app.outcome_measures.router import get_outcome_measure_service
from app.outcome_measures.service import OutcomeMeasureService
from app.repositories.diagnostic_assessment import InMemoryDiagnosticAssessmentRepository
from app.repositories.outcome_measure import InMemoryOutcomeMeasureRepository
from app.routes.patients import get_therapy_session_repository
from app.routes.scheduling import get_appointment_repository

from .diagnostics_fixtures import (
    SYNTHETIC_ALL_GATES,
    SYNTHETIC_DEFINITIONS,
    SYNTHETIC_MET_CRITERIA,
)

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

_PATIENT_ID = str(uuid.uuid4())
_OTHER_PATIENT_ID = str(uuid.uuid4())
_SESSION_ID = str(uuid.uuid4())
_OTHER_SESSION_ID = str(uuid.uuid4())
_APPOINTMENT_ID = str(uuid.uuid4())
_OTHER_APPOINTMENT_ID = str(uuid.uuid4())
_NOW = datetime.now(UTC).isoformat()


@dataclass
class _Visit:
    patient_id: str


class _Visible:
    """Sessions or appointments the caller can see, by id."""

    def __init__(self, rows: dict[str, _Visit]) -> None:
        self._rows = rows

    def get(self, row_id: str, user_id: str) -> _Visit | None:
        return self._rows.get(row_id)


def _measure_body(**link: str) -> dict[str, Any]:
    return {
        "instrument": "phq9",
        "source": "manual",
        "administered_at": _NOW,
        "total_score": 7,
        **link,
    }


def _assessment_body(**link: str) -> dict[str, Any]:
    return {
        "instrument": "synthetic",
        "source": "manual",
        "assessed_at": _NOW,
        "criterion_responses": dict(SYNTHETIC_MET_CRITERIA),
        "gate_responses": dict(SYNTHETIC_ALL_GATES),
        "determined_icd10": "T00.1",
        **link,
    }


_ROUTES = {
    "outcome-measures": _measure_body,
    "diagnostic-assessments": _assessment_body,
}


@pytest.fixture
def stored(client: TestClient, mock_user_id: str) -> Any:
    """Wire both routes to open-access in-memory stores; return a reader of what was written."""
    measures = InMemoryOutcomeMeasureRepository()
    measures.grant_all_access()
    assessments = InMemoryDiagnosticAssessmentRepository()
    assessments.grant_all_access()
    app.dependency_overrides[get_outcome_measure_service] = lambda: OutcomeMeasureService(measures)
    app.dependency_overrides[get_diagnostic_service] = lambda: DiagnosticService(
        assessments, BaselineDefinitionProvider(SYNTHETIC_DEFINITIONS)
    )
    app.dependency_overrides[get_therapy_session_repository] = lambda: _Visible(
        {_SESSION_ID: _Visit(_PATIENT_ID), _OTHER_SESSION_ID: _Visit(_OTHER_PATIENT_ID)}
    )
    app.dependency_overrides[get_appointment_repository] = lambda: _Visible(
        {_APPOINTMENT_ID: _Visit(_PATIENT_ID), _OTHER_APPOINTMENT_ID: _Visit(_OTHER_PATIENT_ID)}
    )

    def read(route: str) -> list[Any]:
        repo = measures if route == "outcome-measures" else assessments
        return repo.list_by_patient(_PATIENT_ID, mock_user_id)

    return read


@pytest.mark.parametrize("route", _ROUTES)
def test_a_visit_on_the_same_client_is_linked(client: TestClient, stored: Any, route: str) -> None:
    body = _ROUTES[route](session_id=_SESSION_ID, appointment_id=_APPOINTMENT_ID)

    response = client.post(f"/api/patients/{_PATIENT_ID}/{route}", json=body)

    assert response.status_code == 201, response.text
    assert (response.json()["session_id"], response.json()["appointment_id"]) == (
        _SESSION_ID,
        _APPOINTMENT_ID,
    )


@pytest.mark.parametrize("route", _ROUTES)
@pytest.mark.parametrize(
    ("link", "message"),
    [
        ({"session_id": _OTHER_SESSION_ID}, "Session not found"),
        ({"session_id": str(uuid.uuid4())}, "Session not found"),
        ({"appointment_id": _OTHER_APPOINTMENT_ID}, "Appointment not found"),
        ({"appointment_id": str(uuid.uuid4())}, "Appointment not found"),
        # A good session does not carry an appointment from another client.
        (
            {"session_id": _SESSION_ID, "appointment_id": _OTHER_APPOINTMENT_ID},
            "Appointment not found",
        ),
    ],
    ids=[
        "session-other-client",
        "session-unknown",
        "appointment-other-client",
        "appointment-unknown",
        "appointment-other-client-with-good-session",
    ],
)
def test_a_visit_on_another_client_is_refused_like_an_unknown_one(
    client: TestClient, stored: Any, route: str, link: dict[str, str], message: str
) -> None:
    response = client.post(f"/api/patients/{_PATIENT_ID}/{route}", json=_ROUTES[route](**link))

    assert response.status_code == 404
    assert response.json()["error"]["message"] == message
    assert stored(route) == []
