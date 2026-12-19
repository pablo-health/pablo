# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Comprehensive tests for Patient API endpoints."""

import time
from datetime import datetime, timedelta
from typing import Any

from app.auth.service import get_current_user_id, require_baa_acceptance
from app.main import app
from app.models import TherapySession, User
from app.models.audit import AuditAction, AuditLogEntry, ResourceType
from app.models.transcript import Transcript
from app.models.validators import validate_phone
from app.repositories.audit import InMemoryAuditRepository
from app.repositories.patient import InMemoryPatientRepository
from app.repositories.session import InMemoryTherapySessionRepository
from app.repositories.user import InMemoryUserRepository
from app.scheduling_engine.models.appointment import Appointment
from app.scheduling_engine.repositories.appointment import InMemoryAppointmentRepository
from app.services import AuditService
from app.services.audit_review_service import (
    MIN_APPOINTMENTS_FOR_CARETEAM_CHECK,
    AuditReviewService,
)
from app.utcnow import utc_now
from fastapi import status
from fastapi.testclient import TestClient

from .conftest import audited_entries

# Priority 1: CRUD Happy Path Tests


def test_create_patient_success(client: TestClient, sample_patient_data: dict[str, Any]) -> None:
    """Test creating a patient with valid data returns 201."""
    response = client.post("/api/patients", json=sample_patient_data)

    assert response.status_code == status.HTTP_201_CREATED
    data = response.json()
    assert data["first_name"] == "John"
    assert data["last_name"] == "Doe"
    assert data["date_of_birth"] == "1980-05-15T00:00:00Z"
    assert data["diagnosis"] is None
    assert "id" in data
    assert data["session_count"] == 0
    assert "created_at" in data
    assert "updated_at" in data
    assert data["last_session_date"] is None
    # Ensure internal fields are excluded
    assert "first_name_lower" not in data
    assert "last_name_lower" not in data


