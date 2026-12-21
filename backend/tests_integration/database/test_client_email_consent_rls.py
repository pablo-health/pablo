# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Real-Postgres proof for client_email_consent_events.

On a freshly provisioned practice schema, under a NOSUPERUSER NOBYPASSRLS role:

1. A client answering in the portal, through the service on a patient-armed
   session, locks their chart row and writes their event and its columns.
2. A client may insert only for themselves, and only ``source = 'portal'``.
3. A client reads their own events and nobody else's; a clinician without a
   grant reads none. Each empty read has a control that the rows are there.

Run: ``make test-integration``.
"""

from __future__ import annotations

import os
import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Connection, Engine


_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason=(
        "PostgreSQL not configured. Set DATABASE_URL and "
        "DATABASE_BACKEND=postgres; testcontainers should set both."
    ),
)

_CLINICIAN_A = str(uuid.uuid4())
_CLINICIAN_B = str(uuid.uuid4())
_DIGEST = "0" * 64


@pytest.fixture(scope="module")
def tenant_schema(engine: Engine) -> Iterator[str]:
    from app.db.provisioning import create_practice_schema

    schema = f"practice_test_email_consent_{uuid.uuid4().hex[:8]}"
    create_practice_schema(engine, schema)
    yield schema
    with engine.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        conn.commit()


@pytest.fixture(scope="module")
def clients(engine: Engine, tenant_schema: str) -> tuple[str, str]:
    """Two clients with an email each, both granted to clinician A only."""
    ids = (str(uuid.uuid4()), str(uuid.uuid4()))
    with engine.begin() as conn:
        _arm_user(conn, tenant_schema, _CLINICIAN_A)
        for pid in ids:
            conn.execute(
                text(
                    "INSERT INTO patients (id, first_name, last_name, first_name_lower,"
                    " last_name_lower, status, session_count, email, created_at, updated_at)"
                    " VALUES (CAST(:pid AS uuid), 'Test', 'Client', 'test', 'client',"
                    " 'active', 0, 'client@example.com', now(), now())"
                ),
                {"pid": pid},
            )
            conn.execute(
                text(
                    "INSERT INTO patient_clinicians (patient_id, user_id, granted_by)"
                    " VALUES (CAST(:pid AS uuid), :u, :u)"
                ),
                {"pid": pid, "u": _CLINICIAN_A},
            )
    return ids


def _arm_user(conn: Connection, schema: str, user_id: str) -> None:
    conn.execute(text(f"SET search_path = {schema}, platform, public"))
    conn.execute(text("SELECT set_config('app.current_patient_id', '', false)"))
    conn.execute(text("SELECT set_config('app.current_user_id', :u, false)"), {"u": user_id})


def _arm_patient(conn: Connection, schema: str, patient_id: str) -> None:
    conn.execute(text(f"SET search_path = {schema}, platform, public"))
    conn.execute(text("SELECT set_config('app.current_user_id', '', false)"))
    conn.execute(text("SELECT set_config('app.current_patient_id', :p, false)"), {"p": patient_id})


_INSERT = text(
    "INSERT INTO client_email_consent_events"
    " (id, patient_id, decision, source, wording_digest, recorded_at, recorded_by_user_id)"
    " VALUES (gen_random_uuid(), CAST(:pid AS uuid), 'declined', :source, :digest, now(),"
    "         CAST(:by AS uuid))"
)


def _insert(conn: Connection, patient_id: str, source: str, by: str | None = None) -> None:
    conn.execute(_INSERT, {"pid": patient_id, "source": source, "digest": _DIGEST, "by": by})


def _visible(conn: Connection, patient_id: str) -> int:
    return int(
        conn.execute(
            text(
                "SELECT count(*) FROM client_email_consent_events"
                " WHERE patient_id = CAST(:pid AS uuid)"
            ),
            {"pid": patient_id},
        ).scalar_one()
    )


def test_a_portal_answer_writes_the_event_and_the_chart(
    engine: Engine, tenant_schema: str, clients: tuple[str, str]
) -> None:
    from app.db import _current_patient_id, _current_tenant_schema, arm_current_patient_id
    from app.db.models import PatientRow
    from app.services.client_email_consent import (
        EmailConsentAnswer,
        EmailConsentWording,
        record_email_consent,
    )
    from sqlalchemy.orm import Session as OrmSession

    client_a, _ = clients
    wording = EmailConsentWording(
        title="Email communication consent",
        body_markdown="Words",
        digest=_DIGEST,
        document_version_id=None,
    )
    schema_token = _current_tenant_schema.set(tenant_schema)
    patient_token = _current_patient_id.set(None)
    session = OrmSession(bind=engine)
    try:
        session.execute(text(f"SET search_path = {tenant_schema}, platform, public"))
        arm_current_patient_id(session, client_a)
        # The portal route locks the client's own row before it checks.
        assert session.get(PatientRow, client_a, with_for_update=True) is not None
        record_email_consent(
            session,
            client_a,
            EmailConsentAnswer(decision="granted", source="portal", wording=wording),
        )
        session.commit()
    finally:
        session.close()
        _current_tenant_schema.reset(schema_token)
        _current_patient_id.reset(patient_token)

    with engine.begin() as conn:
        _arm_user(conn, tenant_schema, _CLINICIAN_A)
        chart = conn.execute(
            text(
                "SELECT phi_email_consent, phi_email_consent_by, phi_email_consent_source"
                " FROM patients WHERE id = CAST(:pid AS uuid)"
            ),
            {"pid": client_a},
        ).one()
        event = conn.execute(
            text(
                "SELECT decision, source, wording_digest FROM client_email_consent_events"
                " WHERE patient_id = CAST(:pid AS uuid)"
            ),
            {"pid": client_a},
        ).one()
    assert tuple(chart) == (True, "client", "portal")
    assert tuple(event) == ("granted", "portal", _DIGEST)


@pytest.mark.parametrize("source", ["staff", "intake_form"])
def test_a_client_cannot_insert_an_answer_it_did_not_give_in_the_portal(
    engine: Engine, tenant_schema: str, clients: tuple[str, str], source: str
) -> None:
    client_a, _ = clients
    with engine.connect() as conn:
        _arm_patient(conn, tenant_schema, client_a)
        with pytest.raises(ProgrammingError, match="row-level security"):
            _insert(conn, client_a, source, by=_CLINICIAN_A)
        conn.rollback()


def test_a_client_cannot_insert_for_another_client(
    engine: Engine, tenant_schema: str, clients: tuple[str, str]
) -> None:
    client_a, client_b = clients
    with engine.connect() as conn:
        _arm_patient(conn, tenant_schema, client_a)
        with pytest.raises(ProgrammingError, match="row-level security"):
            _insert(conn, client_b, "portal")
        conn.rollback()


def test_a_client_reads_only_their_own_answers(
    engine: Engine, tenant_schema: str, clients: tuple[str, str]
) -> None:
    client_a, client_b = clients
    with engine.begin() as conn:
        _arm_patient(conn, tenant_schema, client_a)
        _insert(conn, client_a, "portal")
        _arm_user(conn, tenant_schema, _CLINICIAN_A)
        _insert(conn, client_b, "staff", by=_CLINICIAN_A)

    with engine.connect() as conn:
        _arm_user(conn, tenant_schema, _CLINICIAN_A)
        assert _visible(conn, client_b) >= 1  # control: B's row is there
        _arm_patient(conn, tenant_schema, client_a)
        assert _visible(conn, client_a) >= 1
        assert _visible(conn, client_b) == 0


def test_a_clinician_without_a_grant_reads_nothing(
    engine: Engine, tenant_schema: str, clients: tuple[str, str]
) -> None:
    client_a, _ = clients
    with engine.begin() as conn:
        _arm_user(conn, tenant_schema, _CLINICIAN_A)
        _insert(conn, client_a, "staff", by=_CLINICIAN_A)

    with engine.connect() as conn:
        _arm_user(conn, tenant_schema, _CLINICIAN_A)
        assert _visible(conn, client_a) >= 1  # control
        _arm_user(conn, tenant_schema, _CLINICIAN_B)
        assert _visible(conn, client_a) == 0
        with pytest.raises(ProgrammingError, match="row-level security"):
            _insert(conn, client_a, "staff", by=_CLINICIAN_B)
        conn.rollback()
