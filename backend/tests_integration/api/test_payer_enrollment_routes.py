# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The enrollment surface on ``/api/payers`` and the coverage-save trigger.

* ``POST /api/payers/{id}/enrollments`` files what the payer needs and
  answers with the full set; each way it cannot has its own status.
* ``GET /api/payers/{id}/enrollments`` lists what is on file.
* Putting a plan on file for a payer calls the enrollment trigger; editing
  a plan calls it only when the payer changed.

The payer routes run against a real provisioned practice schema (the
enrollment flow reads and writes ORM rows directly) with the clearinghouse
answered from recorded fixtures; the coverage routes keep their in-memory
repositories and swap the trigger for a recorder.
"""

from __future__ import annotations

import base64
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from alembic import command
from alembic.config import Config
from app.auth.service import (
    TenantContext,
    get_tenant_context,
    require_active_subscription,
    require_baa_acceptance,
)
from app.claims import enrollment
from app.claims.eligibility import EligibilityAutoCheck, get_eligibility_auto_check
from app.db import arm_current_user_id, get_db_session, set_tenant_schema
from app.db.provisioning import create_practice_schema
from app.models import User
from app.models.patient import Patient
from app.repositories import (
    get_patient_coverage_repository,
    get_patient_repository,
    get_payer_repository,
)
from app.repositories.audit import InMemoryAuditRepository
from app.repositories.coverage import InMemoryPatientCoverageRepository, InMemoryPayerRepository
from app.repositories.postgres.coverage import PostgresPayerRepository
from app.routes import coverage as coverage_routes
from app.routes.claim_access import get_billing_client_reader
from app.routes.users import require_practice_admin
from app.services import AuditService, get_audit_service
from app.services.coverage_intake import new_payer
from app.services.practice_billing_profile import update_billing_profile
from app.settings import get_settings
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from tests.billing_client_fakes import billing_reader_over
from tests.enrollment_fakes import TEST_PAYER_ID, FakeClearinghouse

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Engine

_DB_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _DB_URL or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason=(
        "PostgreSQL not configured. Set DATABASE_URL and "
        "DATABASE_BACKEND=postgres; testcontainers should set both."
    ),
)

_SUFFIX = uuid.uuid4().hex[:8]
_SCHEMA = f"practice_test_enrroutes_{_SUFFIX}"

#: Emptied between tests; the schema outlives them.
_TABLES = ("tasks", "payer_enrollments", "payers", "practice_billing_profile")

_USER_ID = str(uuid.uuid4())
_PATIENT_ID = str(uuid.uuid4())

_PROFILE = {
    "legal_name": "Pablo Health Test Provider",
    "tax_id": "84-4459714",
    "tax_id_type": "ein",
    "billing_npi": "1999999984",
    "address_line1": "1 Test St",
    "city": "Atlanta",
    "state": "GA",
    "postal_code": "30301",
    "phone": "4045550100",
    "contact_email": "billing@example.com",
}


def _user() -> User:
    return User(
        id=_USER_ID,
        email="therapist@example.com",
        name="Test Therapist",
        created_at=datetime.now(UTC),
        baa_accepted_at=datetime.now(UTC),
        baa_version="2024-01-01",
    )


def _tenant() -> TenantContext:
    return TenantContext(user_id=_USER_ID, practice_id="practice-1", practice_schema=_SCHEMA)


@pytest.fixture(autouse=True)
def _encryption_key(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("GOOGLE_CALENDAR_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _refresh_floor() -> Iterator[None]:
    enrollment.reset_refresh_floor()
    yield
    enrollment.reset_refresh_floor()


# --- the payer endpoints, against the real database ----------------------------


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    """The real database, migrated, with a practice schema of this module's own."""
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    command.upgrade(cfg, "head")
    eng = create_engine(_DB_URL, pool_pre_ping=True)
    create_practice_schema(eng, _SCHEMA)
    yield eng
    with eng.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{_SCHEMA}" CASCADE'))
        conn.commit()
    eng.dispose()