def test_create_refuses_a_diagnosis(client: TestClient) -> None:
    """Diagnoses are added on the chart's problem list, with a code, not at intake."""
    response = client.post(
        "/api/patients", json={"first_name": "Jane", "last_name": "Doe", "diagnosis": "Anxiety"}
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.json()["error"]["code"] == "DIAGNOSIS_FROM_PROBLEM_LIST"
    assert client.get("/api/patients").json()["total"] == 0


def test_list_patients_empty(client: TestClient) -> None:
    """Test listing patients returns empty list for new user."""
    response = client.get("/api/patients")

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["data"] == []
    assert data["total"] == 0
    assert data["page"] == 1
    assert data["page_size"] == 20


def test_list_patients_with_data(client: TestClient, sample_patient_data: dict[str, Any]) -> None:
    """Test listing patients returns all user's patients."""
    # Create two patients
    client.post("/api/patients", json=sample_patient_data)
    client.post("/api/patients", json={"first_name": "Jane", "last_name": "Smith"})

    response = client.get("/api/patients")

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert len(data["data"]) == 2
    assert data["total"] == 2
    assert data["data"][0]["first_name"] == "John"
    assert data["data"][1]["first_name"] == "Jane"


def test_list_patients_audits_one_row_naming_every_patient(
    client: TestClient,
    sample_patient_data: dict[str, Any],
    mock_audit_service: AuditService,
) -> None:
    """The page carries diagnosis and contact details for every client on it,
    so one row names each of them, and none reads as a chart open."""
    first = client.post("/api/patients", json=sample_patient_data).json()["id"]
    second = client.post("/api/patients", json={"first_name": "Jane", "last_name": "Smith"}).json()[
        "id"
    ]

    response = client.get("/api/patients")
    assert response.status_code == status.HTTP_200_OK

    entries = audited_entries(mock_audit_service)
    listed = [e for e in entries if e.action == AuditAction.PATIENT_LISTED.value]
    assert len(listed) == 1
    assert listed[0].via == "list"
    assert listed[0].changes == {
        "screen": "client_list",
        "count": 2,
        "patient_ids": sorted([first, second]),
    }
    assert not [e for e in entries if e.action == AuditAction.PATIENT_VIEWED.value]


def test_a_search_writes_one_row_per_client_it_found(
    client: TestClient,
    sample_patient_data: dict[str, Any],
    mock_audit_service: AuditService,
) -> None:
    """A search is the lookup the access review checks, so each client found
    keeps a row of their own, with their id on it."""
    found = sorted(
        client.post(
            "/api/patients", json={**sample_patient_data, "first_name": n, "last_name": "Smith"}
        ).json()["id"]
        for n in ("Avery", "Blake", "Casey")
    )
    client.post("/api/patients", json={**sample_patient_data, "last_name": "Jones"})

    response = client.get("/api/patients", params={"search": "Smith"})
    assert response.status_code == status.HTTP_200_OK

    viewed = [
        e
        for e in audited_entries(mock_audit_service)
        if e.action == AuditAction.PATIENT_VIEWED.value
    ]
    assert sorted((e.patient_id, e.resource_id, e.via) for e in viewed) == [
        (p, p, "search") for p in found
    ]
    assert {e.changes["screen"] for e in viewed} == {"client_list"}


def test_the_access_review_flags_a_search_row(
    client: TestClient,
    sample_patient_data: dict[str, Any],
    mock_audit_service: AuditService,
) -> None:
    """The row a search writes reaches the no-treatment-relationship and
    grant checks, as a search did before rows carried a via."""
    patient_id = client.post("/api/patients", json=sample_patient_data).json()["id"]
    assert client.get("/api/patients", params={"search": "Doe"}).status_code == 200
    (row,) = [e for e in audited_entries(mock_audit_service) if e.via == "search"]

    audit_repo = InMemoryAuditRepository()
    appointments = InMemoryAppointmentRepository()
    long_ago = utc_now() - timedelta(days=30)
    audit_repo.append(
        AuditLogEntry(
            user_id="u_owner",
            action=AuditAction.PATIENT_CREATED.value,
            resource_type=ResourceType.PATIENT.value,
            resource_id=patient_id,
            patient_id=patient_id,
            timestamp=long_ago.isoformat(),
        )
    )
    for i in range(MIN_APPOINTMENTS_FOR_CARETEAM_CHECK):
        start = long_ago - timedelta(days=i)
        appointments.create(
            Appointment(
                id=f"a{i}",
                user_id=row.user_id,
                patient_id=f"other-{i}",
                title="t",
                start_at=start,
                end_at=start + timedelta(hours=1),
                duration_minutes=60,
                status="completed",
                session_type="individual",
            )
        )
    audit_repo.append(row)
    review = AuditReviewService(
        audit_repo=audit_repo,
        patient_repo=InMemoryPatientRepository(),
        user_repo=InMemoryUserRepository(),
        appointment_repo=appointments,
        session_repo=InMemoryTherapySessionRepository(),
    )

    (flagged,) = [e for e in review.compute_payload().entries if e.get("via") == "search"]
    assert flagged["is_no_treatment_relationship"] is True
    assert flagged["is_unauthorized_access"] is True


def test_the_recently_deleted_list_writes_one_row_naming_every_client(
    client: TestClient,
    sample_patient_data: dict[str, Any],
    mock_audit_service: AuditService,
) -> None:
    ids = [
        client.post("/api/patients", json={**sample_patient_data, "last_name": n}).json()["id"]
        for n in ("Avery", "Blake")
    ]
    for patient_id in ids:
        client.request(
            "DELETE",
            f"/api/patients/{patient_id}",
            json={"acknowledged_retention_obligation": True},
        )

    assert client.get("/api/patients?include_deleted=recent").status_code == status.HTTP_200_OK

    entries = audited_entries(mock_audit_service)
    listed = [e for e in entries if e.action == AuditAction.PATIENT_LISTED.value]
    assert [(e.via, e.changes) for e in listed] == [
        (
            "list",
            {"screen": "recently_deleted_clients", "count": 2, "patient_ids": sorted(ids)},
        )
    ]


def test_get_patient_by_id_success(client: TestClient, sample_patient_data: dict[str, Any]) -> None:
    """Test getting patient by ID returns patient details."""
    # Create patient
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    # Get patient
    response = client.get(f"/api/patients/{patient_id}")

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["id"] == patient_id
    assert data["first_name"] == "John"
    assert data["last_name"] == "Doe"


def test_update_patient_success(client: TestClient, sample_patient_data: dict[str, Any]) -> None:
    """Test updating patient fields."""
    # Create patient
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]
    original_updated_at = create_response.json()["updated_at"]

    # Update patient
    update_data = {"first_name": "Jonathan", "city": "Faketown"}
    response = client.patch(f"/api/patients/{patient_id}", json=update_data)

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["first_name"] == "Jonathan"
    assert data["last_name"] == "Doe"  # Unchanged
    assert data["city"] == "Faketown"
    assert data["updated_at"] != original_updated_at  # Should be updated


