# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""HTTP-level tests for refill requests.

The patient is a real principal, resolved through the actual
``get_patient_context`` dependency with a two-patient resolver and the
session arming patched out, the same harness the secure-messaging suite
uses. The clinician is the ordinary user dependency with explicit grants.

``refills`` is not in the default ``PORTAL_MODULES``, so the shared app does
not mount the patient router. These tests mount the two refill routers on
an app of their own that shares the shared app's dependency overrides and
error handlers — the real routes, not a re-implementation of them. That the
patient router stays unmounted unless configured is asserted at the end.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pytest
from app.api_errors import register_exception_handlers
from app.auth import patient_context as patient_context_module
from app.auth.patient_context import (
    AuthStrength,
    PatientContext,
    PatientCredential,
    PatientResolverRegistry,
    get_patient_resolver_registry,
)
from app.away.service import get_away_acknowledger
from app.main import app, portal_module_routers
from app.models import Patient
from app.models.audit import ACTOR_TYPE_CLINICIAN, ACTOR_TYPE_PATIENT, AuditAction
from app.models.refill_request import RefillRequest
from app.portal.delivery import CapturingNoticeDelivery
from app.portal.factory import get_notice_delivery
from app.portal.modules import MODULE_MARKER_PATHS
from app.rate_limit import REFILL_REQUESTS_PER_MINUTE, reset_refill_request_limiter
from app.repositories import InMemoryPatientRepository, InMemoryRefillRequestRepository
from app.routes.patient_intake_assignments import get_clinician_patient_repository
from app.routes.refill_requests import (
    get_clinician_refill_request_repository,
    get_refill_request_repository,
    patient_refills_router,
    refill_requests_router,
)
from app.services.refill_request_hooks import (
    RefillRequestEvent,
    get_refill_request_hook_registry,
)
from app.services.refill_turnaround import get_practice_today, get_refill_due_clock
from app.services.working_days import WorkingCalendar, due_at
from app.utcnow import utc_now
from fastapi import FastAPI
from fastapi.testclient import TestClient

if TYPE_CHECKING:
    from app.services import AuditService
    from app.services.refill_request_hooks import RefillRequestHookRegistry

_PATIENT_A = "patient-a"
_PATIENT_B = "patient-b"
_TOKEN_A = "credential-of-patient-a"
_TOKEN_B = "credential-of-patient-b"

_MED_A = "med-a-sertraline"
_MED_A_STOPPED = "med-a-stopped"
_MED_B = "med-b-lithium"

PATIENT_BASE = "/api/patient/refills"
CLINICIAN_BASE = "/api/refill-requests"


class _TwoPatientResolver:
    credential_kind = "bearer"

    def resolve(self, credential: PatientCredential) -> PatientContext | None:
        patient_id = {_TOKEN_A: _PATIENT_A, _TOKEN_B: _PATIENT_B}.get(credential.value)
        if patient_id is None:
            return None
        return PatientContext(
            patient_id=patient_id,
            practice_schema="practice_test",
            credential_kind="bearer",
            auth_strength=AuthStrength.STEPPED_UP,
        )


@pytest.fixture
def refill_repo() -> InMemoryRefillRequestRepository:
    repo = InMemoryRefillRequestRepository()
    repo.add_patient(_PATIENT_A, "Ada", "Lovelace", preferred_name="Addie")
    repo.add_patient(_PATIENT_B, "Grace", "Hopper")
    repo.add_medication(_MED_A, _PATIENT_A, "Sertraline", "50 mg")
    repo.add_medication(_MED_A_STOPPED, _PATIENT_A, "Bupropion", "150 mg", active=False)
    repo.add_medication(_MED_B, _PATIENT_B, "Lithium", "300 mg")
    return repo


def _chart(patient_id: str, first: str, last: str, email: str) -> Patient:
    now = utc_now()
    return Patient(
        id=patient_id,
        first_name=first,
        last_name=last,
        email=email,
        created_at=now,
        updated_at=now,
        date_of_birth="1990-03-14",
    )


@pytest.fixture
def patients(mock_user_id: str) -> InMemoryPatientRepository:
    """The charts the decision route reads the patient's address from."""
    repo = InMemoryPatientRepository()
    repo.create(_chart(_PATIENT_A, "Ada", "Lovelace", "ada@example.com"), mock_user_id)
    repo.create(_chart(_PATIENT_B, "Grace", "Hopper", "grace@example.com"), mock_user_id)
    return repo


