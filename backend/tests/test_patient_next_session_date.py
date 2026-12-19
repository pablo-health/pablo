# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The single-client read names the next appointment that is still ahead."""

import uuid
from datetime import datetime, timedelta
from typing import Any

from app.main import app
from app.models.enums import SessionStatus
from app.models.session import TherapySession, Transcript
from app.repositories.patient import InMemoryPatientRepository
from app.repositories.session import InMemoryTherapySessionRepository
from app.routes.scheduling import get_patient_repository as get_scheduling_patient_repository
from app.routes.scheduling import get_scheduling_service
from app.scheduling_engine.models.appointment import Appointment, AppointmentStatus
from app.scheduling_engine.repositories.appointment import InMemoryAppointmentRepository
from app.scheduling_engine.repositories.availability_rule import (
    InMemoryAvailabilityRuleRepository,
)
from app.scheduling_engine.services.availability import AvailabilityEngine
from app.scheduling_engine.services.scheduling import SchedulingService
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


def _book_in_calendar(client: TestClient, patient_id: str, start: datetime) -> None:
    """Book the way the calendar does: an appointment, no session behind it."""
    response = client.post(
        "/api/appointments",
        json={
            "patient_id": patient_id,
            "title": "Session",
            "start_at": start.isoformat(),
            "end_at": (start + timedelta(minutes=50)).isoformat(),
            "duration_minutes": 50,
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "confirmed"


def _calendar_client(
    client: TestClient,
    patients: InMemoryPatientRepository,
    appointments: InMemoryAppointmentRepository,
) -> TestClient:
    engine = AvailabilityEngine(InMemoryAvailabilityRuleRepository(), appointments)
    app.dependency_overrides[get_scheduling_service] = lambda: SchedulingService(
        appointments, engine
    )
    app.dependency_overrides[get_scheduling_patient_repository] = lambda: patients
    return client


def test_a_calendar_booking_is_the_next_visit(
    client: TestClient,
    sample_patient_data: dict[str, Any],
    mock_repo: InMemoryPatientRepository,
    mock_session_repo: InMemoryTherapySessionRepository,
    mock_appointment_repo: InMemoryAppointmentRepository,
    mock_user_id: str,
) -> None:
    calendar = _calendar_client(client, mock_repo, mock_appointment_repo)
    patient_id = _client_whose_stored_date_passed(
        calendar, sample_patient_data, mock_repo, mock_session_repo, mock_user_id
    )
    booked = (utc_now() + timedelta(days=3)).replace(microsecond=0)
    _book_in_calendar(calendar, patient_id, booked)
    # A later started session: the earlier of the two stores is the next visit.
    _book(mock_session_repo, patient_id, mock_user_id, booked + timedelta(days=2))

    response = calendar.get(f"/api/patients/{patient_id}")

    assert response.status_code == status.HTTP_200_OK
    assert datetime.fromisoformat(response.json()["next_session_date"]) == booked


def _appointment(
    patient_id: str, user_id: str, start: datetime, appt_status: AppointmentStatus
) -> Appointment:
    return Appointment(
        id=str(uuid.uuid4()),
        user_id=user_id,
        patient_id=patient_id,
        title="Session",
        start_at=start,
        end_at=start + timedelta(minutes=50),
        duration_minutes=50,
        status=appt_status,
        session_type="individual",
        created_at=utc_now(),
        updated_at=utc_now(),
    )


def test_only_a_confirmed_booking_still_ahead_counts(
    client: TestClient,
    sample_patient_data: dict[str, Any],
    mock_repo: InMemoryPatientRepository,
    mock_session_repo: InMemoryTherapySessionRepository,
    mock_appointment_repo: InMemoryAppointmentRepository,
    mock_user_id: str,
) -> None:
    patient_id = _client_whose_stored_date_passed(
        client, sample_patient_data, mock_repo, mock_session_repo, mock_user_id
    )
    now = utc_now()
    kept = now + timedelta(days=6)
    for start, appt_status in (
        (kept, AppointmentStatus.CONFIRMED),
        (now - timedelta(days=2), AppointmentStatus.CONFIRMED),
        (now + timedelta(days=1), AppointmentStatus.PENDING),
        (now + timedelta(days=2), AppointmentStatus.CANCELLED),
        (now + timedelta(days=3), AppointmentStatus.NO_SHOW),
        (now + timedelta(days=4), AppointmentStatus.COMPLETED),
    ):
        mock_appointment_repo.create(_appointment(patient_id, mock_user_id, start, appt_status))

    response = client.get(f"/api/patients/{patient_id}")

    assert response.status_code == status.HTTP_200_OK
    assert datetime.fromisoformat(response.json()["next_session_date"]) == kept