def test_null_clears_the_clients_rate_and_note_but_no_other_field(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    patient_id = client.post("/api/patients", json=sample_patient_data).json()["id"]
    url = f"/api/patients/{patient_id}"
    client.patch(url, json={"rate_cents": 9000, "sliding_scale_note": "Reduced while studying"})

    # Absent leaves both alone.
    assert client.patch(url, json={"city": "Faketown"}).json()["rate_cents"] == 9000

    cleared = client.patch(url, json={"rate_cents": None, "first_name": None}).json()
    assert cleared["rate_cents"] is None
    assert cleared["sliding_scale_note"] == "Reduced while studying"
    assert cleared["first_name"] == "John"

    assert client.patch(url, json={"sliding_scale_note": None}).json()["sliding_scale_note"] is None


def test_delete_patient_success(client: TestClient, sample_patient_data: dict[str, Any]) -> None:
    """Test deleting a patient (THERAPY-9ig: attestation required)."""
    # Create patient
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    # Delete patient with retention attestation (THERAPY-9ig)
    response = client.request(
        "DELETE",
        f"/api/patients/{patient_id}",
        json={"acknowledged_retention_obligation": True},
    )

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert "message" in data
    assert "deleted successfully" in data["message"]

    # Verify patient is gone
    get_response = client.get(f"/api/patients/{patient_id}")
    assert get_response.status_code == status.HTTP_404_NOT_FOUND


# Priority 2: Multi-Tenant Isolation Tests


def test_get_patient_other_user_returns_404(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Test that User A cannot access User B's patient."""
    # Create patient as user1
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    # Try to access as user2
    user2 = User(
        id="user2",
        email="user2@example.com",
        name="Test User 2",
        created_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_accepted_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_version="2024-01-01",
    )
    app.dependency_overrides[get_current_user_id] = lambda: "user2"
    app.dependency_overrides[require_baa_acceptance] = lambda: user2
    response = client.get(f"/api/patients/{patient_id}")

    assert response.status_code == status.HTTP_404_NOT_FOUND
    data = response.json()
    assert data["error"]["code"] == "NOT_FOUND"


def test_list_patients_only_returns_own_patients(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Test that list only returns current user's patients."""
    # Create patient as user1
    client.post("/api/patients", json=sample_patient_data)

    # Create patient as user2
    user2 = User(
        id="user2",
        email="user2@example.com",
        name="Test User 2",
        created_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_accepted_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_version="2024-01-01",
    )
    app.dependency_overrides[get_current_user_id] = lambda: "user2"
    app.dependency_overrides[require_baa_acceptance] = lambda: user2
    client.post("/api/patients", json={"first_name": "Jane", "last_name": "Smith"})

    # List as user2 - should only see Jane
    response = client.get("/api/patients")
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert len(data["data"]) == 1
    assert data["data"][0]["first_name"] == "Jane"


def test_update_patient_other_user_returns_404(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Test that User A cannot update User B's patient."""
    # Create patient as user1
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    # Try to update as user2
    user2 = User(
        id="user2",
        email="user2@example.com",
        name="Test User 2",
        created_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_accepted_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_version="2024-01-01",
    )
    app.dependency_overrides[get_current_user_id] = lambda: "user2"
    app.dependency_overrides[require_baa_acceptance] = lambda: user2
    response = client.patch(f"/api/patients/{patient_id}", json={"first_name": "Hacker"})

    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_delete_patient_other_user_returns_404(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Test that User A cannot delete User B's patient."""
    # Create patient as user1
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    # Try to delete as user2
    user2 = User(
        id="user2",
        email="user2@example.com",
        name="Test User 2",
        created_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_accepted_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_version="2024-01-01",
    )
    app.dependency_overrides[get_current_user_id] = lambda: "user2"
    app.dependency_overrides[require_baa_acceptance] = lambda: user2
    response = client.request(
        "DELETE",
        f"/api/patients/{patient_id}",
        json={"acknowledged_retention_obligation": True},
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND


# Priority 3: Validation & Error Handling Tests


def test_create_patient_missing_first_name(client: TestClient) -> None:
    """Test creating patient without first_name returns 422."""
    response = client.post("/api/patients", json={"last_name": "Doe"})

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_create_patient_missing_last_name(client: TestClient) -> None:
    """Test creating patient without last_name returns 422."""
    response = client.post("/api/patients", json={"first_name": "John"})

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_create_patient_invalid_date_format(client: TestClient) -> None:
    """Test creating patient with invalid date format returns 422."""
    response = client.post(
        "/api/patients",
        json={
            "first_name": "John",
            "last_name": "Doe",
            "date_of_birth": "invalid-date",
        },
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_update_patient_invalid_date_format(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Test updating patient with invalid date format returns 422."""
    # Create patient
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    # Try to update with invalid date
    response = client.patch(f"/api/patients/{patient_id}", json={"date_of_birth": "not-a-date"})

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_get_patient_not_found(client: TestClient) -> None:
    """Test getting non-existent patient returns 404 with error structure."""
    response = client.get("/api/patients/nonexistent-id")

    assert response.status_code == status.HTTP_404_NOT_FOUND
    data = response.json()
    assert "error" in data
    assert data["error"]["code"] == "NOT_FOUND"
    assert data["error"]["message"] == "Patient not found"
    assert "patient_id" in data["error"]["details"]


def test_delete_patient_without_attestation_returns_400(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """THERAPY-9ig: missing attestation field returns 422 (Pydantic)."""
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    response = client.request("DELETE", f"/api/patients/{patient_id}", json={})
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    # Patient still exists.
    get_response = client.get(f"/api/patients/{patient_id}")
    assert get_response.status_code == status.HTTP_200_OK


def test_delete_patient_attestation_false_returns_400(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """THERAPY-9ig: attestation=false returns 400 with a clear code."""
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    response = client.request(
        "DELETE",
        f"/api/patients/{patient_id}",
        json={"acknowledged_retention_obligation": False},
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    body = response.json()
    assert body["error"]["code"] == "RETENTION_ATTESTATION_REQUIRED"

    # Patient still exists.
    get_response = client.get(f"/api/patients/{patient_id}")
    assert get_response.status_code == status.HTTP_200_OK


def test_delete_patient_not_found(client: TestClient) -> None:
    """Test deleting non-existent patient returns 404."""
    response = client.request(
        "DELETE",
        "/api/patients/nonexistent-id",
        json={"acknowledged_retention_obligation": True},
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND


# Priority 4: Search Functionality Tests


def test_list_patients_search_matches_last_name(client: TestClient) -> None:
    """Search matches against last name."""
    client.post("/api/patients", json={"first_name": "John", "last_name": "Doe"})
    client.post("/api/patients", json={"first_name": "Jane", "last_name": "Smith"})
    client.post("/api/patients", json={"first_name": "Bob", "last_name": "Doe"})

    response = client.get("/api/patients?search=Doe")

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert len(data["data"]) == 2
    assert all(p["last_name"] == "Doe" for p in data["data"])


def test_list_patients_search_matches_first_name_without_toggle(
    client: TestClient,
) -> None:
    """A first name finds the patient — no search_by toggle needed (PABLO-bgr)."""
    client.post("/api/patients", json={"first_name": "Jane", "last_name": "Doe"})
    client.post("/api/patients", json={"first_name": "Bob", "last_name": "Smith"})

    response = client.get("/api/patients?search=Jane")

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert len(data["data"]) == 1
    assert data["data"][0]["first_name"] == "Jane"


def test_list_patients_search_matches_substring(client: TestClient) -> None:
    """A mid-name fragment matches (substring, not just prefix) (PABLO-bgr)."""
    client.post("/api/patients", json={"first_name": "Mary", "last_name": "Hammersmith"})
    client.post("/api/patients", json={"first_name": "Bob", "last_name": "Jones"})

    response = client.get("/api/patients?search=mersmith")

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert len(data["data"]) == 1
    assert data["data"][0]["last_name"] == "Hammersmith"


def test_list_patients_search_case_insensitive(client: TestClient) -> None:
    """Test that search is case-insensitive."""
    # Create patient
    client.post("/api/patients", json={"first_name": "John", "last_name": "Doe"})

    # Search with lowercase
    response = client.get("/api/patients?search=doe")

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert len(data["data"]) == 1
    assert data["data"][0]["last_name"] == "Doe"


def test_list_patients_sorted_by_name(client: TestClient) -> None:
    """Test that patients are sorted by last_name, then first_name."""
    # Create patients in random order
    client.post("/api/patients", json={"first_name": "Charlie", "last_name": "Smith"})
    client.post("/api/patients", json={"first_name": "Alice", "last_name": "Doe"})
    client.post("/api/patients", json={"first_name": "Bob", "last_name": "Doe"})

    response = client.get("/api/patients")

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert len(data["data"]) == 3
    # Should be sorted: Doe Alice, Doe Bob, Smith Charlie
    assert data["data"][0]["last_name"] == "Doe"
    assert data["data"][0]["first_name"] == "Alice"
    assert data["data"][1]["last_name"] == "Doe"
    assert data["data"][1]["first_name"] == "Bob"
    assert data["data"][2]["last_name"] == "Smith"
    assert data["data"][2]["first_name"] == "Charlie"


def test_list_patients_legacy_search_by_param_ignored(client: TestClient) -> None:
    """A leftover ``search_by`` query param is harmlessly ignored (PABLO-bgr).

    The toggle was dropped; search always spans both names. An old client
    still sending ``search_by`` must not 422 or change the result.
    """
    client.post("/api/patients", json={"first_name": "John", "last_name": "Doe"})

    # "John" is the first name; with the old last_name default this would
    # have returned nothing. Both-field search finds it, param ignored.
    response = client.get("/api/patients?search=John&search_by=last_name")

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert len(data["data"]) == 1
    assert data["data"][0]["first_name"] == "John"


# Priority 5: Data Integrity Tests


def test_create_patient_generates_id_and_timestamps(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Test that patient creation auto-generates ID and timestamps."""
    response = client.post("/api/patients", json=sample_patient_data)

    assert response.status_code == status.HTTP_201_CREATED
    data = response.json()
    assert "id" in data
    assert len(data["id"]) > 0
    assert "created_at" in data
    assert "updated_at" in data
    assert data["created_at"] == data["updated_at"]  # Should be same on creation


def test_update_patient_updates_timestamp(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Test that updating a patient changes updated_at timestamp."""
    # Create patient
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]
    original_updated_at = create_response.json()["updated_at"]

    # Wait a tiny bit and update
    time.sleep(0.01)
    response = client.patch(f"/api/patients/{patient_id}", json={"first_name": "Jonathan"})

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["updated_at"] != original_updated_at


def test_patient_response_excludes_internal_fields(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Test that API responses don't include internal *_lower fields."""
    response = client.post("/api/patients", json=sample_patient_data)

    assert response.status_code == status.HTTP_201_CREATED
    data = response.json()
    assert "first_name_lower" not in data
    assert "last_name_lower" not in data


def test_delete_patient_returns_session_count(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Test that delete response includes session count in message."""
    # Create patient
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    # Delete
    response = client.request(
        "DELETE",
        f"/api/patients/{patient_id}",
        json={"acknowledged_retention_obligation": True},
    )

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert "message" in data
    assert "0 session" in data["message"]  # New patient has 0 sessions


def test_delete_patient_cascades_to_sessions(
    client: TestClient,
    mock_repo: Any,
    mock_session_repo: Any,
    mock_user_id: str,
    sample_patient_data: dict[str, Any],
) -> None:
    """Test that deleting a patient also deletes all associated sessions."""
    # Create patient via API
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    # Add sessions directly to the session repo
    for i in range(3):
        mock_session_repo.create(
            TherapySession(
                id=f"session-{i}",
                user_id=mock_user_id,
                patient_id=patient_id,
                session_date=datetime.fromisoformat("2026-01-15T10:00:00+00:00"),
                session_number=i + 1,
                status="finalized",
                transcript=Transcript(format="txt", content="test"),
                created_at=datetime.fromisoformat("2026-01-15T10:00:00+00:00"),
            )
        )

    # Verify sessions exist
    sessions = mock_session_repo.list_by_patient(patient_id, mock_user_id)
    assert len(sessions) == 3

    # Delete patient via API
    response = client.request(
        "DELETE",
        f"/api/patients/{patient_id}",
        json={"acknowledged_retention_obligation": True},
    )
    assert response.status_code == status.HTTP_200_OK

    # Verify sessions were cascade-deleted
    sessions = mock_session_repo.list_by_patient(patient_id, mock_user_id)
    assert len(sessions) == 0


def test_delete_patient_cascade_does_not_affect_other_patients_sessions(
    client: TestClient,
    mock_repo: Any,
    mock_session_repo: Any,
    mock_user_id: str,
    sample_patient_data: dict[str, Any],
) -> None:
    """Test that cascade delete only removes sessions for the deleted patient."""
    # Create two patients
    resp1 = client.post("/api/patients", json=sample_patient_data)
    patient1_id = resp1.json()["id"]

    other_data = {**sample_patient_data, "first_name": "Jane", "last_name": "Smith"}
    resp2 = client.post("/api/patients", json=other_data)
    patient2_id = resp2.json()["id"]

    # Add sessions for both patients
    mock_session_repo.create(
        TherapySession(
            id="session-p1",
            user_id=mock_user_id,
            patient_id=patient1_id,
            session_date=datetime.fromisoformat("2026-01-15T10:00:00+00:00"),
            session_number=1,
            status="finalized",
            transcript=Transcript(format="txt", content="test"),
            created_at=datetime.fromisoformat("2026-01-15T10:00:00+00:00"),
        )
    )
    mock_session_repo.create(
        TherapySession(
            id="session-p2",
            user_id=mock_user_id,
            patient_id=patient2_id,
            session_date=datetime.fromisoformat("2026-01-15T10:00:00+00:00"),
            session_number=1,
            status="finalized",
            transcript=Transcript(format="txt", content="test"),
            created_at=datetime.fromisoformat("2026-01-15T10:00:00+00:00"),
        )
    )

    # Delete patient 1
    client.request(
        "DELETE",
        f"/api/patients/{patient1_id}",
        json={"acknowledged_retention_obligation": True},
    )

    # Patient 1's sessions are gone
    assert len(mock_session_repo.list_by_patient(patient1_id, mock_user_id)) == 0

    # Patient 2's sessions remain
    assert len(mock_session_repo.list_by_patient(patient2_id, mock_user_id)) == 1


def test_create_patient_with_email_and_phone(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Test creating a patient with email and phone fields."""
    response = client.post("/api/patients", json=sample_patient_data)

    assert response.status_code == status.HTTP_201_CREATED
    data = response.json()
    assert data["email"] == sample_patient_data["email"]
    # Stored in E.164, not as typed: the number leaves through a carrier that
    # accepts one shape, so the repair happens once at the field.
    assert data["phone"] == validate_phone(sample_patient_data["phone"])
    assert data["phone"].startswith("+")
    assert data["status"] == sample_patient_data["status"]


def test_create_patient_invalid_email(client: TestClient) -> None:
    """Test that invalid email format is rejected."""
    patient_data = {
        "first_name": "John",
        "last_name": "Doe",
        "email": "invalid-email",  # Missing @ and domain
    }

    response = client.post("/api/patients", json=patient_data)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_create_patient_invalid_phone(client: TestClient) -> None:
    """Test that invalid phone number is rejected."""
    patient_data = {
        "first_name": "John",
        "last_name": "Doe",
        "phone": "123",  # Too short
    }

    response = client.post("/api/patients", json=patient_data)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_create_patient_invalid_status(client: TestClient) -> None:
    """Test that invalid status value is rejected."""
    patient_data = {
        "first_name": "John",
        "last_name": "Doe",
        "status": "invalid_status",  # Not in allowed values
    }

    response = client.post("/api/patients", json=patient_data)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_update_patient_status(client: TestClient, sample_patient_data: dict[str, Any]) -> None:
    """Test updating patient status."""
    # Create patient
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    # Update status
    update_data = {"status": "inactive"}
    response = client.patch(f"/api/patients/{patient_id}", json=update_data)

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["status"] == "inactive"


def test_superbill_diagnosis_is_off_until_turned_on_and_stays_set(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """A client's superbill leaves the diagnosis off until the clinician says otherwise.

    An unrelated edit must not turn it back off, which a ``bool`` that
    defaults to ``False`` on the update request would do.
    """
    created = client.post("/api/patients", json=sample_patient_data).json()
    assert created["superbill_includes_diagnosis"] is False

    patient_id = created["id"]
    on = client.patch(f"/api/patients/{patient_id}", json={"superbill_includes_diagnosis": True})
    assert on.json()["superbill_includes_diagnosis"] is True

    renamed = client.patch(f"/api/patients/{patient_id}", json={"first_name": "Robin"})
    assert renamed.json()["superbill_includes_diagnosis"] is True

    off = client.patch(f"/api/patients/{patient_id}", json={"superbill_includes_diagnosis": False})
    assert off.json()["superbill_includes_diagnosis"] is False


def test_pays_without_insurance_is_unanswered_until_set_and_each_edit_is_audited(
    client: TestClient, sample_patient_data: dict[str, Any], mock_audit_service: AuditService
) -> None:
    """Null means nobody has answered; a clinician's edit sets or clears it, audited by name."""
    created = client.post("/api/patients", json=sample_patient_data).json()
    assert created["pays_without_insurance"] is None
    url = f"/api/patients/{created['id']}"

    assert (
        client.patch(url, json={"pays_without_insurance": True}).json()["pays_without_insurance"]
        is True
    )
    assert client.patch(url, json={"first_name": "Robin"}).json()["pays_without_insurance"] is True
    assert (
        client.patch(url, json={"pays_without_insurance": False}).json()["pays_without_insurance"]
        is False
    )
    assert (
        client.patch(url, json={"pays_without_insurance": None}).json()["pays_without_insurance"]
        is None
    )
    edits = [
        entry.changes
        for entry in audited_entries(mock_audit_service)
        if entry.action == AuditAction.PATIENT_UPDATED
        and "pays_without_insurance" in (entry.changes or {}).get("changed_fields", [])
    ]
    assert len(edits) == 3
    assert all("True" not in str(e) and "False" not in str(e) for e in edits)


def test_update_patient_email_and_phone(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Test updating patient email and phone."""
    # Create patient
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    # Update email and phone
    update_data = {
        "email": "newemail@example.com",
        "phone": "(555) 987-6543",
    }
    response = client.patch(f"/api/patients/{patient_id}", json=update_data)

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["email"] == update_data["email"]
    assert data["phone"] == "+15559876543"


def test_create_patient_with_address_and_sex(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Address and sex on insurance card are settable from intake."""
    payload = {
        **sample_patient_data,
        "address_line1": "123 Main St",
        "address_line2": "Apt 4",
        "city": "Springfield",
        "state": "IL",
        "postal_code": "62704",
        "sex": "F",
    }
    response = client.post("/api/patients", json=payload)

    assert response.status_code == status.HTTP_201_CREATED
    data = response.json()
    assert data["address_line1"] == "123 Main St"
    assert data["city"] == "Springfield"
    assert data["sex"] == "F"


def test_update_patient_address_and_sex(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Address and sex on insurance card are settable from the chart edit form."""
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    update_data = {
        "address_line1": "456 Oak Ave",
        "city": "Shelbyville",
        "state": "IL",
        "postal_code": "62565",
        "sex": "M",
    }
    response = client.patch(f"/api/patients/{patient_id}", json=update_data)

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["address_line1"] == "456 Oak Ave"
    assert data["city"] == "Shelbyville"
    assert data["sex"] == "M"


def test_create_patient_rejects_invalid_sex(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Sex on insurance card is the X12 DMG03 set (M/F/U) only."""
    payload = {**sample_patient_data, "sex": "X"}
    response = client.post("/api/patients", json=payload)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


# Archive (soft-delete) and reactivate: no window before the hard purge


def test_restore_patient_happy_path(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Restore brings a soft-deleted patient back into the live listing."""
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    delete_response = client.request(
        "DELETE",
        f"/api/patients/{patient_id}",
        json={"acknowledged_retention_obligation": True},
    )
    assert delete_response.status_code == status.HTTP_200_OK
    # Live read hides the soft-deleted patient.
    assert client.get(f"/api/patients/{patient_id}").status_code == status.HTTP_404_NOT_FOUND

    restore_response = client.post(f"/api/patients/{patient_id}/restore")
    assert restore_response.status_code == status.HTTP_200_OK
    body = restore_response.json()
    assert body["id"] == patient_id
    # Live response: deleted_at is surfaced only on the archived listing.
    assert body["deleted_at"] is None

    # Patient is back on the live listing and a regular GET succeeds.
    list_response = client.get("/api/patients")
    assert list_response.status_code == status.HTTP_200_OK
    assert any(p["id"] == patient_id for p in list_response.json()["data"])
    assert client.get(f"/api/patients/{patient_id}").status_code == status.HTTP_200_OK


def test_restore_patient_not_soft_deleted_returns_404(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Restoring a live (never-deleted) patient is a 404 — same as a missing id."""
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    response = client.post(f"/api/patients/{patient_id}/restore")
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_restore_patient_unknown_id_returns_404(client: TestClient) -> None:
    """Restoring an id that never existed is a 404."""
    response = client.post("/api/patients/does-not-exist/restore")
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_restore_patient_archived_90_days_ago(
    client: TestClient,
    mock_repo: Any,
    sample_patient_data: dict[str, Any],
) -> None:
    """A client archived long past the sessions' 30-day window is listed and reactivates."""
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    delete_response = client.request(
        "DELETE",
        f"/api/patients/{patient_id}",
        json={"acknowledged_retention_obligation": True},
    )
    assert delete_response.status_code == status.HTTP_200_OK
    mock_repo._deleted_at[patient_id] = utc_now() - timedelta(days=90)

    listed = client.get("/api/patients?include_deleted=recent")
    assert [p["id"] for p in listed.json()["data"]] == [patient_id]

    response = client.post(f"/api/patients/{patient_id}/restore")
    assert response.status_code == status.HTTP_200_OK
    assert client.get(f"/api/patients/{patient_id}").status_code == status.HTTP_200_OK


def test_restore_patient_other_user_returns_404(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """User B cannot restore User A's soft-deleted patient."""
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]
    client.request(
        "DELETE",
        f"/api/patients/{patient_id}",
        json={"acknowledged_retention_obligation": True},
    )

    user2 = User(
        id="user2",
        email="user2@example.com",
        name="Test User 2",
        created_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_accepted_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_version="2024-01-01",
    )
    app.dependency_overrides[get_current_user_id] = lambda: "user2"
    app.dependency_overrides[require_baa_acceptance] = lambda: user2

    response = client.post(f"/api/patients/{patient_id}/restore")
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_list_patients_default_excludes_soft_deleted(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Default list excludes soft-deleted patients."""
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]
    client.post("/api/patients", json={"first_name": "Jane", "last_name": "Smith"})

    client.request(
        "DELETE",
        f"/api/patients/{patient_id}",
        json={"acknowledged_retention_obligation": True},
    )

    response = client.get("/api/patients")
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert len(data["data"]) == 1
    assert data["data"][0]["first_name"] == "Jane"
    assert all(p["id"] != patient_id for p in data["data"])


def test_list_patients_include_deleted_recent_returns_soft_deleted(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """``include_deleted=recent`` returns archived patients, not live ones."""
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]
    # Live patient that should NOT appear in the archived listing.
    client.post("/api/patients", json={"first_name": "Jane", "last_name": "Smith"})

    client.request(
        "DELETE",
        f"/api/patients/{patient_id}",
        json={"acknowledged_retention_obligation": True},
    )

    response = client.get("/api/patients?include_deleted=recent")
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["total"] == 1
    [row] = data["data"]
    assert row["id"] == patient_id
    assert row["first_name"] == "John"
    assert row["deleted_at"] is not None


def test_list_patients_include_deleted_recent_is_paginated(client: TestClient) -> None:
    ids = []
    for last in ("Avery", "Brooks", "Chen"):
        created = client.post("/api/patients", json={"first_name": "Sam", "last_name": last})
        ids.append(created.json()["id"])
        client.request(
            "DELETE",
            f"/api/patients/{ids[-1]}",
            json={"acknowledged_retention_obligation": True},
        )

    first = client.get("/api/patients?include_deleted=recent&page=1&page_size=2").json()
    second = client.get("/api/patients?include_deleted=recent&page=2&page_size=2").json()

    assert (first["total"], first["page"], first["page_size"]) == (3, 1, 2)
    assert [p["id"] for p in first["data"]] == ids[:2]
    assert [p["id"] for p in second["data"]] == ids[2:]


# ─── Chart closure (THERAPY-hek) ────────────────────────────────────────


def test_close_chart_sets_timestamp_and_reason(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """POST /close-chart stamps chart_closed_at and stores the reason."""
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]
    assert create_response.json()["chart_closed_at"] is None

    response = client.post(
        f"/api/patients/{patient_id}/close-chart",
        json={"closure_reason": "Care episode complete"},
    )
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["chart_closed_at"] is not None
    assert data["chart_closure_reason"] == "Care episode complete"
    # Status enum unchanged — closure is orthogonal.
    assert data["status"] == "active"


def test_close_chart_without_reason_is_allowed(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """closure_reason is optional."""
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    response = client.post(f"/api/patients/{patient_id}/close-chart", json={})
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["chart_closed_at"] is not None
    assert data["chart_closure_reason"] is None


def test_closed_chart_still_appears_in_list_and_get(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """Chart closure does NOT hide the patient from reads (orthogonal to soft-delete)."""
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    client.post(f"/api/patients/{patient_id}/close-chart", json={})

    list_response = client.get("/api/patients")
    assert list_response.status_code == status.HTTP_200_OK
    ids = [p["id"] for p in list_response.json()["data"]]
    assert patient_id in ids

    get_response = client.get(f"/api/patients/{patient_id}")
    assert get_response.status_code == status.HTTP_200_OK
    assert get_response.json()["chart_closed_at"] is not None


def test_reopen_chart_clears_fields(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """POST /reopen-chart clears both chart_closed_at and chart_closure_reason."""
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    client.post(
        f"/api/patients/{patient_id}/close-chart",
        json={"closure_reason": "Done"},
    )

    response = client.post(f"/api/patients/{patient_id}/reopen-chart")
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["chart_closed_at"] is None
    assert data["chart_closure_reason"] is None


def test_close_chart_patient_not_found(client: TestClient) -> None:
    """Unknown patient_id returns 404."""
    response = client.post(
        "/api/patients/nonexistent-id/close-chart",
        json={"closure_reason": "x"},
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_reopen_chart_patient_not_found(client: TestClient) -> None:
    """Unknown patient_id returns 404."""
    response = client.post("/api/patients/nonexistent-id/reopen-chart")
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_close_chart_other_user_returns_404(
    client: TestClient, sample_patient_data: dict[str, Any]
) -> None:
    """User A cannot close User B's chart."""
    create_response = client.post("/api/patients", json=sample_patient_data)
    patient_id = create_response.json()["id"]

    user2 = User(
        id="user2",
        email="user2@example.com",
        name="Test User 2",
        created_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_accepted_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_version="2024-01-01",
    )
    app.dependency_overrides[get_current_user_id] = lambda: "user2"
    app.dependency_overrides[require_baa_acceptance] = lambda: user2

    response = client.post(f"/api/patients/{patient_id}/close-chart", json={})
    assert response.status_code == status.HTTP_404_NOT_FOUND


def _archive(client: TestClient, first: str, last: str) -> str:
    patient_id: str = client.post(
        "/api/patients", json={"first_name": first, "last_name": last}
    ).json()["id"]
    client.request(
        "DELETE",
        f"/api/patients/{patient_id}",
        json={"acknowledged_retention_obligation": True},
    )
    return patient_id


def test_include_archived_search_returns_live_and_archived_matches_flagged(
    client: TestClient, mock_audit_service: AuditService
) -> None:
    live = client.post("/api/patients", json={"first_name": "Ada", "last_name": "Doe"}).json()["id"]
    archived = _archive(client, "Bea", "Doe")
    _archive(client, "Cy", "Other")

    response = client.get("/api/patients?search=doe&include_archived=true")

    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["total"] == 2
    flags = {p["id"]: (p["archived"], p["deleted_at"] is not None) for p in data["data"]}
    assert flags == {live: (False, False), archived: (True, True)}
    viewed = [
        entry.resource_id
        for entry in audited_entries(mock_audit_service)
        if entry.action == AuditAction.PATIENT_VIEWED.value
    ]
    assert sorted(viewed) == sorted([live, archived])


def test_include_archived_is_ignored_without_a_search(client: TestClient) -> None:
    live = client.post("/api/patients", json={"first_name": "Ada", "last_name": "Doe"}).json()["id"]
    _archive(client, "Bea", "Doe")

    for query in ("include_archived=true", "include_archived=true&search="):
        data = client.get(f"/api/patients?{query}").json()
        assert [(p["id"], p["archived"]) for p in data["data"]] == [(live, False)]
        assert data["total"] == 1


def test_search_without_include_archived_lists_live_only(client: TestClient) -> None:
    live = client.post("/api/patients", json={"first_name": "Ada", "last_name": "Doe"}).json()["id"]
    _archive(client, "Bea", "Doe")

    data = client.get("/api/patients?search=doe").json()
    assert [(p["id"], p["archived"]) for p in data["data"]] == [(live, False)]


def test_include_archived_search_is_paginated(client: TestClient) -> None:
    client.post("/api/patients", json={"first_name": "Ada", "last_name": "Doe"})
    archived = _archive(client, "Bea", "Doe")

    data = client.get("/api/patients?search=doe&include_archived=true&page=2&page_size=1").json()
    assert data["total"] == 2
    assert [p["id"] for p in data["data"]] == [archived]


def test_include_archived_search_leaves_out_other_clinicians_clients(
    client: TestClient,
) -> None:
    _archive(client, "Bea", "Doe")

    user2 = User(
        id="user2",
        email="user2@example.com",
        name="Test User 2",
        created_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_accepted_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_version="2024-01-01",
    )
    app.dependency_overrides[get_current_user_id] = lambda: "user2"
    app.dependency_overrides[require_baa_acceptance] = lambda: user2
    data = client.get("/api/patients?search=doe&include_archived=true").json()
    assert data["data"] == []
    assert data["total"] == 0
