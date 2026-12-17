# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Good Faith Estimates on a real practice schema: the deadline sweep, issuing, and the portal.

Storage, the billing profile and the clinician's preferences are stood in for; the rows,
constraints and queries are the ones that ship.
"""

from __future__ import annotations

import itertools
import os
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import pymupdf
import pytest
from app.api_errors import register_exception_handlers
from app.auth.patient_context import AuthStrength, PatientContext, get_patient_context
from app.auth.service import TenantContext, get_tenant_context, require_baa_acceptance
from app.claims import good_faith_estimate_records as records
from app.db import arm_current_user_id, set_tenant_schema
from app.db.good_faith_estimate_models import GoodFaithEstimateRow
from app.db.models import AppointmentTypeRow, PatientClinicianRow, PatientRow
from app.db.platform_models import PlatformUserRow, PracticeRow
from app.db.provisioning import create_practice_schema
from app.models import User
from app.models.audit import AuditAction
from app.permissions import clinician_roles
from app.repositories import (
    get_clinician_profile_repository,
    get_patient_repository,
    get_user_repository,
)
from app.repositories.audit import InMemoryAuditRepository
from app.repositories.postgres.appointment import PostgresAppointmentRepository
from app.repositories.postgres.patient import PostgresPatientRepository
from app.routes import good_faith_estimates as routes
from app.routes.claims import get_billing_profile_loader
from app.routes.superbills import get_billing_tax_id_loader
from app.scheduling_engine.models.appointment import Appointment
from app.services import AuditService, get_audit_service
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session
from tests.test_intake_blank_forms_api import _FakeStorage

from tests_integration.api.test_enrollment_task_routes import (  # noqa: F401 — fixtures, used by name
    _SCHEMA,
    _encryption_key,
    engine,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

_DB_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _DB_URL or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_TZ = ZoneInfo("America/New_York")
_USER_ID = str(uuid.uuid4())
_OTHER_ID = str(uuid.uuid4())
_OTHER_SCHEMA = f"{_SCHEMA}_gfe_b"
_TABLES = (
    "good_faith_estimates",
    "appointments",
    "appointment_types",
    "patient_clinicians",
    "patients",
)
_BOOKED_ON = datetime(2027, 3, 1, 15, 0, tzinfo=UTC)  # Monday 10am New York
_MINUTES = itertools.count()  # one clinician's calendar refuses two bookings at once


def _ny(day: date, hour: int = 0, minute: int = 30) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=_TZ).astimezone(UTC)


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:  # noqa: F811 — the imported fixture
    with Session(engine) as session:
        set_tenant_schema(session, _SCHEMA)
        arm_current_user_id(session, _USER_ID)
        try:
            yield session
        finally:
            session.rollback()
    with engine.connect() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(f'{_SCHEMA}.{t}' for t in _TABLES)} CASCADE"))
        conn.commit()


def _patient(session: Session, *, pays: bool | None = True, rate: int | None = None) -> str:
    patient_id = str(uuid.uuid4())
    session.add(
        PatientRow(
            id=patient_id,
            first_name="Avery",
            last_name="Lane",
            first_name_lower="avery",
            last_name_lower="lane",
            date_of_birth=date(1990, 4, 2),
            status="active",
            session_count=0,
            rate_cents=rate,
            pays_without_insurance=pays,
            created_at=_BOOKED_ON,
            updated_at=_BOOKED_ON,
        )
    )
    session.flush()
    session.add(PatientClinicianRow(patient_id=patient_id, user_id=_USER_ID, granted_by=_USER_ID))
    session.flush()
    return patient_id


def _type(
    session: Session, fee: int | None = 15000, cpt: str = "90837", name: str = "Therapy"
) -> str:
    type_id = str(uuid.uuid4())
    session.add(
        AppointmentTypeRow(id=type_id, user_id=_USER_ID, name=name, default_fee_cents=fee, cpt=cpt)
    )
    session.flush()
    return type_id


def _book(
    session: Session,
    patient_id: str,
    type_id: str | None,
    on: date,
    *,
    weeks: int = 1,
    booked_at: datetime = _BOOKED_ON,
    clinician: str = _USER_ID,
) -> None:
    series = str(uuid.uuid4()) if weeks > 1 else None
    slot = next(_MINUTES) % 14  # hours 8 to 21; other modules book through this too
    arm_current_user_id(session, clinician)  # RLS lets a clinician write only their own bookings
    for i in range(weeks):
        start = _ny(on + timedelta(weeks=i), 8 + slot, 0)
        PostgresAppointmentRepository(session).create(
            Appointment(
                id=series if (series and i == 0) else str(uuid.uuid4()),
                user_id=clinician,
                patient_id=patient_id,
                title="Session",
                start_at=start,
                end_at=start + timedelta(minutes=53),
                duration_minutes=53,
                status="confirmed",
                session_type="Therapy",
                appointment_type_id=type_id,
                recurrence_rule="FREQ=WEEKLY" if series else None,
                recurring_appointment_id=series,
                recurrence_index=i if series else None,
                created_at=booked_at,
                updated_at=booked_at,
            )
        )
    session.flush()
    arm_current_user_id(session, _USER_ID)


def _sweep(session: Session, now: datetime) -> list[str]:
    return records.draft_due_estimates(session, now=now, tz_for=lambda _uid: _TZ)


def _estimates(session: Session, patient_id: str) -> list[GoodFaithEstimateRow]:
    return records.list_for_patient(session, patient_id)


# ---------------------------------------------------------------------------
# The deadline sweep
# ---------------------------------------------------------------------------


def test_five_business_days_ahead_is_drafted_on_the_due_by_day_once(session: Session) -> None:
    patient = _patient(session)
    _book(session, patient, _type(session), date(2027, 3, 8))  # 5 business days ahead
    assert _sweep(session, _ny(date(2027, 3, 1), 16)) == []  # booking day: the packet has time
    made = _sweep(session, _ny(date(2027, 3, 2)))  # 00:30 on the due-by day
    assert len(made) == 1
    assert _sweep(session, _ny(date(2027, 3, 2), 9)) == []  # a second run makes nothing
    [row] = _estimates(session, patient)
    assert (row.status, row.trigger, row.due_by) == ("draft", "scheduled", date(2027, 3, 2))
    assert row.line_items[0]["unit_cents"] == 15000


def test_twelve_business_days_ahead_is_due_in_three(session: Session) -> None:
    patient = _patient(session)
    _book(session, patient, _type(session), date(2027, 3, 17))
    assert _sweep(session, _ny(date(2027, 3, 3))) == []
    assert len(_sweep(session, _ny(date(2027, 3, 4)))) == 1
    [row] = _estimates(session, patient)
    assert row.due_by == date(2027, 3, 4)


def test_two_business_days_ahead_and_insured_clients_get_nothing(session: Session) -> None:
    type_id = _type(session)
    soon = _patient(session)
    _book(session, soon, type_id, date(2027, 3, 3))
    for pays in (False, None):
        insured = _patient(session, pays=pays)
        _book(session, insured, type_id, date(2027, 3, 8))
    assert _sweep(session, _ny(date(2027, 3, 2))) == []
    assert session.execute(select(GoodFaithEstimateRow)).first() is None


def test_no_fee_is_drafted_at_once_without_a_price(session: Session) -> None:
    patient = _patient(session)
    _book(session, patient, _type(session, fee=None), date(2027, 3, 8))
    assert len(_sweep(session, _ny(date(2027, 3, 1), 16))) == 1
    [row] = _estimates(session, patient)
    assert row.line_items[0]["unit_cents"] is None
    assert row.due_by == date(2027, 3, 2)


def _issue(session: Session, row: GoodFaithEstimateRow, now: datetime) -> None:
    records.issue(
        session,
        row,
        provider={"name": "Riverbend", "npi": "1999999984"},
        tax_id="84-4459714",
        issued_by=_USER_ID,
        delivered_via="clinician",
        signature_id=None,
        store_pdf=lambda r: (b"%PDF", f"k/{r.id}.pdf"),
        now=now,
    )


def test_an_issued_estimate_covers_later_bookings_until_the_fee_changes(session: Session) -> None:
    type_id = _type(session)
    patient = _patient(session)
    _book(session, patient, type_id, date(2027, 3, 8), weeks=4)
    _sweep(session, _ny(date(2027, 3, 2)))
    [first] = _estimates(session, patient)
    assert first.period_end == date(2028, 3, 7)
    assert first.line_items[0]["quantity"] == 53
    _issue(session, first, _ny(date(2027, 3, 2), 9))

    # Another booking of the same type at the same fee, inside the period: covered.
    _book(session, patient, type_id, date(2027, 6, 7), booked_at=_ny(date(2027, 5, 3), 10))
    assert _sweep(session, _ny(date(2027, 5, 10), 9)) == []

    # The client's fee changes: the next booking needs a new estimate, which supersedes.
    session.execute(update(PatientRow).where(PatientRow.id == patient).values(rate_cents=12000))
    assert len(_sweep(session, _ny(date(2027, 5, 10), 9))) == 1
    draft = next(r for r in _estimates(session, patient) if r.status == "draft")
    _issue(session, draft, _ny(date(2027, 5, 10), 10))
    session.refresh(first)
    assert first.status == "superseded"
    assert draft.supersedes_id == first.id


def test_a_new_service_carries_the_series_forward_so_superseding_loses_nothing(
    session: Session,
) -> None:
    patient = _patient(session)
    _book(session, patient, _type(session), date(2027, 3, 8), weeks=8)
    _sweep(session, _ny(date(2027, 3, 2)))
    [series] = _estimates(session, patient)
    _issue(session, series, _ny(date(2027, 3, 2), 9))

    family = _type(session, fee=20000, cpt="90847", name="Family")
    _book(session, patient, family, date(2027, 4, 19), booked_at=_ny(date(2027, 4, 5), 10))
    [draft_id] = _sweep(session, _ny(date(2027, 4, 8), 9))
    draft = session.get(GoodFaithEstimateRow, draft_id)
    assert draft is not None
    assert [(ln["service_code"], ln["unit_cents"]) for ln in draft.line_items] == [
        ("90847", 20000),
        ("90837", 15000),
    ]
    assert draft.period_end - draft.period_start == timedelta(days=365)
    _issue(session, draft, _ny(date(2027, 4, 8), 10))
    session.refresh(series)
    assert series.status == "superseded"
    assert _sweep(session, _ny(date(2027, 4, 12), 9)) == []
    [live] = [r for r in _estimates(session, patient) if r.status == "issued"]
    assert {ln["service_code"] for ln in live.line_items} == {"90837", "90847"}


def test_issue_refuses_an_unpriced_line(session: Session) -> None:
    patient = _patient(session)
    _book(session, patient, _type(session, fee=None), date(2027, 3, 8))
    _sweep(session, _ny(date(2027, 3, 1), 16))
    [row] = _estimates(session, patient)
    with pytest.raises(records.EstimateIncompleteError) as refused:
        _issue(session, row, _ny(date(2027, 3, 1), 17))
    assert refused.value.missing == ["line_items[0].unit_cents"]
    assert row.status == "draft"


# ---------------------------------------------------------------------------
# The routes
# ---------------------------------------------------------------------------

_USER = User(
    id=_USER_ID,
    email="owner@example.com",
    name="Sam Rivera",
    created_at=_BOOKED_ON,
    baa_accepted_at=_BOOKED_ON,
    baa_version="2024-01-01",
)
_OTHER = replace(_USER, id=_OTHER_ID, email="jo@example.com", name="Jo Okafor")
_PROFILE = {
    "legal_name": "Riverbend Counseling LLC",
    "tax_id_type": "ein",
    "billing_npi": "1999999984",
    "address_line1": "1 Test St",
    "city": "Atlanta",
    "state": "GA",
    "postal_code": "30301",
    "phone": "4045550100",
}


@pytest.fixture
def api(session: Session, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    app = FastAPI()
    register_exception_handlers(app)
    for router in (routes.router, routes.practice_router, routes.patient_router):
        app.include_router(router)
    storage = _FakeStorage()
    audit_repo = InMemoryAuditRepository()
    acting: dict[str, Any] = {"patient": None, "session": session}
    monkeypatch.setattr(routes, "get_db_session", lambda: acting["session"])
    monkeypatch.setattr(clinician_roles, "get_db_session", lambda: acting["session"])
    # A practice that has not offered the portal; the portal's own tests replace this.
    monkeypatch.setattr(routes, "portal_enabled_for_schema", lambda _schema: False)
    overrides: dict[Any, Any] = {
        require_baa_acceptance: lambda: _USER,
        get_patient_repository: lambda: PostgresPatientRepository(session),
        get_user_repository: lambda: SimpleNamespace(
            get_preferences=lambda _uid: SimpleNamespace(timezone="America/New_York"),
            get={_USER_ID: _USER, _OTHER_ID: _OTHER}.get,
        ),
        get_clinician_profile_repository: lambda: SimpleNamespace(get=lambda _uid: None),
        get_billing_tax_id_loader: lambda: "84-4459714",
        get_billing_profile_loader: lambda: _PROFILE,
        routes.get_estimate_storage: lambda: storage,
        routes.get_estimate_bucket: lambda: "bucket",
        get_tenant_context: lambda: TenantContext(
            user_id=_USER_ID, practice_id="p", practice_schema=_SCHEMA
        ),
        get_audit_service: lambda: AuditService(audit_repo),
        get_patient_context: lambda: PatientContext(
            patient_id=acting["patient"],
            practice_schema=_SCHEMA,
            credential_kind="bearer",
            auth_strength=AuthStrength.STEPPED_UP,
        ),
    }
    app.dependency_overrides.update(overrides)
    client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    return {"client": client, "storage": storage, "audit": audit_repo, "acting": acting}


def _actions(audit_repo: InMemoryAuditRepository) -> list[str]:
    return [str(entry.action) for entry in audit_repo.all()]


def test_clinician_drafts_on_request_edits_issues_and_voids(
    session: Session, api: dict[str, Any]
) -> None:
    client: TestClient = api["client"]
    patient = _patient(session)
    _book(session, patient, _type(session), date(2027, 3, 8), weeks=3)
    base = f"/api/patients/{patient}/good-faith-estimates"

    made = client.post(base, json={"requested": True})
    assert made.status_code == 201, made.text
    body = made.json()
    assert body["trigger"] == "requested"
    assert body["line_items"][0]["quantity"] == 53
    estimate = body["id"]

    edited = client.patch(f"{base}/{estimate}", json={"diagnosis_codes": ["f41.1"]})
    assert edited.json()["diagnosis_codes"] == ["F41.1"]
    assert client.patch(f"{base}/{estimate}", json={"diagnosis_codes": ["nope"]}).status_code == 422

    issued = client.post(f"{base}/{estimate}/issue")
    assert issued.status_code == 200, issued.text
    assert issued.headers["content-type"] == "application/pdf"
    printed = _printed(issued.content)
    for element in ("Avery Lane", "84-4459714", "1999999984", "F41.1", "not a contract"):
        assert element in printed, element
    [key] = api["storage"].objects
    assert api["storage"].objects[key][0] == issued.content
    assert client.post(f"{base}/{estimate}/issue").status_code == 409
    assert client.patch(f"{base}/{estimate}", json={"diagnosis_codes": []}).status_code == 409
    assert client.get(f"{base}/{estimate}/pdf").content == issued.content

    row = session.get(GoodFaithEstimateRow, estimate)
    assert row is not None
    assert row.tax_id_encrypted
    assert "84-4459714" not in row.tax_id_encrypted
    assert (row.issued_by, row.delivered_via) == (_USER_ID, "clinician")  # no portal offered

    assert client.post(f"{base}/{estimate}/void").json()["status"] == "void"
    actions = _actions(api["audit"])
    for action in (
        AuditAction.GOOD_FAITH_ESTIMATE_DRAFTED,
        AuditAction.GOOD_FAITH_ESTIMATE_ISSUED,
        AuditAction.GOOD_FAITH_ESTIMATE_VOIDED,
    ):
        assert str(action) in actions
    for entry in api["audit"].all():
        assert "Avery" not in str(entry.changes)


def _printed(pdf: bytes) -> str:
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        return " ".join(" ".join(p.get_text().split()) for p in doc)


def test_the_estimate_names_the_bookings_clinician_and_the_local_issue_date(
    session: Session, api: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    patient = _patient(session, rate=15000)
    _book(session, patient, None, date(2027, 3, 8), clinician=_OTHER_ID)  # priced by the rate
    [draft_id] = _sweep(session, _ny(date(2027, 3, 2)))
    monkeypatch.setattr(
        routes, "utc_now", lambda: _ny(date(2027, 3, 2), 20)
    )  # 01:00 UTC on the 3rd
    issued = api["client"].post(f"/api/patients/{patient}/good-faith-estimates/{draft_id}/issue")
    assert issued.status_code == 200, issued.text
    printed = _printed(issued.content)
    assert "Jo Okafor" in printed
    assert "Sam Rivera" not in printed
    assert "Issued 03/02/2027" in printed


def test_without_a_booking_the_estimate_names_the_primary_clinician_or_refuses(
    session: Session, api: dict[str, Any]
) -> None:
    patient = _patient(session)
    draft = {"requested": True, "line_items": [{"description": "Therapy", "unit_cents": 15000}]}
    base = f"/api/patients/{patient}/good-faith-estimates"
    draft["period_start"] = draft["period_end"] = "2027-03-08"
    first = api["client"].post(base, json=draft).json()["id"]
    refused = api["client"].post(f"{base}/{first}/issue")
    assert refused.status_code == 422
    assert "provider.clinician" in refused.text

    # The caller co-treats; the client's primary clinician is a colleague.
    session.execute(
        update(PatientClinicianRow)
        .where(PatientClinicianRow.patient_id == patient)
        .values(role="co_treating")
    )
    session.add(
        PlatformUserRow(id=_OTHER_ID, email=_OTHER.email, name=_OTHER.name, created_at=_BOOKED_ON)
    )
    session.flush()
    session.add(
        PracticeRow(
            id=str(uuid.uuid4()),
            name="Riverbend",
            schema_name=_SCHEMA,
            owner_email=_OTHER.email,
            owner_user_id=_OTHER_ID,
            created_at=_BOOKED_ON,
        )
    )
    arm_current_user_id(session, _OTHER_ID)  # a clinician's own grant row is theirs to write
    session.add(PatientClinicianRow(patient_id=patient, user_id=_OTHER_ID, granted_by=_OTHER_ID))
    session.flush()
    arm_current_user_id(session, _USER_ID)
    issued = api["client"].post(f"{base}/{first}/issue")
    assert issued.status_code == 200, issued.text
    assert "Jo Okafor" in _printed(issued.content)


def test_practice_drafts_list_names_the_client_and_flags_overdue(
    session: Session, api: dict[str, Any]
) -> None:
    avery, jo = _patient(session), _patient(session)
    session.get_one(PatientRow, jo).first_name = "Jo"
    session.flush()
    for patient, due in ((avery, date(2026, 1, 5)), (jo, date(2099, 1, 5))):
        records.create_draft(
            session,
            records.DraftFields(
                patient_id=patient,
                trigger="requested",
                period_start=due,
                period_end=due,
                lines=[],
                due_by=due,
            ),
            _BOOKED_ON,
        )
    listed = api["client"].get("/api/good-faith-estimates/drafts").json()["data"]
    assert [(d["due_by"], d["overdue"], d["patient_name"]) for d in listed] == [
        ("2026-01-05", True, "Avery Lane"),
        ("2099-01-05", False, "Jo Lane"),
    ]


def test_practice_drafts_list_leaves_out_a_deleted_client(
    session: Session, api: dict[str, Any]
) -> None:
    kept, deleted = _patient(session), _patient(session)
    for patient in (kept, deleted):
        records.create_draft(
            session,
            records.DraftFields(
                patient_id=patient,
                trigger="requested",
                period_start=date(2026, 1, 1),
                period_end=date(2026, 12, 31),
                lines=[],
                due_by=date(2026, 1, 5),
            ),
            _BOOKED_ON,
        )
    session.get_one(PatientRow, deleted).deleted_at = _BOOKED_ON
    session.flush()
    listed = api["client"].get("/api/good-faith-estimates/drafts").json()["data"]
    assert [d["patient_id"] for d in listed] == [kept]


def test_portal_lists_issued_only_and_isolates_clients_and_practices(
    session: Session,
    api: dict[str, Any],
    engine: Engine,  # noqa: F811
) -> None:
    client: TestClient = api["client"]
    pat, quinn = _patient(session), _patient(session)
    type_id = _type(session)
    for who in (pat, quinn):
        _book(session, who, type_id, date(2027, 3, 8))
        client.post(f"/api/patients/{who}/good-faith-estimates", json={"requested": True})
    issued_id = records.list_for_patient(session, pat)[0].id
    pdf = client.post(f"/api/patients/{pat}/good-faith-estimates/{issued_id}/issue").content
    client.post(f"/api/patients/{pat}/good-faith-estimates", json={"requested": True})  # a draft
    draft_id = next(r.id for r in records.list_for_patient(session, pat) if r.status == "draft")
    quinn_id = records.list_for_patient(session, quinn)[0].id
    client.post(f"/api/patients/{quinn}/good-faith-estimates/{quinn_id}/issue")

    api["acting"]["patient"] = pat
    listed = client.get("/api/patient/good-faith-estimates").json()["data"]
    assert [e["id"] for e in listed] == [issued_id]
    assert client.get(f"/api/patient/good-faith-estimates/{issued_id}/pdf").content == pdf
    assert client.get(f"/api/patient/good-faith-estimates/{draft_id}/pdf").status_code == 404
    assert client.get(f"/api/patient/good-faith-estimates/{quinn_id}/pdf").status_code == 404

    create_practice_schema(engine, _OTHER_SCHEMA)
    try:
        with Session(engine) as other:
            set_tenant_schema(other, _OTHER_SCHEMA)
            api["acting"]["session"] = other
            assert (
                client.get(f"/api/patient/good-faith-estimates/{issued_id}/pdf").status_code == 404
            )
            assert client.get("/api/patient/good-faith-estimates").json()["data"] == []
    finally:
        api["acting"]["session"] = session
        with engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{_OTHER_SCHEMA}" CASCADE'))
            conn.commit()


def test_a_draft_is_an_inbox_item_due_on_its_due_by_day(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.inbox.registry import InboxContext
    from app.inbox.sources import good_faith_estimates as source_module

    monkeypatch.setattr(source_module, "get_db_session", lambda: session)
    patient = _patient(session)
    _book(session, patient, _type(session, fee=None), date(2027, 3, 8))
    [draft_id] = _sweep(session, _ny(date(2027, 3, 1), 16))
    source = source_module.GoodFaithEstimateSource()
    ctx = InboxContext(user_id=_USER_ID, now=_BOOKED_ON)
    [item] = source.list_open(ctx)
    assert (item.source_id, item.patient_id, item.patient_name) == (draft_id, patient, "Avery Lane")
    assert item.due_at is not None
    assert item.due_at.astimezone(_TZ).date() == date(2027, 3, 2)
    assert [i.source_id for i in source.get_items(ctx, [draft_id, "not-a-uuid"])] == [draft_id]

    [row] = _estimates(session, patient)
    records.void(row, _BOOKED_ON)
    session.flush()
    assert source.list_open(ctx) == []
