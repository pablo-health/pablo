# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The single-client read names the next appointment that is still ahead."""

import uuid
from datetime import datetime, timedelta
from typing import Any

from app.models.enums import SessionStatus
from app.models.session import TherapySession, Transcript
from app.repositories.patient import InMemoryPatientRepository
from app.repositories.session import InMemoryTherapySessionRepository
from app.utcnow import utc_now
from fastapi import status
from fastapi.testclient import TestClient


def _book(
    repo: InMemoryTherapySessionRepository,
    patient_id: str,
    user_id: str,
    when: datetime,
    session_status: SessionStatus = SessionStatus.SCHEDULED,
) -> None:
    repo.create(
        TherapySession(
            id=str(uuid.uuid4()),
            user_id=user_id,
            patient_id=patient_id,
            session_date=when,
            session_number=1,
            status=session_status,
            transcript=Transcript(format="txt", content=""),
            created_at=utc_now(),
            scheduled_at=when,
        )
    )


def _client_whose_stored_date_passed(
    client: TestClient,
    sample_patient_data: dict[str, Any],
    patients: InMemoryPatientRepository,
    sessions: InMemoryTherapySessionRepository,
    user_id: str,
) -> str:
    """A client whose only booked appointment was yesterday, still stored as the next one."""
    patient_id: str = client.post("/api/patients", json=sample_patient_data).json()["id"]
    yesterday = utc_now() - timedelta(days=1)
    _book(sessions, patient_id, user_id, yesterday)
    patient = patients.get(patient_id, user_id)
    assert patient is not None
    patient.next_session_date = yesterday
    patients.update(patient)
    return patient_id


def test_a_passed_appointment_is_not_the_next_one(
    client: TestClient,
    sample_patient_data: dict[str, Any],
    mock_repo: InMemoryPatientRepository,
    mock_session_repo: InMemoryTherapySessionRepository,
    mock_user_id: str,
) -> None:
    patient_id = _client_whose_stored_date_passed(
        client, sample_patient_data, mock_repo, mock_session_repo, mock_user_id
    )

    response = client.get(f"/api/patients/{patient_id}")

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["next_session_date"] is None


def test_the_next_future_appointment_is_shown(
    client: TestClient,
    sample_patient_data: dict[str, Any],
    mock_repo: InMemoryPatientRepository,
    mock_session_repo: InMemoryTherapySessionRepository,
    mock_user_id: str,
) -> None:
    patient_id = _client_whose_stored_date_passed(
        client, sample_patient_data, mock_repo, mock_session_repo, mock_user_id
    )
    soon = utc_now() + timedelta(days=2)
    _book(mock_session_repo, patient_id, mock_user_id, soon)
    _book(mock_session_repo, patient_id, mock_user_id, soon + timedelta(days=7))
    # Sooner, but cancelled: not an appointment the client will keep.
    _book(
        mock_session_repo,
        patient_id,
        mock_user_id,
        soon - timedelta(days=1),
        SessionStatus.CANCELLED,
    )

    response = client.get(f"/api/patients/{patient_id}")

    assert response.status_code == status.HTTP_200_OK
    assert datetime.fromisoformat(response.json()["next_session_date"]) == soon