@pytest.fixture
def notices() -> CapturingNoticeDelivery:
    return CapturingNoticeDelivery()


class _RecordingDueClock:
    """The practice's calendar, without the database: Monday to Friday in New York."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, datetime]] = []

    def __call__(self, practice_schema: str, submitted_at: datetime) -> datetime:
        self.calls.append((practice_schema, submitted_at))
        return due_at(submitted_at, 2, WorkingCalendar(), ZoneInfo("America/New_York"))


@pytest.fixture
def due_clock() -> _RecordingDueClock:
    return _RecordingDueClock()


#: "Today" on the practice's calendar, fixed so a days-left answer has one right date.
_PRACTICE_TODAY = date(2026, 10, 20)


class _RecordingToday:
    def __init__(self) -> None:
        self.calls: list[tuple[str, datetime]] = []

    def __call__(self, practice_schema: str, moment: datetime) -> date:
        self.calls.append((practice_schema, moment))
        return _PRACTICE_TODAY


@pytest.fixture
def practice_today() -> _RecordingToday:
    return _RecordingToday()


@pytest.fixture(autouse=True)
def hooks() -> RefillRequestHookRegistry:
    registry = get_refill_request_hook_registry()
    registry.clear()
    yield registry
    registry.clear()


@pytest.fixture
def refill_client(
    client: TestClient,
    refill_repo: InMemoryRefillRequestRepository,
    patients: InMemoryPatientRepository,
    notices: CapturingNoticeDelivery,
    due_clock: _RecordingDueClock,
    practice_today: _RecordingToday,
    monkeypatch: pytest.MonkeyPatch,
) -> TestClient:
    """Both refill routers on one app, sharing the shared app's overrides.

    Depends on ``client`` for its side effect: that fixture installs the
    clinician, tenant and audit overrides on ``app.dependency_overrides``,
    and this app reads the same dict.
    """
    reset_refill_request_limiter()
    registry = PatientResolverRegistry()
    registry.register(_TwoPatientResolver())
    app.dependency_overrides[get_patient_resolver_registry] = lambda: registry
    app.dependency_overrides[get_refill_request_repository] = lambda: refill_repo
    app.dependency_overrides[get_clinician_refill_request_repository] = lambda: refill_repo
    app.dependency_overrides[get_clinician_patient_repository] = lambda: patients
    app.dependency_overrides[get_notice_delivery] = lambda: notices
    app.dependency_overrides[get_refill_due_clock] = lambda: due_clock
    app.dependency_overrides[get_practice_today] = lambda: practice_today
    monkeypatch.setattr(patient_context_module, "get_db_session", object)
    monkeypatch.setattr(patient_context_module, "set_tenant_schema", lambda _s, _schema: None)
    monkeypatch.setattr(patient_context_module, "arm_current_patient_id", lambda _s, _p: None)

    refill_app = FastAPI()
    refill_app.include_router(patient_refills_router)
    refill_app.include_router(refill_requests_router)
    register_exception_handlers(refill_app)
    refill_app.dependency_overrides = app.dependency_overrides
    return TestClient(refill_app)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _ask(client: TestClient, token: str = _TOKEN_A, **body: object) -> dict:
    payload = body or {"medication_id": _MED_A}
    response = client.post(PATIENT_BASE, json=payload, headers=_auth(token))
    assert response.status_code == 201, response.text
    return response.json()


def _entries(audit: AuditService) -> list:
    return [call.args[0] for call in audit._repo.append.call_args_list]


# ---------------------------------------------------------------------------
# Patient surface
# ---------------------------------------------------------------------------


class TestPatientMedications:
    def test_lists_only_their_own_active_medications(self, refill_client: TestClient) -> None:
        response = refill_client.get(f"{PATIENT_BASE}/medications", headers=_auth(_TOKEN_A))

        assert response.status_code == 200, response.text
        assert response.json() == {
            "data": [{"id": _MED_A, "drug_name": "Sertraline", "dose": "50 mg"}],
            "total": 1,
        }

    def test_requires_a_patient_principal(self, refill_client: TestClient) -> None:
        assert refill_client.get(f"{PATIENT_BASE}/medications").status_code == 401


class TestPatientAsks:
    def test_from_their_list_copies_the_name_and_dose(self, refill_client: TestClient) -> None:
        body = _ask(refill_client, medication_id=_MED_A, pharmacy_text="Main St", patient_note="x")

        assert body["medication_id"] == _MED_A
        assert body["medication_text"] == "Sertraline 50 mg"
        assert body["pharmacy_text"] == "Main St"
        assert body["status"] == "requested"
        assert body["decided_at"] is None
        assert "prescriber_note" not in body
        assert "patient_id" not in body

    def test_by_typing_a_name(self, refill_client: TestClient) -> None:
        body = _ask(refill_client, medication_text="  Hydroxyzine 25 mg  ")

        assert body["medication_id"] is None
        assert body["medication_text"] == "Hydroxyzine 25 mg"

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"medication_id": _MED_A, "medication_text": "Sertraline"},
            {"medication_text": ""},
            {"medication_text": "x" * 201},
            {"medication_id": _MED_A, "patient_note": "x" * 2_001},
        ],
    )
    def test_malformed_requests_are_refused(
        self, refill_client: TestClient, payload: dict[str, object]
    ) -> None:
        response = refill_client.post(PATIENT_BASE, json=payload, headers=_auth(_TOKEN_A))
        assert response.status_code == 422, response.text

    @pytest.mark.parametrize("medication_id", [_MED_B, _MED_A_STOPPED, "no-such-med"])
    def test_a_medication_that_is_not_theirs_and_active_is_a_404(
        self, refill_client: TestClient, medication_id: str
    ) -> None:
        response = refill_client.post(
            PATIENT_BASE, json={"medication_id": medication_id}, headers=_auth(_TOKEN_A)
        )
        assert response.status_code == 404, response.text

    def test_a_patient_id_or_status_in_the_body_is_ignored(
        self, refill_client: TestClient, refill_repo: InMemoryRefillRequestRepository
    ) -> None:
        body = _ask(
            refill_client,
            medication_text="Sertraline",
            patient_id=_PATIENT_B,
            status="approved",
        )

        assert body["status"] == "requested"
        assert [r.id for r in refill_repo.list_for_patient(_PATIENT_A)] == [body["id"]]
        assert refill_repo.list_for_patient(_PATIENT_B) == []

    def test_the_request_is_stamped_with_the_practices_due_time_when_it_arrives(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        due_clock: _RecordingDueClock,
    ) -> None:
        # Catches a request stored with no due time (it would sort last
        # forever) or one dated from anything but its own arrival.
        body = _ask(refill_client, medication_id=_MED_A)

        (stored,) = refill_repo.list_for_patient(_PATIENT_A)
        assert due_clock.calls == [("practice_test", stored.created_at)]
        assert stored.due_at == due_clock(*due_clock.calls[0])
        assert stored.due_at > stored.created_at
        # The practice's own target: the patient's view does not carry it.
        assert "due_at" not in body
        mine = refill_client.get(PATIENT_BASE, headers=_auth(_TOKEN_A)).json()
        assert "due_at" not in mine["data"][0]

    def test_days_left_is_stored_as_the_run_out_date_on_the_practices_calendar(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        practice_today: _RecordingToday,
    ) -> None:
        # Catches the answer counted from the server's UTC day, or dropped.
        body = _ask(refill_client, medication_id=_MED_A, days_left=3)

        (stored,) = refill_repo.list_for_patient(_PATIENT_A)
        assert stored.run_out_date == date(2026, 10, 23)
        assert practice_today.calls == [("practice_test", stored.created_at)]
        # The practice's read: the patient's view does not carry it.
        assert "run_out_date" not in body

    def test_zero_days_left_runs_out_today(
        self, refill_client: TestClient, refill_repo: InMemoryRefillRequestRepository
    ) -> None:
        _ask(refill_client, medication_id=_MED_A, days_left=0)

        (stored,) = refill_repo.list_for_patient(_PATIENT_A)
        assert stored.run_out_date == _PRACTICE_TODAY

    def test_no_days_left_answer_stores_no_run_out_date(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        practice_today: _RecordingToday,
    ) -> None:
        _ask(refill_client, medication_id=_MED_A)

        (stored,) = refill_repo.list_for_patient(_PATIENT_A)
        assert stored.run_out_date is None
        assert practice_today.calls == []

    @pytest.mark.parametrize("days_left", [-1, 366, "soon"])
    def test_a_days_left_out_of_range_is_refused(
        self, refill_client: TestClient, days_left: object
    ) -> None:
        response = refill_client.post(
            PATIENT_BASE,
            json={"medication_id": _MED_A, "days_left": days_left},
            headers=_auth(_TOKEN_A),
        )
        assert response.status_code == 422, response.text

    def test_they_see_their_own_requests_newest_first_and_nobody_elses(
        self, refill_client: TestClient
    ) -> None:
        first = _ask(refill_client, medication_text="First")
        second = _ask(refill_client, medication_text="Second")
        _ask(refill_client, _TOKEN_B, medication_id=_MED_B)

        mine = refill_client.get(PATIENT_BASE, headers=_auth(_TOKEN_A)).json()
        assert [r["id"] for r in mine["data"]] == [second["id"], first["id"]]
        assert mine["total"] == 2

    def test_asking_is_audited_with_the_patient_as_actor_and_no_content(
        self, refill_client: TestClient, mock_audit_service: AuditService
    ) -> None:
        body = _ask(refill_client, medication_id=_MED_A, patient_note="I ran out early")

        created = [e for e in _entries(mock_audit_service) if e.action == "refill_request_created"]
        assert len(created) == 1
        entry = created[0]
        assert entry.actor_type == ACTOR_TYPE_PATIENT
        assert entry.patient_id == _PATIENT_A
        assert entry.resource_id == body["id"]
        assert entry.changes == {
            "from_medication_list": True,
            "has_note": True,
            "has_days_left": False,
        }
        assert "Sertraline" not in str(entry.changes)
        assert "ran out" not in str(entry.changes)

    def test_reading_their_own_requests_is_not_audited(
        self, refill_client: TestClient, mock_audit_service: AuditService
    ) -> None:
        refill_client.get(PATIENT_BASE, headers=_auth(_TOKEN_A))
        refill_client.get(f"{PATIENT_BASE}/medications", headers=_auth(_TOKEN_A))
        assert _entries(mock_audit_service) == []

    def test_asking_is_rate_limited_per_patient(self, refill_client: TestClient) -> None:
        for _ in range(REFILL_REQUESTS_PER_MINUTE):
            _ask(refill_client, medication_text="Sertraline")

        over = refill_client.post(
            PATIENT_BASE, json={"medication_text": "Sertraline"}, headers=_auth(_TOKEN_A)
        )
        assert over.status_code == 429
        # Another patient's budget is their own.
        _ask(refill_client, _TOKEN_B, medication_id=_MED_B)


class _AwayUntilMonday:
    """An acknowledger whose clinician is away for patient A only."""

    def acknowledge_message(self, **_kwargs: object) -> None:
        return None

    def refill_acknowledgment(
        self, *, practice_schema: str | None, patient_id: str, now: datetime
    ) -> str | None:
        assert practice_schema == "practice_test"
        assert now.tzinfo is not None
        return "Your request is in." if patient_id == _PATIENT_A else None


class TestAwayAcknowledgment:
    def test_asking_while_the_clinician_is_away_says_so(self, refill_client: TestClient) -> None:
        app.dependency_overrides[get_away_acknowledger] = _AwayUntilMonday

        assert _ask(refill_client)["away_acknowledgment"] == "Your request is in."
        assert _ask(refill_client, _TOKEN_B, medication_id=_MED_B)["away_acknowledgment"] is None

    def test_nothing_is_said_when_nobody_is_away(self, refill_client: TestClient) -> None:
        assert _ask(refill_client)["away_acknowledgment"] is None

    def test_the_list_never_carries_it(self, refill_client: TestClient) -> None:
        app.dependency_overrides[get_away_acknowledger] = _AwayUntilMonday
        _ask(refill_client)

        listed = refill_client.get(PATIENT_BASE, headers=_auth(_TOKEN_A)).json()["data"]
        assert [row["away_acknowledgment"] for row in listed] == [None]


class TestSubmittedHook:
    def test_fires_once_with_the_request(
        self, refill_client: TestClient, hooks: RefillRequestHookRegistry
    ) -> None:
        seen: list[RefillRequestEvent] = []
        hooks.register(seen.append)

        body = _ask(refill_client, medication_id=_MED_A, patient_note="note")

        assert len(seen) == 1
        event = seen[0]
        assert event.kind == "submitted"
        assert event.request_id == body["id"]
        assert event.patient_id == _PATIENT_A
        assert event.practice_schema == "practice_test"
        assert event.medication_text == "Sertraline 50 mg"
        assert event.patient_note == "note"
        assert event.decided_at is None

    def test_a_raising_hook_does_not_fail_the_request(
        self, refill_client: TestClient, hooks: RefillRequestHookRegistry
    ) -> None:
        seen: list[RefillRequestEvent] = []

        def broken(_event: RefillRequestEvent) -> None:
            raise RuntimeError("downstream is down")

        hooks.register(broken)
        hooks.register(seen.append)

        _ask(refill_client, medication_text="Sertraline")
        assert len(seen) == 1


# ---------------------------------------------------------------------------
# Clinician surface
# ---------------------------------------------------------------------------


def _seed(
    repo: InMemoryRefillRequestRepository,
    request_id: str,
    patient_id: str,
    *,
    minutes_ago: int,
    status: str = "requested",
    due_in_hours: int | None = None,
    medication_id: str | None = None,
    medication_text: str = "Sertraline 50 mg",
    run_out_date: date | None = None,
) -> None:
    created = utc_now() - timedelta(minutes=minutes_ago)
    repo.add(
        RefillRequest(
            id=request_id,
            patient_id=patient_id,
            medication_id=medication_id,
            medication_text=medication_text,
            pharmacy_text=None,
            patient_note=None,
            status=status,
            created_at=created,
            updated_at=created,
            decided_at=None if status == "requested" else created,
            due_at=None if due_in_hours is None else utc_now() + timedelta(hours=due_in_hours),
            run_out_date=run_out_date,
        )
    )


class TestClinicianQueue:
    def test_pending_is_soonest_due_first_then_the_undated_oldest_first(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
    ) -> None:
        # Catches the queue still ordering by arrival, which puts a request
        # that is due today under one that arrived earlier and is due later.
        _seed(refill_repo, "undated", _PATIENT_A, minutes_ago=500)
        _seed(refill_repo, "due-later", _PATIENT_A, minutes_ago=300, due_in_hours=48)
        _seed(refill_repo, "due-today", _PATIENT_A, minutes_ago=5, due_in_hours=3)
        refill_repo.grant_access(_PATIENT_A, mock_user_id)

        body = refill_client.get(CLINICIAN_BASE).json()

        assert [r["id"] for r in body["data"]] == ["due-today", "due-later", "undated"]
        assert body["data"][0]["due_at"] is not None
        assert body["data"][2]["due_at"] is None

    def test_pending_is_oldest_first_and_only_granted_patients(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
    ) -> None:
        _seed(refill_repo, "newer", _PATIENT_A, minutes_ago=5)
        _seed(refill_repo, "older", _PATIENT_A, minutes_ago=50)
        _seed(refill_repo, "answered", _PATIENT_A, minutes_ago=90, status="approved")
        _seed(refill_repo, "not-mine", _PATIENT_B, minutes_ago=100)
        refill_repo.grant_access(_PATIENT_A, mock_user_id)

        body = refill_client.get(CLINICIAN_BASE).json()

        assert [r["id"] for r in body["data"]] == ["older", "newer"]
        assert body["data"][0]["patient_name"] == "Addie Lovelace"
        assert body["data"][0]["patient_id"] == _PATIENT_A

    def test_recent_is_what_was_answered(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
    ) -> None:
        _seed(refill_repo, "waiting", _PATIENT_A, minutes_ago=5)
        _seed(refill_repo, "answered", _PATIENT_A, minutes_ago=9, status="declined")
        refill_repo.grant_access(_PATIENT_A, mock_user_id)

        body = refill_client.get(CLINICIAN_BASE, params={"view": "recent"}).json()
        assert [r["id"] for r in body["data"]] == ["answered"]

    def test_an_unknown_view_is_refused(self, refill_client: TestClient) -> None:
        assert refill_client.get(CLINICIAN_BASE, params={"view": "all"}).status_code == 422

    def test_the_queue_is_audited_as_one_row_naming_each_request(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
        mock_audit_service: AuditService,
    ) -> None:
        _seed(refill_repo, "a1", _PATIENT_A, minutes_ago=5)
        _seed(refill_repo, "a2", _PATIENT_A, minutes_ago=6)
        _seed(refill_repo, "b1", _PATIENT_B, minutes_ago=7)
        refill_repo.grant_access(_PATIENT_A, mock_user_id)
        refill_repo.grant_access(_PATIENT_B, mock_user_id)

        refill_client.get(CLINICIAN_BASE)

        viewed = [
            e
            for e in _entries(mock_audit_service)
            if e.action == AuditAction.REFILL_REQUEST_QUEUE_VIEWED.value
        ]
        assert len(viewed) == 1
        assert viewed[0].via == "list"
        changes = viewed[0].changes
        assert (changes["screen"], changes["view"], changes["count"]) == (
            "refill_queue",
            "pending",
            3,
        )
        assert sorted(changes["ids"]) == ["a1", "a2", "b1"]
        assert changes["patient_ids"] == sorted([_PATIENT_A, _PATIENT_B])


class TestClinicianSeesRisk:
    """The queue carries when the client runs out and two flags (``app.models.refill_risk``)."""

    def _one(self, client: TestClient) -> dict:
        data: list[dict] = client.get(CLINICIAN_BASE).json()["data"]
        (only,) = data
        return only

    def test_the_clients_own_run_out_date(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
    ) -> None:
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5, run_out_date=date(2026, 10, 22))
        refill_repo.grant_access(_PATIENT_A, mock_user_id)

        body = self._one(refill_client)

        assert (body["run_out_date"], body["run_out_source"]) == ("2026-10-22", "client")

    def test_estimated_from_the_last_fill_and_days_supply(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
    ) -> None:
        # Written Sep 1 for 30 days with one refill: the supply lasts to Oct 31.
        refill_repo.add_prescription(
            _PATIENT_A, "Sertraline", written_on=date(2026, 9, 1), days_supply=30, refills=1
        )
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5, medication_id=_MED_A)
        refill_repo.grant_access(_PATIENT_A, mock_user_id)

        body = self._one(refill_client)

        assert (body["run_out_date"], body["run_out_source"]) == ("2026-10-31", "prescription")

    def test_the_clients_answer_wins_over_the_estimate(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
    ) -> None:
        refill_repo.add_prescription(
            _PATIENT_A, "Sertraline", written_on=date(2026, 9, 1), days_supply=30
        )
        _seed(
            refill_repo,
            "r1",
            _PATIENT_A,
            minutes_ago=5,
            medication_id=_MED_A,
            run_out_date=date(2026, 10, 25),
        )
        refill_repo.grant_access(_PATIENT_A, mock_user_id)

        body = self._one(refill_client)

        assert (body["run_out_date"], body["run_out_source"]) == ("2026-10-25", "client")

    def test_a_schedule_ii_prescription_is_controlled_and_not_interruption_risk(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
    ) -> None:
        # A schedule measures misuse potential, not the harm of a missed dose.
        refill_repo.add_prescription(
            _PATIENT_A,
            "Methylphenidate",
            written_on=date(2026, 10, 1),
            schedule="II",
            days_supply=30,
        )
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5, medication_text="Methylphenidate 10 mg")
        refill_repo.grant_access(_PATIENT_A, mock_user_id)

        body = self._one(refill_client)

        assert (body["controlled"], body["interruption_risk"]) == (True, False)

    def test_a_default_list_medication_is_interruption_risk(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
    ) -> None:
        _seed(refill_repo, "r1", _PATIENT_B, minutes_ago=5, medication_id=_MED_B)
        refill_repo.grant_access(_PATIENT_B, mock_user_id)

        body = self._one(refill_client)

        assert (body["interruption_risk"], body["controlled"]) == (True, False)
        assert body["run_out_date"] is None

    def test_the_clinicians_own_flags_win(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
    ) -> None:
        refill_repo.add_medication(
            "med-a-flagged",
            _PATIENT_A,
            "Lithium",
            "300 mg",
            controlled=True,
            interruption_risk=False,
        )
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5, medication_id="med-a-flagged")
        refill_repo.grant_access(_PATIENT_A, mock_user_id)

        body = self._one(refill_client)

        assert (body["controlled"], body["interruption_risk"]) == (True, False)

    def test_an_ordinary_refill_carries_neither_flag(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
    ) -> None:
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5, medication_id=_MED_A)
        refill_repo.grant_access(_PATIENT_A, mock_user_id)

        body = self._one(refill_client)

        assert (body["controlled"], body["interruption_risk"], body["run_out_date"]) == (
            False,
            False,
            None,
        )


class TestClinicianReadsOne:
    def test_with_a_grant_and_audited(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
        mock_audit_service: AuditService,
    ) -> None:
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5)
        refill_repo.grant_access(_PATIENT_A, mock_user_id)

        response = refill_client.get(f"{CLINICIAN_BASE}/r1")

        assert response.status_code == 200, response.text
        assert response.json()["medication_text"] == "Sertraline 50 mg"
        viewed = [e for e in _entries(mock_audit_service) if e.action == "refill_request_viewed"]
        assert [(e.resource_id, e.patient_id, e.actor_type) for e in viewed] == [
            ("r1", _PATIENT_A, ACTOR_TYPE_CLINICIAN)
        ]

    def test_without_a_grant_is_a_404(
        self, refill_client: TestClient, refill_repo: InMemoryRefillRequestRepository
    ) -> None:
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5)
        assert refill_client.get(f"{CLINICIAN_BASE}/r1").status_code == 404


class TestClinicianDecides:
    @pytest.mark.parametrize("decision", ["approved", "needs_visit", "declined"])
    def test_records_the_decision(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
        decision: str,
    ) -> None:
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5)
        refill_repo.grant_access(_PATIENT_A, mock_user_id)

        response = refill_client.post(
            f"{CLINICIAN_BASE}/r1/decision",
            json={"status": decision, "prescriber_note": "sent to CVS"},
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == decision
        assert body["decided_by_user_id"] == mock_user_id
        assert body["decided_at"] is not None
        assert body["prescriber_note"] == "sent to CVS"

    def test_the_patient_sees_the_decision_but_not_the_note(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
    ) -> None:
        request_id = _ask(refill_client, medication_id=_MED_A)["id"]
        refill_repo.grant_access(_PATIENT_A, mock_user_id)
        refill_client.post(
            f"{CLINICIAN_BASE}/{request_id}/decision",
            json={"status": "needs_visit", "prescriber_note": "private"},
        )

        mine = refill_client.get(PATIENT_BASE, headers=_auth(_TOKEN_A)).json()["data"][0]
        assert mine["status"] == "needs_visit"
        assert mine["decided_at"] is not None
        assert "private" not in str(mine)

    def test_a_request_is_decided_once(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
    ) -> None:
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5)
        refill_repo.grant_access(_PATIENT_A, mock_user_id)
        first = refill_client.post(f"{CLINICIAN_BASE}/r1/decision", json={"status": "approved"})
        assert first.status_code == 200

        second = refill_client.post(f"{CLINICIAN_BASE}/r1/decision", json={"status": "declined"})

        assert second.status_code == 409
        assert refill_client.get(f"{CLINICIAN_BASE}/r1").json()["status"] == "approved"

    def test_requested_is_not_a_decision(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
    ) -> None:
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5)
        refill_repo.grant_access(_PATIENT_A, mock_user_id)
        response = refill_client.post(f"{CLINICIAN_BASE}/r1/decision", json={"status": "requested"})
        assert response.status_code == 422

    def test_without_a_grant_is_a_404(
        self, refill_client: TestClient, refill_repo: InMemoryRefillRequestRepository
    ) -> None:
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5)
        response = refill_client.post(f"{CLINICIAN_BASE}/r1/decision", json={"status": "approved"})
        assert response.status_code == 404
        assert refill_repo.list_for_patient(_PATIENT_A)[0].status == "requested"

    def test_is_audited_with_the_decision_and_no_note(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
        mock_audit_service: AuditService,
    ) -> None:
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5)
        refill_repo.grant_access(_PATIENT_A, mock_user_id)
        refill_client.post(
            f"{CLINICIAN_BASE}/r1/decision",
            json={"status": "approved", "prescriber_note": "sent to CVS"},
        )

        decided = [e for e in _entries(mock_audit_service) if e.action == "refill_request_decided"]
        assert len(decided) == 1
        assert decided[0].changes == {"status": "approved", "has_note": True}
        assert decided[0].patient_id == _PATIENT_A

    def test_fires_the_decided_hook(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
        hooks: RefillRequestHookRegistry,
    ) -> None:
        seen: list[RefillRequestEvent] = []
        hooks.register(seen.append)
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5)
        refill_repo.grant_access(_PATIENT_A, mock_user_id)

        refill_client.post(f"{CLINICIAN_BASE}/r1/decision", json={"status": "needs_visit"})

        assert [(e.kind, e.request_id, e.status) for e in seen] == [
            ("decided", "r1", "needs_visit")
        ]
        assert seen[0].decided_at is not None
        assert seen[0].practice_schema == "practice_test"


def _wire_portal_address(monkeypatch: pytest.MonkeyPatch) -> None:
    """A portal origin and a practice slug, so a link can be minted.

    Patched at the seams :mod:`app.portal.notices` reads, as the intake review
    suite does: what is under test is which payload is sent.
    """
    from app.portal import notices as notices_module
    from app.portal.practice_routes import PracticeAddress

    monkeypatch.setattr(
        notices_module, "_resolve_practice", lambda _user_id, _email: ("practice-1", "schema")
    )
    monkeypatch.setattr(
        notices_module,
        "ensure_practice_slug",
        lambda _pid: PracticeAddress(slug="a-practice", display_name="A Practice", enabled=True),
    )
    monkeypatch.setattr(
        notices_module,
        "build_portal_link",
        lambda *, slug: f"https://portal.example.test/portal/{slug}",
    )


class _FailingNotices(CapturingNoticeDelivery):
    def send_notice(self, *, to_email: str, notice: str, link: str) -> None:
        raise RuntimeError("mail server down")


class TestDecisionNotice:
    def test_one_link_only_notice_to_the_patient(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        notices: CapturingNoticeDelivery,
        mock_user_id: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _wire_portal_address(monkeypatch)
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5)
        refill_repo.grant_access(_PATIENT_A, mock_user_id)

        response = refill_client.post(
            f"{CLINICIAN_BASE}/r1/decision",
            json={"status": "declined", "prescriber_note": "sent to CVS"},
        )

        assert response.status_code == 200, response.text
        assert len(notices.sent) == 1
        sent = notices.sent[0]
        assert sent.to_email == "ada@example.com"
        assert sent.notice == "refill_request_decided"
        assert sent.link == "https://portal.example.test/portal/a-practice"

    def test_a_second_answer_sends_nothing_more(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        notices: CapturingNoticeDelivery,
        mock_user_id: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _wire_portal_address(monkeypatch)
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5)
        refill_repo.grant_access(_PATIENT_A, mock_user_id)
        refill_client.post(f"{CLINICIAN_BASE}/r1/decision", json={"status": "approved"})

        second = refill_client.post(f"{CLINICIAN_BASE}/r1/decision", json={"status": "declined"})

        assert second.status_code == 409
        assert len(notices.sent) == 1

    def test_a_failed_send_does_not_fail_the_decision(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        mock_user_id: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _wire_portal_address(monkeypatch)
        app.dependency_overrides[get_notice_delivery] = _FailingNotices
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5)
        refill_repo.grant_access(_PATIENT_A, mock_user_id)

        response = refill_client.post(f"{CLINICIAN_BASE}/r1/decision", json={"status": "approved"})

        assert response.status_code == 200, response.text
        assert refill_repo.list_for_patient(_PATIENT_A)[0].status == "approved"

    def test_a_chart_with_no_email_address_is_not_a_failure(
        self,
        refill_client: TestClient,
        refill_repo: InMemoryRefillRequestRepository,
        patients: InMemoryPatientRepository,
        notices: CapturingNoticeDelivery,
        mock_user_id: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _wire_portal_address(monkeypatch)
        patients.create(_chart(_PATIENT_A, "Ada", "Lovelace", ""), mock_user_id)
        _seed(refill_repo, "r1", _PATIENT_A, minutes_ago=5)
        refill_repo.grant_access(_PATIENT_A, mock_user_id)

        response = refill_client.post(f"{CLINICIAN_BASE}/r1/decision", json={"status": "approved"})

        assert response.status_code == 200, response.text
        assert notices.sent == []


class TestMounting:
    def test_the_patient_router_is_mounted_only_when_configured(self) -> None:
        def paths(modules: list[str]) -> set[str]:
            return {r.path for router in portal_module_routers(modules) for r in router.routes}

        assert MODULE_MARKER_PATHS["refills"] not in paths(["intake", "messaging"])
        assert MODULE_MARKER_PATHS["refills"] in paths(["refills"])

    def test_the_clinician_router_is_always_mounted(self) -> None:
        response = TestClient(app).get(CLINICIAN_BASE)
        assert response.status_code != 404
