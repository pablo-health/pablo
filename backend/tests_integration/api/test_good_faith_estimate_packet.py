# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The Good Faith Estimate in the intake packet, on a real practice schema, as the patient.

The session is armed as the patient, as the portal arms it, so the steps that need the
clinician's rows prove they run as the clinician. Storage and the clinician's preferences
are stood in for.
"""

from __future__ import annotations

import uuid
from datetime import date
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from app import db as app_db
from app.api_errors import register_exception_handlers
from app.auth.patient_context import AuthStrength, PatientContext, get_patient_context
from app.claims import good_faith_estimate_records as records
from app.db import arm_current_patient_id, arm_current_user_id, set_tenant_schema
from app.db.good_faith_estimate_models import GoodFaithEstimateRow
from app.db.models import (
    AppointmentTypeRow,
    IntakeItemDefinitionRow,
    IntakePacketTemplateRow,
    IntakePacketVersionRow,
    PatientIntakeAssignmentRow,
    PatientIntakeSignatureRow,
    PatientRow,
)
from app.db.provisioning import create_practice_schema
from app.intake.consent_statement import CURRENT_CONSENT_STATEMENT_VERSION
from app.models.audit import AuditAction
from app.repositories import get_user_repository
from app.repositories.audit import InMemoryAuditRepository
from app.routes import good_faith_estimates, patient_intake_assignments, patient_intake_estimates
from app.services import AuditService, get_audit_service
from app.services.practice_billing_profile import update_billing_profile
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from tests.test_intake_blank_forms_api import _FakeStorage

from tests_integration.api.test_enrollment_task_routes import (  # noqa: F401 — fixtures, used by name
    _PROFILE,
    _SCHEMA,
    _encryption_key,
    engine,
)
from tests_integration.api.test_good_faith_estimates import (
    _BOOKED_ON,
    _USER,
    _USER_ID,
    _book,
    _issue,
    _ny,
    _patient,
    _printed,
    _sweep,
    _type,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

_TABLES = (
    "good_faith_estimates",
    "patient_intake_signatures",
    "patient_intake_responses",
    "patient_intake_assignments",
    "intake_packet_templates",
    "appointments",
    "appointment_types",
    "patient_clinicians",
    "patients",
    "practice_billing_profile",
)
_OTHER_SCHEMA = f"{_SCHEMA}_gfep_b"


@pytest.fixture
def db(engine: Engine) -> Iterator[Session]:  # noqa: F811 — the imported fixture
    with Session(engine) as session:
        set_tenant_schema(session, _SCHEMA)
        arm_current_user_id(session, _USER_ID)
        update_billing_profile(session, dict(_PROFILE))
        try:
            yield session
        finally:
            session.rollback()
    with engine.connect() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(f'{_SCHEMA}.{t}' for t in _TABLES)} CASCADE"))
        conn.commit()


@pytest.fixture
def api(db: Session, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(patient_intake_assignments.router)
    app.include_router(patient_intake_estimates.router)
    acting: dict[str, Any] = {"patient": None, "session": db}
    for module in (app_db, patient_intake_assignments, patient_intake_estimates):
        monkeypatch.setattr(module, "get_db_session", lambda: acting["session"])
    storage, audit_repo = _FakeStorage(), InMemoryAuditRepository()
    app.dependency_overrides.update(
        {
            get_user_repository: lambda: SimpleNamespace(
                get_preferences=lambda _uid: SimpleNamespace(timezone="America/New_York"),
                get={_USER_ID: _USER}.get,
            ),
            good_faith_estimates.get_estimate_storage: lambda: storage,
            good_faith_estimates.get_estimate_bucket: lambda: "bucket",
            get_audit_service: lambda: AuditService(audit_repo),
            get_patient_context: lambda: PatientContext(
                patient_id=acting["patient"],
                practice_schema=_SCHEMA,
                credential_kind="bearer",
                auth_strength=AuthStrength.STEPPED_UP,
            ),
        }
    )
    client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    return {"client": client, "storage": storage, "audit": audit_repo, "acting": acting}


def _packet(db: Session, patient_id: str) -> tuple[str, str, str]:
    """A published form asking insurance or self-pay, then the estimate page; assigned."""
    template, version = str(uuid.uuid4()), str(uuid.uuid4())
    db.add(IntakePacketTemplateRow(id=template, name="Self-pay", created_at=_BOOKED_ON))
    db.flush()
    db.add(
        IntakePacketVersionRow(
            id=version,
            template_id=template,
            version=1,
            published_at=_BOOKED_ON,
            created_at=_BOOKED_ON,
        )
    )
    db.flush()
    pay, page = str(uuid.uuid4()), str(uuid.uuid4())
    for position, (item_id, key, kind) in enumerate(
        ((pay, "pay", "payment_method"), (page, "estimate", "good_faith_estimate")), start=1
    ):
        db.add(
            IntakeItemDefinitionRow(
                id=item_id,
                version_id=version,
                key=key,
                position=position,
                item_type=kind,
                required=kind == "payment_method",
                config={},
            )
        )
    db.flush()
    assignment = str(uuid.uuid4())
    db.add(
        PatientIntakeAssignmentRow(
            id=assignment,
            patient_id=patient_id,
            version_id=version,
            status="assigned",
            assigned_by=_USER_ID,
            assigned_at=_BOOKED_ON,
            updated_at=_BOOKED_ON,
        )
    )
    db.flush()
    return assignment, pay, page


def _as_patient(db: Session, api: dict[str, Any], patient_id: str) -> None:
    arm_current_patient_id(db, patient_id)
    api["acting"]["patient"] = patient_id


def _sign(api: dict[str, Any], base: str, digest: str) -> Any:
    body = {"typed_name": "Avery Lane", "affirm": True, "content_digest": digest}
    return api["client"].post(f"{base}/estimate/signature", json=body)


def test_a_self_pay_answer_offers_the_estimate_and_signing_issues_it_once(
    db: Session, api: dict[str, Any]
) -> None:
    client: TestClient = api["client"]
    patient = _patient(db, pays=None)
    _book(db, patient, _type(db), date(2027, 3, 8), weeks=3)
    assignment, pay, page = _packet(db, patient)
    _as_patient(db, api, patient)
    form = f"/api/patient/intake/assignments/{assignment}"
    item = f"{form}/items/{page}"

    assert client.get(f"{item}/estimate").status_code == 404  # not answered: not self-pay
    assert (
        client.put(f"{form}/items/{pay}", json={"value": {"key": "insurance"}}).status_code == 200
    )
    assert db.get(PatientRow, patient).pays_without_insurance is False
    assert client.get(f"{item}/estimate").status_code == 404
    assert client.put(f"{form}/items/{pay}", json={"value": {"key": "self_pay"}}).status_code == 200
    assert db.get(PatientRow, patient).pays_without_insurance is True

    shown = client.get(f"{item}/estimate").json()
    assert (shown["period_start"], shown["period_end"]) == ("2027-03-08", "2028-03-07")
    [line] = shown["line_items"]
    assert (line["service_code"], line["unit_cents"], line["quantity"]) == ("90837", 15000, 53)
    assert shown["total_cents"] == 15000 * 53

    signed = _sign(api, item, shown["content_digest"])
    assert signed.status_code == 201, signed.text
    retried = _sign(api, item, shown["content_digest"])
    assert retried.status_code == 200
    assert retried.json()["estimate"]["id"] == signed.json()["estimate"]["id"]

    [row] = records.list_for_patient(db, patient)
    assert (row.status, row.trigger, row.delivered_via, row.issued_by) == (
        "issued",
        "packet",
        "packet_signature",
        None,
    )
    assert row.signature_id == signed.json()["signature_id"]
    [signature] = db.execute(select(PatientIntakeSignatureRow)).scalars()
    assert (signature.id, signature.subject_kind, signature.document_version_id) == (
        row.signature_id,
        "estimate",
        None,
    )
    assert signature.document_digest == row.content_digest == shown["content_digest"]
    printed = _printed(api["storage"].objects[row.pdf_key][0])
    for element in ("Avery Lane", "84-4459714", "1999999984", "90837", "not a contract"):
        assert element in printed, element

    entries = api["audit"].all()
    assert str(AuditAction.GOOD_FAITH_ESTIMATE_ISSUED) in [str(e.action) for e in entries]
    assert all("Avery" not in str(e.changes) for e in entries)

    arm_current_user_id(db, _USER_ID)
    assert _sweep(db, _ny(date(2027, 3, 2))) == []  # the deadline job leaves a signed client be


def _sign_shown(db: Session, api: dict[str, Any], patient: str) -> dict[str, Any]:
    assignment, _pay, page = _packet(db, patient)
    _as_patient(db, api, patient)
    item = f"/api/patient/intake/assignments/{assignment}/items/{page}"
    shown = api["client"].get(f"{item}/estimate").json()
    assert _sign(api, item, shown["content_digest"]).status_code == 201
    arm_current_user_id(db, _USER_ID)
    return shown


def _held(db: Session, patient: str) -> list[tuple[str, str, list[str]]]:
    return sorted(
        (r.status, r.delivered_via, [line["service_code"] for line in r.line_items])
        for r in records.list_for_patient(db, patient)
    )


def test_signing_quotes_again_what_an_issued_estimate_it_supersedes_held(
    db: Session, api: dict[str, Any]
) -> None:
    patient = _patient(db)
    _book(db, patient, _type(db, fee=20000, cpt="90847", name="Family"), date(2027, 3, 24), weeks=2)
    [draft_id] = _sweep(db, _ny(date(2027, 3, 4)))
    _issue(db, db.get(GoodFaithEstimateRow, draft_id), _ny(date(2027, 3, 4), 12))
    _book(db, patient, _type(db), date(2027, 3, 8), weeks=3)

    shown = _sign_shown(db, api, patient)
    assert [(ln["service_code"], ln["quantity"]) for ln in shown["line_items"]] == [
        ("90837", 53),
        ("90847", 53),  # a weekly rule is projected over the 12 months, as the job does
    ]
    assert _held(db, patient) == [
        ("issued", "packet_signature", ["90837", "90847"]),
        ("superseded", "clinician", ["90847"]),
    ]
    assert _sweep(db, _ny(date(2027, 3, 12))) == []
    assert _sweep(db, _ny(date(2027, 3, 20))) == []


def test_an_intake_visit_then_weekly_sessions_are_both_on_the_signed_estimate(
    db: Session, api: dict[str, Any]
) -> None:
    patient = _patient(db)
    _book(db, patient, _type(db, fee=20000, cpt="90791", name="Intake"), date(2027, 3, 8))
    _book(db, patient, _type(db), date(2027, 3, 15), weeks=3)

    shown = _sign_shown(db, api, patient)
    assert (shown["period_start"], shown["period_end"]) == ("2027-03-08", "2028-03-07")
    assert [(ln["service_code"], ln["quantity"]) for ln in shown["line_items"]] == [
        ("90791", 1),
        ("90837", 53),
    ]
    assert shown["total_cents"] == 20000 + 15000 * 53
    assert _sweep(db, _ny(date(2027, 3, 12))) == []


def test_a_booking_with_no_fee_takes_the_page_away_from_the_whole_estimate(
    db: Session, api: dict[str, Any]
) -> None:
    patient = _patient(db)
    _book(db, patient, _type(db), date(2027, 3, 8), weeks=3)
    _book(db, patient, _type(db, fee=None, cpt="90847", name="Family"), date(2027, 3, 24))
    assignment, _pay, page = _packet(db, patient)
    _as_patient(db, api, patient)
    item = f"/api/patient/intake/assignments/{assignment}/items/{page}"
    assert api["client"].get(f"{item}/estimate").status_code == 404


def test_a_booking_past_the_12_months_is_left_for_a_later_estimate(
    db: Session, api: dict[str, Any]
) -> None:
    patient = _patient(db)
    _book(db, patient, _type(db), date(2027, 3, 8))
    _book(db, patient, _type(db, fee=None, cpt="90847", name="Family"), date(2028, 3, 9))
    shown = _sign_shown(db, api, patient)
    assert [ln["service_code"] for ln in shown["line_items"]] == ["90837"]


def test_the_patient_session_gets_its_own_identity_back_after_the_page(
    db: Session, api: dict[str, Any]
) -> None:
    patient = _patient(db)
    _book(db, patient, _type(db), date(2027, 3, 8), weeks=3)
    assignment, _pay, page = _packet(db, patient)
    _as_patient(db, api, patient)
    item = f"/api/patient/intake/assignments/{assignment}/items/{page}"

    def borrowed() -> object:
        return db.execute(text("SELECT current_setting('app.current_user_id', true)")).scalar()

    assert borrowed() in ("", None)
    shown = api["client"].get(f"{item}/estimate").json()
    assert borrowed() in ("", None)
    assert _sign(api, item, shown["content_digest"]).status_code == 201
    assert borrowed() in ("", None)


def test_a_choice_question_with_a_self_pay_option_leaves_the_flag_alone(
    db: Session, api: dict[str, Any]
) -> None:
    patient = _patient(db, pays=None)
    assignment, _pay, _page = _packet(db, patient)
    choice = str(uuid.uuid4())
    db.add(
        IntakeItemDefinitionRow(
            id=choice,
            version_id=db.get(PatientIntakeAssignmentRow, assignment).version_id,
            key="how",
            position=3,
            item_type="single_choice",
            required=False,
            config={
                "options": [
                    {"key": "self_pay", "label": "Out of pocket"},
                    {"key": "other", "label": "Other"},
                ]
            },
        )
    )
    db.flush()
    _as_patient(db, api, patient)
    saved = api["client"].put(
        f"/api/patient/intake/assignments/{assignment}/items/{choice}",
        json={"value": {"key": "self_pay"}},
    )
    assert saved.status_code == 200, saved.text
    assert db.get(PatientRow, patient).pays_without_insurance is None


def test_a_fee_changed_after_the_page_was_read_is_refused_and_stores_nothing(
    db: Session, api: dict[str, Any]
) -> None:
    patient = _patient(db)
    type_id = _type(db)
    _book(db, patient, type_id, date(2027, 3, 8))
    assignment, _pay, page = _packet(db, patient)
    _as_patient(db, api, patient)
    item = f"/api/patient/intake/assignments/{assignment}/items/{page}"
    shown = api["client"].get(f"{item}/estimate").json()

    arm_current_user_id(db, _USER_ID)
    db.execute(
        update(AppointmentTypeRow)
        .where(AppointmentTypeRow.id == type_id)
        .values(default_fee_cents=17500)
    )
    _as_patient(db, api, patient)
    refused = _sign(api, item, shown["content_digest"])
    assert refused.status_code == 409
    assert "changed" in refused.json()["error"]["message"]
    assert records.list_for_patient(db, patient) == []
    assert db.execute(select(PatientIntakeSignatureRow)).scalars().all() == []
    assert (
        _sign(api, item, api["client"].get(f"{item}/estimate").json()["content_digest"]).status_code
        == 201
    )


@pytest.mark.parametrize(("fee", "pays"), [(None, True), (15000, False), (15000, None)])
def test_no_page_without_a_fee_or_for_a_client_billing_insurance(
    db: Session, api: dict[str, Any], fee: int | None, pays: bool | None
) -> None:
    patient = _patient(db, pays=pays)
    _book(db, patient, _type(db, fee=fee), date(2027, 3, 8))
    assignment, _pay, page = _packet(db, patient)
    _as_patient(db, api, patient)
    item = f"/api/patient/intake/assignments/{assignment}/items/{page}"
    assert api["client"].get(f"{item}/estimate").status_code == 404
    assert _sign(api, item, "0" * 64).status_code == 404
    assert records.list_for_patient(db, patient) == []


def test_another_client_or_practice_cannot_read_or_sign_the_page(
    db: Session,
    api: dict[str, Any],
    engine: Engine,  # noqa: F811
) -> None:
    avery, quinn = _patient(db), _patient(db)
    type_id = _type(db)
    for who in (avery, quinn):
        _book(db, who, type_id, date(2027, 3, 8))
    assignment, _pay, page = _packet(db, avery)
    item = f"/api/patient/intake/assignments/{assignment}/items/{page}"
    _as_patient(db, api, avery)
    digest = api["client"].get(f"{item}/estimate").json()["content_digest"]

    _as_patient(db, api, quinn)
    assert api["client"].get(f"{item}/estimate").status_code == 404
    assert _sign(api, item, digest).status_code == 404

    create_practice_schema(engine, _OTHER_SCHEMA)
    try:
        with Session(engine) as other:
            set_tenant_schema(other, _OTHER_SCHEMA)
            arm_current_patient_id(other, avery)
            api["acting"].update(session=other, patient=avery)
            assert api["client"].get(f"{item}/estimate").status_code == 404
            assert _sign(api, item, digest).status_code == 404
    finally:
        api["acting"]["session"] = db
        with engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{_OTHER_SCHEMA}" CASCADE'))
            conn.commit()
    _as_patient(db, api, avery)
    assert records.list_for_patient(db, avery) == []


def test_a_handed_in_form_cannot_be_signed(db: Session, api: dict[str, Any]) -> None:
    patient = _patient(db)
    _book(db, patient, _type(db), date(2027, 3, 8))
    assignment, _pay, page = _packet(db, patient)
    item = f"/api/patient/intake/assignments/{assignment}/items/{page}"
    _as_patient(db, api, patient)
    digest = api["client"].get(f"{item}/estimate").json()["content_digest"]
    arm_current_user_id(db, _USER_ID)
    db.execute(
        update(PatientIntakeAssignmentRow)
        .where(PatientIntakeAssignmentRow.id == assignment)
        .values(status="submitted")
    )
    _as_patient(db, api, patient)
    assert _sign(api, item, digest).status_code == 409
    assert records.list_for_patient(db, patient) == []


def test_the_subject_check_ties_the_kind_to_the_document_version(db: Session) -> None:
    patient = _patient(db)
    assignment, _pay, page = _packet(db, patient)
    arm_current_patient_id(db, patient)

    def signature(**fields: object) -> PatientIntakeSignatureRow:
        return PatientIntakeSignatureRow(
            id=str(uuid.uuid4()), assignment_id=assignment, patient_id=patient, item_id=page,
            document_digest="d" * 64, signer_role="patient", signer_typed_name="Avery Lane",
            consent_statement_version=CURRENT_CONSENT_STATEMENT_VERSION, signed_at=_BOOKED_ON,
            auth_strength="stepped_up", evidence_digest="e" * 64, created_at=_BOOKED_ON,
            **fields,
        )  # fmt: skip

    for refused in (
        signature(subject_kind="document", document_version_id=None),
        signature(subject_kind="estimate", document_version_id=str(uuid.uuid4())),
    ):
        savepoint = db.begin_nested()
        db.add(refused)
        with pytest.raises(IntegrityError, match="ck_patient_intake_signatures_subject"):
            db.flush()
        savepoint.rollback()
    db.add(signature(subject_kind="estimate", document_version_id=None))
    db.flush()