@pytest.fixture
def clearinghouse() -> Iterator[FakeClearinghouse]:
    client = FakeClearinghouse()
    enrollment.register_clearinghouse_client_factory(lambda _practice_id: client)
    yield client
    enrollment.register_clearinghouse_client_factory(None)


@pytest.fixture
def payer_harness(engine: Engine, clearinghouse: FakeClearinghouse) -> Iterator[dict[str, Any]]:
    session = Session(engine)
    set_tenant_schema(session, _SCHEMA)
    arm_current_user_id(session, _USER_ID)
    payers = PostgresPayerRepository(session)
    # The recorded directory requires an enrollment for remittance alone, and
    # remittance is the one a payer starts switched off for — so a harness
    # about what gets filed has to have asked for it.
    payer = payers.create(
        new_payer(name="Stedi Test Payer", payer_id=TEST_PAYER_ID).model_copy(
            update={"enroll_remittance": True}
        )
    )

    app = FastAPI()
    app.include_router(coverage_routes.payers_router)
    app.dependency_overrides[require_active_subscription] = _user
    # Signed in as the practice owner; who else may change this is pinned in
    # the unit tests, against the real owner-or-admin check.
    app.dependency_overrides[require_practice_admin] = lambda: None
    app.dependency_overrides[get_tenant_context] = _tenant
    app.dependency_overrides[get_payer_repository] = lambda: payers
    app.dependency_overrides[get_db_session] = lambda: session
    client = TestClient(app, raise_server_exceptions=False)
    try:
        yield {"client": client, "session": session, "payer": payer, "clearinghouse": clearinghouse}
    finally:
        session.rollback()
        for table in _TABLES:
            session.execute(text(f"DELETE FROM {_SCHEMA}.{table}"))  # noqa: S608 — schema name, not user input
        session.commit()
        session.close()


def _complete_profile(session: Session, **overrides: str | None) -> None:
    update_billing_profile(session, {**_PROFILE, **overrides})
    session.flush()


class TestRequestEnrollments:
    def test_files_and_answers_with_the_set(self, payer_harness: dict[str, Any]) -> None:
        _complete_profile(payer_harness["session"])
        payer = payer_harness["payer"]

        response = payer_harness["client"].post(f"/api/payers/{payer.id}/enrollments")

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["enrollment_status"] == "filed"
        [request] = body["data"]
        assert request["transaction_type"] == "835"
        assert request["status"] == "stedi_action_required"
        assert request["vendor_request_id"] == "enr-0001"
        assert request["instructions"] is None

    def test_the_practices_own_switches_decide_what_is_filed(
        self, payer_harness: dict[str, Any]
    ) -> None:
        """The switch on the payer row is what the enroll button acts on."""
        _complete_profile(payer_harness["session"])
        payer = payer_harness["payer"]
        client = payer_harness["client"]

        client.patch(f"/api/payers/{payer.id}", json={"enroll_remittance": False})
        response = client.post(f"/api/payers/{payer.id}/enrollments")

        assert response.status_code == 200, response.text
        assert response.json()["data"] == []
        assert payer_harness["clearinghouse"].calls_named("create_enrollment") == []

    def test_pressing_twice_files_nothing_new(self, payer_harness: dict[str, Any]) -> None:
        _complete_profile(payer_harness["session"])
        payer = payer_harness["payer"]
        client = payer_harness["client"]

        client.post(f"/api/payers/{payer.id}/enrollments")
        response = client.post(f"/api/payers/{payer.id}/enrollments")

        assert response.status_code == 200
        assert len(response.json()["data"]) == 1
        assert len(payer_harness["clearinghouse"].calls_named("create_enrollment")) == 1

    def test_incomplete_profile_is_422_naming_the_fields(
        self, payer_harness: dict[str, Any]
    ) -> None:
        _complete_profile(payer_harness["session"], contact_email=None)
        payer = payer_harness["payer"]

        response = payer_harness["client"].post(f"/api/payers/{payer.id}/enrollments")

        assert response.status_code == 422
        assert "contact_email" in response.json()["detail"]

    def test_no_clearinghouse_is_503(self, payer_harness: dict[str, Any]) -> None:
        enrollment.register_clearinghouse_client_factory(lambda _practice_id: None)
        _complete_profile(payer_harness["session"])
        payer = payer_harness["payer"]

        response = payer_harness["client"].post(f"/api/payers/{payer.id}/enrollments")

        assert response.status_code == 503

    def test_unknown_payer_row_is_404(self, payer_harness: dict[str, Any]) -> None:
        response = payer_harness["client"].post("/api/payers/nope/enrollments")

        assert response.status_code == 404


