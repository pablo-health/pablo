# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""HTTP-level tests for the medications API.

Covers:
- create 201 + response fields
- list active-first ordering
- ?status=active filter
- update status -> discontinued auto-sets stopped_at
- soft-delete 204 then absent from list
- cross-patient isolation (IDOR 404)
- 404 on unknown medication_id in PATCH/DELETE
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

import pytest
from app.main import app
from app.medications.repository import InMemoryMedicationRepository
from app.medications.router import get_medication_repository, get_medication_service
from app.medications.service import MedicationService
from app.models import AuditAction
from app.models.audit import AuditLogEntry  # noqa: TC002 — runtime return type
from app.repositories import InMemoryPatientRepository  # noqa: TC002 — runtime fixture type
from app.services import AuditService  # noqa: TC002 — runtime fixture type
from app.utcnow import utc_now
from fastapi.testclient import TestClient  # noqa: TC002 — runtime fixture type

from tests.patient_seeds import seed_patient

from .conftest import audited_entries

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def medication_repo() -> InMemoryMedicationRepository:
    """Fresh repo with universal access open."""
    repo = InMemoryMedicationRepository()
    repo.grant_all_access()
    return repo


@pytest.fixture
def restricted_repo() -> InMemoryMedicationRepository:
    """Fresh repo with NO access pre-granted (for IDOR tests)."""
    return InMemoryMedicationRepository()


@pytest.fixture
def client_with_repo(
    client: TestClient,
    medication_repo: InMemoryMedicationRepository,
    mock_repo: InMemoryPatientRepository,
    mock_user_id: str,
) -> TestClient:
    """TestClient wired to the open-access medication repo, the caller holding ``_PATIENT_ID``."""
    seed_patient(mock_repo, mock_user_id, patient_id=_PATIENT_ID)
    app.dependency_overrides[get_medication_repository] = lambda: medication_repo
    app.dependency_overrides[get_medication_service] = lambda: MedicationService(medication_repo)
    return client


@pytest.fixture
def restricted_client(
    client: TestClient,
    restricted_repo: InMemoryMedicationRepository,
) -> TestClient:
    """TestClient wired to the access-controlled repo."""
    app.dependency_overrides[get_medication_repository] = lambda: restricted_repo
    app.dependency_overrides[get_medication_service] = lambda: MedicationService(restricted_repo)
    return client


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_PATIENT_ID = str(uuid.uuid4())
_OTHER_PATIENT_ID = str(uuid.uuid4())


def _med_body(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "drug_name": "Sertraline",
        "dose": "50mg daily",
        "status": "active",
    }
    base.update(overrides)
    return base


def _create_med(
    client: TestClient,
    patient_id: str = _PATIENT_ID,
    **overrides: Any,
) -> dict[str, Any]:
    resp = client.post(
        f"/api/patients/{patient_id}/medications",
        json=_med_body(**overrides),
    )
    assert resp.status_code == 201, resp.text
    data: dict[str, Any] = resp.json()
    return data


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


