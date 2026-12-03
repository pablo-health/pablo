# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A chart entry may cite only a note on the same client that the caller can read."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pytest
from app.chart_history.dependencies import get_chart_history_repository
from app.chart_history.fields import HISTORY_KEYS
from app.main import app
from app.repositories import InMemoryChartHistoryRepository
from app.repositories.diagnostic_assessment import InMemoryDiagnosticAssessmentRepository
from app.repositories.note import InMemoryNotesRepository
from app.routes.patient_problems import get_problem_diagnostic_repository
from app.routes.patients import get_notes_repository as get_patients_notes_repository

from tests.patient_seeds import seed_note, seed_patient

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from app.repositories import InMemoryPatientRepository
    from fastapi.testclient import TestClient


def _problem(note_id: str) -> tuple[str, str, dict[str, Any]]:
    return (
        "POST",
        "problems",
        {"label": f"Insomnia {uuid.uuid4().hex[:6]}", "source_note_id": note_id},
    )


def _history(note_id: str) -> tuple[str, str, dict[str, Any]]:
    return (
        "PUT",
        f"chart-history/{HISTORY_KEYS[0]}",
        {"text": "Lives alone.", "source_note_id": note_id},
    )


def _allergies(note_id: str) -> tuple[str, str, dict[str, Any]]:
    body = {
        "status": "recorded",
        "allergies": [
            {"substance": "Latex"},
            {"substance": "Penicillin", "source_note_id": note_id},
        ],
    }
    return "PUT", "allergies", body


_ROUTES = [_problem, _history, _allergies]


@pytest.fixture
def chart_repos(client: TestClient) -> Iterator[None]:
    assessments = InMemoryDiagnosticAssessmentRepository()
    assessments.grant_all_access()
    history = InMemoryChartHistoryRepository()
    app.dependency_overrides[get_problem_diagnostic_repository] = lambda: assessments
    app.dependency_overrides[get_chart_history_repository] = lambda: history
    yield
    app.dependency_overrides.pop(get_problem_diagnostic_repository, None)
    app.dependency_overrides.pop(get_chart_history_repository, None)


@pytest.mark.parametrize("route", _ROUTES, ids=lambda r: r.__name__.strip("_"))
@pytest.mark.usefixtures("chart_repos")
def test_a_note_on_another_client_or_out_of_reach_is_not_found(
    route: Callable[[str], tuple[str, str, dict[str, Any]]],
    client: TestClient,
    mock_repo: InMemoryPatientRepository,
    mock_user_id: str,
) -> None:
    patient = seed_patient(mock_repo, mock_user_id)
    other = seed_patient(mock_repo, mock_user_id)
    colleagues_client = str(uuid.uuid4())
    notes = InMemoryNotesRepository()
    notes.grant_access(patient.id, mock_user_id)
    notes.grant_access(other.id, mock_user_id)
    notes.grant_access(colleagues_client, "a-colleague")
    own = seed_note(notes, patient.id, mock_user_id)
    elsewhere = seed_note(notes, other.id, mock_user_id)
    unreachable = seed_note(notes, colleagues_client, "a-colleague")
    app.dependency_overrides[get_patients_notes_repository] = lambda: notes

    def send(note_id: str) -> int:
        method, path, body = route(note_id)
        url = f"/api/patients/{patient.id}/{path}"
        return int(client.request(method, url, json=body).status_code)

    assert send(elsewhere.id) == 404
    assert send(unreachable.id) == 404
    assert send(str(uuid.uuid4())) == 404
    assert 200 <= send(own.id) < 300


def test_a_stored_allergy_whose_note_is_gone_still_saves(
    client: TestClient, mock_repo: InMemoryPatientRepository, mock_user_id: str
) -> None:
    patient = seed_patient(mock_repo, mock_user_id)
    notes = InMemoryNotesRepository()
    notes.grant_access(patient.id, mock_user_id)
    note = seed_note(notes, patient.id, mock_user_id)
    app.dependency_overrides[get_patients_notes_repository] = lambda: notes
    url = f"/api/patients/{patient.id}/allergies"
    assert client.put(url, json=_allergies(note.id)[2]).status_code == 200
    notes.delete(note.id, mock_user_id)

    stored = client.get(f"/api/patients/{patient.id}").json()["allergies"]
    body = {"status": "recorded", "allergies": [*stored, {"substance": "Sulfa"}]}
    assert client.put(url, json=body).status_code == 200
    assert client.put(url, json=_allergies(str(uuid.uuid4()))[2]).status_code == 404