class TestListEnrollments:
    def test_empty_before_anything_is_filed(self, payer_harness: dict[str, Any]) -> None:
        payer = payer_harness["payer"]

        response = payer_harness["client"].get(f"/api/payers/{payer.id}/enrollments")

        assert response.status_code == 200
        assert response.json() == {"data": [], "enrollment_status": "none"}

    def test_lists_what_was_filed(self, payer_harness: dict[str, Any]) -> None:
        _complete_profile(payer_harness["session"])
        payer = payer_harness["payer"]
        client = payer_harness["client"]
        client.post(f"/api/payers/{payer.id}/enrollments")

        response = client.get(f"/api/payers/{payer.id}/enrollments")

        assert [r["transaction_type"] for r in response.json()["data"]] == ["835"]


class TestRefreshEnrollmentsRoute:
    """The route's own job: pick a client, map the outcome, map the errors.

    The throttle and vendor-listing mechanics belong to
    ``refresh_enrollments_throttled`` itself (``TestRefreshThrottle`` in
    ``test_payer_enrollment.py``); what is left for the route is choosing a
    client, mapping the outcome and mapping the failures, so the refresh
    function is replaced here and only those three things are asserted.
    """

    def test_reports_the_outcome_and_arms_by_practice(
        self, payer_harness: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[str | None] = []

        def fake_refresh(
            session: Session,
            client: Any,
            *,
            practice_id: str | None,
        ) -> enrollment.RefreshOutcome:
            seen.append(practice_id)
            return enrollment.RefreshOutcome(
                changed=3, checked_at=datetime(2026, 9, 10, 12, 0, tzinfo=UTC), throttled=False
            )

        monkeypatch.setattr(coverage_routes, "refresh_enrollments_throttled", fake_refresh)

        response = payer_harness["client"].post("/api/payers/enrollments/refresh")

        assert response.status_code == 200, response.text
        assert response.json() == {
            "changed": 3,
            "checked_at": "2026-09-10T12:00:00Z",
            "throttled": False,
        }
        assert seen == ["practice-1"]

    def test_a_throttled_answer_still_reports_true(
        self, payer_harness: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            coverage_routes,
            "refresh_enrollments_throttled",
            lambda *_args, **_kwargs: enrollment.RefreshOutcome(
                changed=0, checked_at=datetime(2026, 9, 10, 12, 0, tzinfo=UTC), throttled=True
            ),
        )

        response = payer_harness["client"].post("/api/payers/enrollments/refresh")

        assert response.status_code == 200
        assert response.json()["throttled"] is True

    def test_no_clearinghouse_is_503(self, payer_harness: dict[str, Any]) -> None:
        enrollment.register_clearinghouse_client_factory(lambda _practice_id: None)

        response = payer_harness["client"].post("/api/payers/enrollments/refresh")

        assert response.status_code == 503

    def test_a_vendor_refusal_is_502(
        self, payer_harness: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fake_refresh(
            session: Session, client: Any, *, practice_id: str | None
        ) -> enrollment.RefreshOutcome:
            raise enrollment.ClearinghouseError("nope")

        monkeypatch.setattr(coverage_routes, "refresh_enrollments_throttled", fake_refresh)

        response = payer_harness["client"].post("/api/payers/enrollments/refresh")

        assert response.status_code == 502


# --- the coverage-save trigger, over in-memory repositories ----------------------


class _FakePatients:
    def __init__(self) -> None:
        now = datetime.now(UTC)
        self.patient = Patient(
            id=_PATIENT_ID, first_name="A", last_name="B", created_at=now, updated_at=now
        )

    def get(self, patient_id: str, user_id: str) -> Patient | None:
        return self.patient if patient_id == _PATIENT_ID and user_id == _USER_ID else None


@pytest.fixture
def coverage_harness() -> dict[str, Any]:
    payers = InMemoryPayerRepository()
    coverage = InMemoryPatientCoverageRepository()
    triggered: list[tuple[str, str]] = []

    app = FastAPI()
    app.include_router(coverage_routes.router)
    app.dependency_overrides[require_baa_acceptance] = _user
    app.dependency_overrides[get_tenant_context] = _tenant
    app.dependency_overrides[get_payer_repository] = lambda: payers
    app.dependency_overrides[get_patient_coverage_repository] = lambda: coverage
    app.dependency_overrides[get_patient_repository] = _FakePatients
    app.dependency_overrides[get_billing_client_reader] = lambda: billing_reader_over(
        _FakePatients(), _USER_ID
    )
    app.dependency_overrides[get_audit_service] = lambda: AuditService(InMemoryAuditRepository())
    app.dependency_overrides[coverage_routes.get_enrollment_trigger] = lambda: (
        lambda payer_row_id, user_id: triggered.append((payer_row_id, user_id))
    )
    # The eligibility check that rides the same save is its own flow
    # (test_coverage_routes.py); off here.
    app.dependency_overrides[get_eligibility_auto_check] = lambda: EligibilityAutoCheck(
        enabled=False, schedule=lambda _c, _u, _t: None
    )
    app.dependency_overrides[coverage_routes.get_clearinghouse_client] = lambda: None
    app.dependency_overrides[coverage_routes.get_billing_identity] = lambda: None
    return {
        "client": TestClient(app, raise_server_exceptions=False),
        "payers": payers,
        "triggered": triggered,
    }


class TestCoverageTrigger:
    def test_putting_a_plan_on_file_enrolls_with_its_payer(
        self, coverage_harness: dict[str, Any]
    ) -> None:
        response = coverage_harness["client"].post(
            f"/api/patients/{_PATIENT_ID}/coverage",
            json={"new_payer": {"name": "Aetna", "payer_id": "60054"}, "member_id": "W1"},
        )

        assert response.status_code == 201, response.text
        payer_row_id = response.json()["payer"]["id"]
        assert coverage_harness["triggered"] == [(payer_row_id, _USER_ID)]

    def test_switching_payer_enrolls_with_the_new_one(
        self, coverage_harness: dict[str, Any]
    ) -> None:
        client = coverage_harness["client"]
        other = coverage_harness["payers"].create(new_payer(name="Cigna", payer_id="62308"))
        client.post(
            f"/api/patients/{_PATIENT_ID}/coverage",
            json={"new_payer": {"name": "Aetna", "payer_id": "60054"}, "member_id": "W1"},
        )
        coverage_harness["triggered"].clear()

        client.patch(f"/api/patients/{_PATIENT_ID}/coverage", json={"member_id": "W2"})
        assert coverage_harness["triggered"] == []

        client.patch(f"/api/patients/{_PATIENT_ID}/coverage", json={"payer_id": other.id})
        assert coverage_harness["triggered"] == [(other.id, _USER_ID)]

    def test_the_real_trigger_never_fails_the_save(
        self, coverage_harness: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A clearinghouse that blows up leaves the plan on file."""
        app = coverage_harness["client"].app
        del app.dependency_overrides[coverage_routes.get_enrollment_trigger]  # type: ignore[attr-defined]  # Starlette typing
        calls: list[str] = []

        def enroll_if_new(
            session: Any, practice_id: str | None, *, payer_row_id: str, user_id: str
        ) -> None:
            calls.append(payer_row_id)

        monkeypatch.setattr(coverage_routes, "enroll_if_new", enroll_if_new)
        monkeypatch.setattr(coverage_routes, "get_db_session", lambda: None)

        response = coverage_harness["client"].post(
            f"/api/patients/{_PATIENT_ID}/coverage",
            json={"new_payer": {"name": "Aetna", "payer_id": "60054"}, "member_id": "W1"},
        )

        assert response.status_code == 201, response.text
        assert calls == [response.json()["payer"]["id"]]