class TestCreateMedication:
    def test_create_returns_201_with_fields(self, client_with_repo: TestClient) -> None:
        resp = client_with_repo.post(
            f"/api/patients/{_PATIENT_ID}/medications",
            json=_med_body(),
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["drug_name"] == "Sertraline"
        assert body["dose"] == "50mg daily"
        assert body["status"] == "active"
        assert body["patient_id"] == _PATIENT_ID
        assert "id" in body
        assert "created_at" in body
        assert "updated_at" in body
        assert "created_by" in body
        assert body["stopped_at"] is None

    def test_create_with_started_at_and_notes(self, client_with_repo: TestClient) -> None:
        resp = client_with_repo.post(
            f"/api/patients/{_PATIENT_ID}/medications",
            json=_med_body(started_at="2026-01-15", notes="Titrating slowly"),
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["started_at"] == "2026-01-15"
        assert body["notes"] == "Titrating slowly"

    def test_create_default_status_is_active(self, client_with_repo: TestClient) -> None:
        body = {"drug_name": "Fluoxetine", "dose": "20mg daily"}
        resp = client_with_repo.post(
            f"/api/patients/{_PATIENT_ID}/medications",
            json=body,
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["status"] == "active"

    def test_create_with_frequency_and_category(self, client_with_repo: TestClient) -> None:
        body = _create_med(
            client_with_repo, dose="50 mg", frequency="every morning", category="psychiatric"
        )
        assert body["frequency"] == "every morning"
        assert body["category"] == "psychiatric"

    def test_frequency_and_category_default_to_none(self, client_with_repo: TestClient) -> None:
        body = _create_med(client_with_repo)
        assert body["frequency"] is None
        assert body["category"] is None

    def test_an_unknown_category_is_refused(self, client_with_repo: TestClient) -> None:
        resp = client_with_repo.post(
            f"/api/patients/{_PATIENT_ID}/medications",
            json=_med_body(category="supplement"),
        )
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# List
# ---------------------------------------------------------------------------


class TestListMedications:
    def test_list_returns_created_medications(self, client_with_repo: TestClient) -> None:
        _create_med(client_with_repo)
        _create_med(client_with_repo, drug_name="Buspirone", dose="10mg twice daily")
        resp = client_with_repo.get(f"/api/patients/{_PATIENT_ID}/medications")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 2
        assert len(body["data"]) == 2

    def test_list_active_first_ordering(self, client_with_repo: TestClient) -> None:
        """Active records appear before discontinued ones."""
        _create_med(client_with_repo, drug_name="Med A", status="discontinued")
        _create_med(client_with_repo, drug_name="Med B", status="active")
        resp = client_with_repo.get(f"/api/patients/{_PATIENT_ID}/medications")
        assert resp.status_code == 200
        items = resp.json()["data"]
        assert len(items) == 2
        assert items[0]["status"] == "active"
        assert items[1]["status"] == "discontinued"

    def test_list_status_filter(self, client_with_repo: TestClient) -> None:
        """?status=active returns only active medications."""
        _create_med(client_with_repo, drug_name="Active Med", status="active")
        _create_med(client_with_repo, drug_name="Stopped Med", status="discontinued")
        resp = client_with_repo.get(f"/api/patients/{_PATIENT_ID}/medications?status=active")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        assert body["data"][0]["drug_name"] == "Active Med"

    def test_list_excludes_soft_deleted(self, client_with_repo: TestClient) -> None:
        created = _create_med(client_with_repo)
        del_resp = client_with_repo.delete(
            f"/api/patients/{_PATIENT_ID}/medications/{created['id']}"
        )
        assert del_resp.status_code == 204
        resp = client_with_repo.get(f"/api/patients/{_PATIENT_ID}/medications")
        assert resp.status_code == 200
        assert resp.json()["total"] == 0

    def test_list_404_for_unknown_patient(self, client_with_repo: TestClient) -> None:
        resp = client_with_repo.get(f"/api/patients/{uuid.uuid4()}/medications")
        assert resp.status_code == 404

    def test_list_empty_for_patient_with_no_medications(self, client_with_repo: TestClient) -> None:
        resp = client_with_repo.get(f"/api/patients/{_PATIENT_ID}/medications")
        assert resp.status_code == 200
        assert resp.json() == {"data": [], "total": 0}


# ---------------------------------------------------------------------------
# Update
# ---------------------------------------------------------------------------


class TestUpdateMedication:
    def test_update_drug_name(self, client_with_repo: TestClient) -> None:
        created = _create_med(client_with_repo)
        resp = client_with_repo.patch(
            f"/api/patients/{_PATIENT_ID}/medications/{created['id']}",
            json={"drug_name": "Sertraline (generic)"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["drug_name"] == "Sertraline (generic)"

    def test_update_status_to_discontinued_sets_stopped_at(
        self, client_with_repo: TestClient
    ) -> None:
        """Transitioning to discontinued without providing stopped_at auto-sets today."""
        created = _create_med(client_with_repo)
        resp = client_with_repo.patch(
            f"/api/patients/{_PATIENT_ID}/medications/{created['id']}",
            json={"status": "discontinued"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "discontinued"
        assert body["stopped_at"] == utc_now().date().isoformat()

    def test_update_status_to_discontinued_with_explicit_stopped_at(
        self, client_with_repo: TestClient
    ) -> None:
        explicit_date = (date.today() - timedelta(days=7)).isoformat()
        created = _create_med(client_with_repo)
        resp = client_with_repo.patch(
            f"/api/patients/{_PATIENT_ID}/medications/{created['id']}",
            json={"status": "discontinued", "stopped_at": explicit_date},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["stopped_at"] == explicit_date

    def test_update_discontinued_with_stop_reason(self, client_with_repo: TestClient) -> None:
        """A free-text reason can be recorded when a medication is stopped."""
        created = _create_med(client_with_repo)
        resp = client_with_repo.patch(
            f"/api/patients/{_PATIENT_ID}/medications/{created['id']}",
            json={"status": "discontinued", "stop_reason": "side effects"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "discontinued"
        assert body["stop_reason"] == "side effects"

    def test_create_stop_reason_defaults_to_none(self, client_with_repo: TestClient) -> None:
        assert _create_med(client_with_repo)["stop_reason"] is None

    def test_update_started_at(self, client_with_repo: TestClient) -> None:
        """A medication's start date can be edited after creation."""
        created = _create_med(client_with_repo)
        new_date = "2026-02-20"
        resp = client_with_repo.patch(
            f"/api/patients/{_PATIENT_ID}/medications/{created['id']}",
            json={"started_at": new_date},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["started_at"] == new_date

    def test_update_frequency_without_touching_the_dose(self, client_with_repo: TestClient) -> None:
        created = _create_med(client_with_repo, dose="50 mg", frequency="every morning")
        resp = client_with_repo.patch(
            f"/api/patients/{_PATIENT_ID}/medications/{created['id']}",
            json={"frequency": "50 mg AM / 25 mg PM", "category": "psychiatric"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["dose"] == "50 mg"
        assert body["frequency"] == "50 mg AM / 25 mg PM"
        assert body["category"] == "psychiatric"

    def test_frequency_and_category_clear_when_sent_as_null(
        self, client_with_repo: TestClient
    ) -> None:
        created = _create_med(client_with_repo, frequency="daily", category="other")
        resp = client_with_repo.patch(
            f"/api/patients/{_PATIENT_ID}/medications/{created['id']}",
            json={"frequency": None, "category": None},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["frequency"] is None
        assert resp.json()["category"] is None

    def test_a_patch_without_them_keeps_frequency_and_category(
        self, client_with_repo: TestClient
    ) -> None:
        created = _create_med(client_with_repo, frequency="daily", category="other")
        resp = client_with_repo.patch(
            f"/api/patients/{_PATIENT_ID}/medications/{created['id']}",
            json={"dose": "20 mg"},
        )
        assert resp.json()["frequency"] == "daily"
        assert resp.json()["category"] == "other"

    def test_the_clinicians_flags_are_set_kept_and_cleared(
        self, client_with_repo: TestClient
    ) -> None:
        created = _create_med(client_with_repo, drug_name="Lithium", interruption_risk=False)
        assert (created["controlled"], created["interruption_risk"]) == (None, False)
        url = f"/api/patients/{_PATIENT_ID}/medications/{created['id']}"

        flagged = client_with_repo.patch(url, json={"controlled": True}).json()
        assert (flagged["controlled"], flagged["interruption_risk"]) == (True, False)

        kept = client_with_repo.patch(url, json={"dose": "450 mg"}).json()
        assert (kept["controlled"], kept["interruption_risk"]) == (True, False)

        # Sent as null, either goes back to the default.
        cleared = client_with_repo.patch(url, json={"interruption_risk": None}).json()
        assert (cleared["controlled"], cleared["interruption_risk"]) == (True, None)

    def test_each_medication_says_what_the_default_list_holds_for_it(
        self, client_with_repo: TestClient
    ) -> None:
        """The chart shows "Default (Yes)" or "Default (No)"; the list lives here, not there."""
        lithium = _create_med(client_with_repo, drug_name="Lithium carbonate ER")
        sertraline = _create_med(client_with_repo, drug_name="Sertraline")
        assert lithium["interruption_risk_default"] is True
        assert sertraline["interruption_risk_default"] is False

        # The clinician's own call is kept beside it, never folded into it.
        url = f"/api/patients/{_PATIENT_ID}/medications/{lithium['id']}"
        overridden = client_with_repo.patch(url, json={"interruption_risk": False}).json()
        assert (overridden["interruption_risk"], overridden["interruption_risk_default"]) == (
            False,
            True,
        )

    def test_update_unknown_id_returns_404(self, client_with_repo: TestClient) -> None:
        resp = client_with_repo.patch(
            f"/api/patients/{_PATIENT_ID}/medications/{uuid.uuid4()}",
            json={"drug_name": "Ghost"},
        )
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Soft-delete
# ---------------------------------------------------------------------------


class TestSoftDelete:
    def test_delete_returns_204(self, client_with_repo: TestClient) -> None:
        created = _create_med(client_with_repo)
        resp = client_with_repo.delete(f"/api/patients/{_PATIENT_ID}/medications/{created['id']}")
        assert resp.status_code == 204

    def test_delete_then_absent_from_list(self, client_with_repo: TestClient) -> None:
        created = _create_med(client_with_repo)
        client_with_repo.delete(f"/api/patients/{_PATIENT_ID}/medications/{created['id']}")
        resp = client_with_repo.get(f"/api/patients/{_PATIENT_ID}/medications")
        ids = [m["id"] for m in resp.json()["data"]]
        assert created["id"] not in ids

    def test_delete_unknown_id_returns_404(self, client_with_repo: TestClient) -> None:
        resp = client_with_repo.delete(f"/api/patients/{_PATIENT_ID}/medications/{uuid.uuid4()}")
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Cross-patient isolation (IDOR)
# ---------------------------------------------------------------------------


class TestPatientAccessEnforcement:
    """A user without access to a patient's medications should get 404 / empty list."""

    def test_list_404_for_inaccessible_patient(
        self,
        restricted_client: TestClient,
        restricted_repo: InMemoryMedicationRepository,
        mock_repo: InMemoryPatientRepository,
    ) -> None:
        other_patient = seed_patient(mock_repo, "someone-else").id
        now = utc_now()
        # Seed a medication directly into the repo (bypassing access check)
        restricted_repo._rows["seed-med-1"] = {
            "id": "seed-med-1",
            "patient_id": other_patient,
            "drug_name": "Hidden Med",
            "dose": "10mg",
            "status": "active",
            "started_at": None,
            "stopped_at": None,
            "notes": None,
            "created_by": "someone-else",
            "created_at": now,
            "updated_at": now,
            "deleted_at": None,
        }
        resp = restricted_client.get(f"/api/patients/{other_patient}/medications")
        assert resp.status_code == 404
        assert "Hidden Med" not in resp.text

    def test_create_returns_404_for_inaccessible_patient(
        self, restricted_client: TestClient
    ) -> None:
        """Writing a medication for an inaccessible patient must return 404."""
        other_patient = str(uuid.uuid4())
        resp = restricted_client.post(
            f"/api/patients/{other_patient}/medications",
            json=_med_body(),
        )
        assert resp.status_code == 404

    def test_update_returns_404_for_inaccessible_medication(
        self,
        restricted_client: TestClient,
        restricted_repo: InMemoryMedicationRepository,
    ) -> None:
        other_patient = str(uuid.uuid4())
        now = utc_now()
        restricted_repo._rows["seed-med-2"] = {
            "id": "seed-med-2",
            "patient_id": other_patient,
            "drug_name": "Secret Med",
            "dose": "5mg",
            "status": "active",
            "started_at": None,
            "stopped_at": None,
            "notes": None,
            "created_by": "someone-else",
            "created_at": now,
            "updated_at": now,
            "deleted_at": None,
        }
        resp = restricted_client.patch(
            f"/api/patients/{other_patient}/medications/seed-med-2",
            json={"drug_name": "Hacked"},
        )
        assert resp.status_code == 404

    def test_delete_returns_404_for_inaccessible_medication(
        self,
        restricted_client: TestClient,
        restricted_repo: InMemoryMedicationRepository,
    ) -> None:
        other_patient = str(uuid.uuid4())
        now = utc_now()
        restricted_repo._rows["seed-med-3"] = {
            "id": "seed-med-3",
            "patient_id": other_patient,
            "drug_name": "Secret Med",
            "dose": "5mg",
            "status": "active",
            "started_at": None,
            "stopped_at": None,
            "notes": None,
            "created_by": "someone-else",
            "created_at": now,
            "updated_at": now,
            "deleted_at": None,
        }
        resp = restricted_client.delete(f"/api/patients/{other_patient}/medications/seed-med-3")
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------


def _only_entry(audit: AuditService) -> AuditLogEntry:
    entries = audited_entries(audit)
    assert len(entries) == 1, [e.action for e in entries]
    return entries[0]


class TestAudit:
    """Each route writes one row naming the client; a refused one writes none."""

    def test_create(self, client_with_repo: TestClient, mock_audit_service: AuditService) -> None:
        med = _create_med(client_with_repo)
        entry = _only_entry(mock_audit_service)
        assert (entry.action, entry.resource_type) == (AuditAction.MEDICATION_ADDED, "medication")
        assert (entry.resource_id, entry.patient_id) == (med["id"], _PATIENT_ID)
        assert entry.changes is None

    def test_list(self, client_with_repo: TestClient, mock_audit_service: AuditService) -> None:
        resp = client_with_repo.get(f"/api/patients/{_PATIENT_ID}/medications")
        assert resp.status_code == 200
        entry = _only_entry(mock_audit_service)
        assert entry.action == AuditAction.MEDICATION_LISTED
        assert (entry.resource_id, entry.patient_id) == (_PATIENT_ID, _PATIENT_ID)

    def test_update_names_fields_not_values(
        self, client_with_repo: TestClient, mock_audit_service: AuditService
    ) -> None:
        med = _create_med(client_with_repo)
        resp = client_with_repo.patch(
            f"/api/patients/{_PATIENT_ID}/medications/{med['id']}",
            json={"drug_name": "Fluoxetine", "dose": "20mg"},
        )
        assert resp.status_code == 200, resp.text
        entry = audited_entries(mock_audit_service)[-1]
        assert entry.action == AuditAction.MEDICATION_UPDATED
        assert (entry.resource_id, entry.patient_id) == (med["id"], _PATIENT_ID)
        assert entry.changes == {"changed_fields": ["dose", "drug_name"]}

    def test_delete(self, client_with_repo: TestClient, mock_audit_service: AuditService) -> None:
        med = _create_med(client_with_repo)
        resp = client_with_repo.delete(f"/api/patients/{_PATIENT_ID}/medications/{med['id']}")
        assert resp.status_code == 204
        entry = audited_entries(mock_audit_service)[-1]
        assert entry.action == AuditAction.MEDICATION_DELETED
        assert (entry.resource_id, entry.patient_id) == (med["id"], _PATIENT_ID)

    def test_delete_names_the_records_client_not_the_urls(
        self, client_with_repo: TestClient, mock_audit_service: AuditService
    ) -> None:
        med = _create_med(client_with_repo)
        url = f"/api/patients/{_OTHER_PATIENT_ID}/medications/{med['id']}"
        assert client_with_repo.delete(url).status_code == 204
        assert audited_entries(mock_audit_service)[-1].patient_id == _PATIENT_ID

    def test_refused_requests_write_nothing(
        self, client_with_repo: TestClient, mock_audit_service: AuditService
    ) -> None:
        unknown = str(uuid.uuid4())
        base = f"/api/patients/{_PATIENT_ID}/medications"
        assert client_with_repo.get(f"/api/patients/{unknown}/medications").status_code == 404
        assert client_with_repo.patch(f"{base}/{unknown}", json={"dose": "1mg"}).status_code == 404
        assert client_with_repo.delete(f"{base}/{unknown}").status_code == 404
        assert audited_entries(mock_audit_service) == []

    def test_refused_create_writes_nothing(
        self, restricted_client: TestClient, mock_audit_service: AuditService
    ) -> None:
        resp = restricted_client.post(f"/api/patients/{_PATIENT_ID}/medications", json=_med_body())
        assert resp.status_code == 404
        assert audited_entries(mock_audit_service) == []
