# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The single-client read says whether the client has coverage on file."""

from typing import Any

from app.models.coverage import PatientCoverage
from app.repositories.coverage import InMemoryPatientCoverageRepository
from app.utcnow import utc_now
from fastapi import status
from fastapi.testclient import TestClient


def _put_on_file(repo: InMemoryPatientCoverageRepository, patient_id: str, *, active: bool) -> None:
    now = utc_now()
    repo.create(
        PatientCoverage(
            id=f"cov-{patient_id}",
            patient_id=patient_id,
            payer_id="payer-1",
            member_id="M123",
            active=active,
            created_at=now,
            updated_at=now,
        )
    )


def test_client_with_coverage_reads_true(
    client: TestClient,
    sample_patient_data: dict[str, Any],
    mock_coverage_repo: InMemoryPatientCoverageRepository,
) -> None:
    patient_id = client.post("/api/patients", json=sample_patient_data).json()["id"]
    _put_on_file(mock_coverage_repo, patient_id, active=True)

    response = client.get(f"/api/patients/{patient_id}")

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["has_active_coverage"] is True


def test_client_without_coverage_reads_false(
    client: TestClient,
    sample_patient_data: dict[str, Any],
    mock_coverage_repo: InMemoryPatientCoverageRepository,
) -> None:
    patient_id = client.post("/api/patients", json=sample_patient_data).json()["id"]
    other_id = client.post("/api/patients", json={"first_name": "Jane", "last_name": "Smith"})
    # Another client's plan, and this client's removed one, are not this client's coverage.
    _put_on_file(mock_coverage_repo, other_id.json()["id"], active=True)
    _put_on_file(mock_coverage_repo, patient_id, active=False)

    response = client.get(f"/api/patients/{patient_id}")

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["has_active_coverage"] is False


def test_list_leaves_the_flag_unset(
    client: TestClient,
    sample_patient_data: dict[str, Any],
    mock_coverage_repo: InMemoryPatientCoverageRepository,
) -> None:
    patient_id = client.post("/api/patients", json=sample_patient_data).json()["id"]
    _put_on_file(mock_coverage_repo, patient_id, active=True)

    rows = client.get("/api/patients").json()["data"]

    assert [row["has_active_coverage"] for row in rows] == [None]
