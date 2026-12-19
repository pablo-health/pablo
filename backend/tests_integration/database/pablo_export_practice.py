# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A small synthetic practice, and its practice export built the way the route builds it.

Two clinicians and three clients, every name and detail invented. The first
clinician is the administrator who exports; she holds a grant on all three
charts, and the second clinician holds one on the client he sees:

* ``ada``: a past visit with a signed SOAP note, an upcoming visit, a
  standalone narrative note, an uploaded PDF, a submitted intake form, a
  confirmed diagnosis and a charge.
* ``grace``: a past visit on the second clinician's calendar with his signed
  note, and a cancelled appointment.
* ``lin``: demographics only.

Shared by the round-trip test and by the capture that wrote
``tests/fixtures/pablo_export/practice.zip``.
"""

from __future__ import annotations

import io
import tempfile
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from tests_integration.database.export_wiring import export_service_for

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine
    from sqlalchemy.orm import Session

ADMIN = "5d0c7e21-3b4a-4f86-9e12-8a6b2c4d1e07"
COLLEAGUE = "8e1f2a93-6c5d-4b07-a1e8-3f9d7b2c6a14"
NAMES = {ADMIN: "Dana Reyes", COLLEAGUE: "Sam Ortiz"}
PRACTICE_NAME = "Harbor Light Counseling"
#: A fixed past so a captured archive and a fresh run describe the same visits.
PAST = datetime(2026, 3, 9, 15, 0, tzinfo=UTC)


@dataclass
class SeededPractice:
    schema: str
    ids: dict[str, str] = field(default_factory=dict)


def storage_root(schema: str) -> Path:
    return Path(tempfile.gettempdir()) / f"{schema}-documents"


def open_session(engine: Engine, schema: str, user_id: str) -> tuple[Session, tuple[Any, ...]]:
    from app.db import (
        _current_patient_id,
        _current_tenant_schema,
        _current_user_id,
        arm_current_user_id,
    )
    from sqlalchemy.orm import Session as OrmSession

    tokens = (
        _current_tenant_schema.set(schema),
        _current_user_id.set(user_id),
        _current_patient_id.set(None),
    )
    session = OrmSession(bind=engine)
    session.execute(text(f"SET search_path = {schema}, platform, public"))
    arm_current_user_id(session, user_id)
    return session, tokens


def close_session(session: Session, tokens: tuple[Any, ...]) -> None:
    from app.db import _current_patient_id, _current_tenant_schema, _current_user_id

    session.close()
    _current_tenant_schema.reset(tokens[0])
    _current_user_id.reset(tokens[1])
    _current_patient_id.reset(tokens[2])


_CLIENTS = {
    "ada": ("Ada", "Brightwater", "1988-04-12", "ada@example.test", "555-0101"),
    "grace": ("Grace", "Calloway", "1975-11-30", "grace@example.test", "555-0102"),
    "lin": ("Lin", "Okafor", None, None, None),
}


def _seed_clients(engine: Engine, schema: str) -> dict[str, str]:
    ids = {key: str(uuid.uuid4()) for key in _CLIENTS}
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {schema}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, false)"), {"u": ADMIN})
        for key, (first, last, dob, email, phone) in _CLIENTS.items():
            conn.execute(
                text(
                    "INSERT INTO patients (id, first_name, last_name, first_name_lower,"
                    " last_name_lower, status, session_count, created_at, updated_at,"
                    " email, phone, date_of_birth, city, state, postal_code)"
                    " VALUES (CAST(:pid AS uuid), :first, :last, lower(:first), lower(:last),"
                    " 'active', 0, :at, :at, :email, :phone, :dob, 'Portland', 'OR', '97201')"
                ),
                {
                    "pid": ids[key],
                    "first": first,
                    "last": last,
                    "at": PAST - timedelta(days=60),
                    "email": email,
                    "phone": phone,
                    "dob": dob,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO patient_clinicians (patient_id, user_id, granted_by)"
                    " VALUES (CAST(:pid AS uuid), :u, :u)"
                ),
                {"pid": ids[key], "u": ADMIN},
            )
        conn.execute(text("SELECT set_config('app.current_user_id', :u, false)"), {"u": COLLEAGUE})
        conn.execute(
            text(
                "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role)"
                " VALUES (CAST(:pid AS uuid), :u, :g, 'co_treating')"
            ),
            {"pid": ids["grace"], "u": COLLEAGUE, "g": ADMIN},
        )
    return ids


def _visit(
    session: Session, user_id: str, patient_id: str, starts: datetime, status: str, **extra: Any
) -> str:
    from app.repositories.postgres.appointment import PostgresAppointmentRepository
    from app.scheduling_engine.models.appointment import Appointment

    appointment_id = str(uuid.uuid4())
    PostgresAppointmentRepository(session).create(
        Appointment(
            id=appointment_id,
            user_id=user_id,
            patient_id=patient_id,
            title="Session",
            start_at=starts,
            end_at=starts + timedelta(minutes=50),
            duration_minutes=50,
            status=status,
            session_type="Individual therapy",
            place_of_service="11",
            service_code="90837",
            created_at=starts - timedelta(days=7),
            updated_at=starts - timedelta(days=7),
            **extra,
        )
    )
    return appointment_id


def _signed_session(
    session: Session, user_id: str, patient_id: str, starts: datetime, content: dict[str, Any]
) -> tuple[str, str]:
    from app.models import Note, TherapySession, Transcript
    from app.repositories.postgres.note import PostgresNotesRepository
    from app.repositories.postgres.session import PostgresTherapySessionRepository

    session_id, note_id = str(uuid.uuid4()), str(uuid.uuid4())
    PostgresTherapySessionRepository(session).create(
        TherapySession(
            id=session_id,
            user_id=user_id,
            patient_id=patient_id,
            session_date=starts,
            session_number=1,
            status="finalized",
            transcript=Transcript(format="txt", content="(not exported)"),
            created_at=starts,
        )
    )
    PostgresNotesRepository(session).add(
        Note(
            id=note_id,
            patient_id=patient_id,
            session_id=session_id,
            note_type="soap",
            content=content,
            created_at=starts + timedelta(hours=1),
            updated_at=starts + timedelta(hours=2),
            finalized_at=starts + timedelta(hours=2),
            author_user_id=user_id,
        ),
        user_id,
    )
    return session_id, note_id


def _soap(narrative: str, plan: str) -> dict[str, Any]:
    return {
        "subjective": {"chief_complaint": "Sleep", "client_narrative": narrative},
        "objective": {"mood_affect": "Euthymic, full range"},
        "assessment": {"clinical_impression": "Improving with routine changes."},
        "plan": {"next_steps": plan},
    }


def _seed_ada(session: Session, schema: str, patient_id: str) -> dict[str, str]:
    from app.models import DocumentCategory, Note, PatientDocument
    from app.repositories.postgres.diagnostic_assessment import (
        PostgresDiagnosticAssessmentRepository,
    )
    from app.repositories.postgres.note import PostgresNotesRepository
    from app.repositories.postgres.patient_document import PostgresPatientDocumentRepository
    from app.repositories.postgres.patient_payment import PostgresPatientPaymentRepository
    from app.services.file_storage import LocalFileStorage

    ids: dict[str, str] = {}
    session_id, ids["ada:soap"] = _signed_session(
        session,
        ADMIN,
        patient_id,
        PAST,
        _soap(
            "Sleeping six hours, up from four.\nWorries ease after the evening walk.",
            "Keep the walk; review the sleep log in two weeks.",
        ),
    )
    ids["ada:visit"] = _visit(session, ADMIN, patient_id, PAST, "completed", session_id=session_id)
    ids["ada:upcoming"] = _visit(
        session, ADMIN, patient_id, datetime(2027, 6, 7, 16, 0, tzinfo=UTC), "confirmed"
    )
    ids["ada:narrative"] = str(uuid.uuid4())
    PostgresNotesRepository(session).add(
        Note(
            id=ids["ada:narrative"],
            patient_id=patient_id,
            note_type="narrative",
            content={"note": {"body": "Phone call: asked to move to Mondays. Agreed."}},
            created_at=PAST + timedelta(days=3),
            updated_at=PAST + timedelta(days=3),
            finalized_at=PAST + timedelta(days=3),
            author_user_id=ADMIN,
        ),
        ADMIN,
    )
    data = b"%PDF-1.4\n% Release of information, signed.\n%%EOF\n"
    ids["ada:document"] = str(uuid.uuid4())
    object_name = f"{schema}/chart/{ids['ada:document']}"
    LocalFileStorage().upload_bytes(
        bucket=str(storage_root(schema)),
        object_name=object_name,
        data=data,
        content_type="application/pdf",
    )
    PostgresPatientDocumentRepository(session).add(
        PatientDocument(
            id=ids["ada:document"],
            patient_id=patient_id,
            user_id=ADMIN,
            filename="release-of-information.pdf",
            mime_type="application/pdf",
            gcs_path=object_name,
            size_bytes=len(data),
            created_at=PAST,
            finalized_at=PAST,
            category=DocumentCategory.CHART,
        )
    )
    ids["ada:diagnosis"] = str(uuid.uuid4())
    PostgresDiagnosticAssessmentRepository(session).add(
        {
            "id": ids["ada:diagnosis"],
            "patient_id": patient_id,
            "session_id": session_id,
            "instrument": "gad",
            "definition_version": 1,
            "criterion_responses": {},
            "gate_responses": {},
            "meets_criteria": True,
            "determined_icd10": "F41.1",
            "diagnosis_label": "Generalized anxiety disorder",
            "source": "manual",
            "confirmed_at": PAST,
            "assessed_at": PAST,
            "created_by": ADMIN,
            "created_at": PAST,
            "updated_at": PAST,
        },
        ADMIN,
    )
    PostgresPatientPaymentRepository(session).add_ledger_row(
        patient_id=patient_id,
        kind="patient_resp",
        amount_cents=15000,
        currency="usd",
        user_id=ADMIN,
        appointment_id=ids["ada:visit"],
    )
    return ids


def _seed_intake(engine: Engine, schema: str, patient_id: str) -> str:
    """One published one-question form, handed in."""
    assignment, template, version = (str(uuid.uuid4()) for _ in range(3))
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {schema}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, false)"), {"u": ADMIN})
        params = {
            "a": assignment,
            "t": template,
            "v": version,
            "p": patient_id,
            "u": ADMIN,
            "at": PAST - timedelta(days=10),
        }
        conn.execute(
            text(
                "INSERT INTO intake_packet_templates (id, name, created_by, created_at)"
                " VALUES (CAST(:t AS uuid), 'New client intake', CAST(:u AS uuid), :at)"
            ),
            params,
        )
        conn.execute(
            text(
                "INSERT INTO intake_packet_versions"
                " (id, template_id, version, published_at, published_by, created_at)"
                " VALUES (CAST(:v AS uuid), CAST(:t AS uuid), 1, :at, CAST(:u AS uuid), :at)"
            ),
            params,
        )
        conn.execute(
            text(
                "INSERT INTO intake_item_definitions"
                " (id, version_id, key, position, item_type, required, label, config)"
                " VALUES (gen_random_uuid(), CAST(:v AS uuid), 'reason', 1, 'reason', true,"
                " NULL, '{}'::jsonb)"
            ),
            params,
        )
        conn.execute(
            text(
                "INSERT INTO patient_intake_assignments (id, patient_id, version_id, status,"
                " assigned_by, assigned_at, submitted_at, updated_at)"
                " VALUES (CAST(:a AS uuid), CAST(:p AS uuid), CAST(:v AS uuid), 'submitted',"
                " CAST(:u AS uuid), :at, :at, :at)"
            ),
            params,
        )
    return assignment


def _seed_grace(admin: Session, colleague: Session, patient_id: str) -> dict[str, str]:
    ids: dict[str, str] = {}
    starts = PAST + timedelta(days=1)
    session_id, ids["grace:soap"] = _signed_session(
        colleague,
        COLLEAGUE,
        patient_id,
        starts,
        _soap("First visit. Grief after a move; café closings — the routine is gone.", "Weekly."),
    )
    ids["grace:visit"] = _visit(
        colleague, COLLEAGUE, patient_id, starts, "completed", session_id=session_id
    )
    ids["grace:cancelled"] = _visit(admin, ADMIN, patient_id, PAST + timedelta(days=8), "cancelled")
    return ids


def _seed_users(session: Session, schema: str) -> None:
    from app.models import User, UserPreferences
    from app.repositories.postgres.user import PostgresUserRepository
    from app.services.practice_billing_profile import update_billing_profile

    users = PostgresUserRepository(session)
    for user_id, name in NAMES.items():
        users.update(
            User(
                id=user_id,
                email=f"{user_id[:8]}.{schema}@example.test",
                name=name,
                created_at=PAST - timedelta(days=90),
            )
        )
        users.save_preferences(user_id, UserPreferences(timezone="America/Los_Angeles"))
    update_billing_profile(session, {"legal_name": PRACTICE_NAME})


def seed_practice(engine: Engine, schema: str) -> SeededPractice:
    """Seed the practice through the repositories its screens write with."""
    practice = SeededPractice(schema=schema, ids=_seed_clients(engine, schema))
    clients = dict(practice.ids)
    admin, admin_tokens = open_session(engine, schema, ADMIN)
    try:
        _seed_users(admin, schema)
        practice.ids.update(_seed_ada(admin, schema, clients["ada"]))
        admin.commit()
    finally:
        close_session(admin, admin_tokens)
    colleague, colleague_tokens = open_session(engine, schema, COLLEAGUE)
    admin, admin_tokens = open_session(engine, schema, ADMIN)
    try:
        practice.ids.update(_seed_grace(admin, colleague, clients["grace"]))
        colleague.commit()
        admin.commit()
    finally:
        close_session(admin, admin_tokens)
        close_session(colleague, colleague_tokens)
    practice.ids["ada:intake"] = _seed_intake(engine, schema, clients["ada"])
    return practice


def practice_archive(engine: Engine, schema: str, exported_at: datetime) -> bytes:
    """The practice ZIP, built as the administrator the way the route builds it."""
    from app.models.export import ExportOptions
    from app.repositories.postgres.patient import PostgresPatientRepository
    from app.routes.admin import _every_patient
    from app.services.practice_export_service import PracticeExportState, stream_practice_archive
    from app.services.tenant_export_service import audit_log_csv

    session, tokens = open_session(engine, schema, ADMIN)
    try:
        service = export_service_for(
            session, practice_name=PRACTICE_NAME, storage_root=storage_root(schema)
        )
        return b"".join(
            stream_practice_archive(
                patients=_every_patient(PostgresPatientRepository(session), ADMIN),
                build=lambda patient_id: service.get_patient_export_data(patient_id, ADMIN, "zip"),
                audit_log=lambda: audit_log_csv(session),
                options=ExportOptions(),
                exported_at=exported_at,
                state=PracticeExportState(),
            )
        )
    finally:
        close_session(session, tokens)


def archive_members(content: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


__all__ = [
    "ADMIN",
    "COLLEAGUE",
    "NAMES",
    "PAST",
    "SeededPractice",
    "archive_members",
    "close_session",
    "open_session",
    "practice_archive",
    "seed_practice",
    "storage_root",
]
