# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The new-patient warning on a real practice schema, under the row policies.

``prior_visits.last_seen_before`` is read as Avery, who holds the grant on the
client, and as Blake, who does not. A visit Blake held still counts for Avery;
Blake reads none of Avery's. Then the superbill route: a 99203 for a client Blake saw
last year downloads, with the warning in its header.

The practice, the callers and the request harness are the cross-clinician
export module's.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from app.claims.prior_visits import last_seen_before
from app.repositories.postgres.appointment import PostgresAppointmentRepository
from app.routes.superbills import WARNINGS_HEADER
from app.scheduling_engine.models.appointment import Appointment
from sqlalchemy import text

from tests_integration.api import test_cross_clinician_export_routes as export_harness

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_SERVICE_DATE = date(2026, 6, 15)
_AVERY = export_harness._AVERY
_BLAKE = export_harness._BLAKE
_open_session = export_harness._open_session
_close_session = export_harness._close_session
_seed_patient = export_harness._seed_patient

# The export module's fixtures, found by pytest under these names.
_arming_here_stays_here = export_harness._arming_here_stays_here
_encryption_key = export_harness._encryption_key
tenant_schema = export_harness.tenant_schema
seed = export_harness.seed
caller = export_harness.caller
client = export_harness.client


def _client_of_averys(engine: Engine, schema: str) -> str:
    patient = str(uuid.uuid4())
    _seed_patient(engine, schema, _AVERY, patient, "Quinn", "Harrowmere")
    return patient


def _visit(
    engine: Engine,
    schema: str,
    clinician: str,
    patient: str,
    at: datetime,
    *,
    status: str = "completed",
    code: str = "90837",
) -> None:
    """A visit on ``clinician``'s calendar, written as them."""
    session, tokens = _open_session(engine, schema, clinician)
    try:
        PostgresAppointmentRepository(session).create(
            Appointment(
                id=str(uuid.uuid4()),
                user_id=clinician,
                patient_id=patient,
                title="Session",
                start_at=at,
                end_at=at + timedelta(minutes=50),
                duration_minutes=50,
                status=status,
                session_type="Individual therapy",
                provider="zoom",
                video_link="https://meet.example/room",
                place_of_service="10",
                service_code=code,
                created_at=at,
                updated_at=at,
            )
        )
        session.commit()
    finally:
        _close_session(session, tokens)


def _note(
    engine: Engine,
    schema: str,
    patient: str,
    held: datetime,
    *,
    signed: bool,
    deleted: bool = False,
    session_deleted: bool = False,
    standalone: bool = False,
) -> None:
    """Avery's session on ``held`` and its note, signed or not; signed two days later.

    A ``standalone`` note has no session.
    """
    session, tokens = _open_session(engine, schema, _AVERY)
    session_id = None if standalone else str(uuid.uuid4())
    try:
        if session_id is not None:
            session.execute(
                text(
                    "INSERT INTO therapy_sessions (id, user_id, patient_id, session_date, "
                    "session_number, status, transcript, deleted_at, created_at, updated_at) "
                    "VALUES (CAST(:id AS uuid), CAST(:u AS uuid), CAST(:pid AS uuid), :held, "
                    "1, 'finalized', CAST('{}' AS jsonb), :gone, now(), now())"
                ),
                {
                    "id": session_id,
                    "u": _AVERY,
                    "pid": patient,
                    "held": held,
                    "gone": held + timedelta(days=3) if session_deleted else None,
                },
            )
        session.execute(
            text(
                "INSERT INTO notes (id, patient_id, session_id, note_type, status, "
                "author_user_id, restricted, finalized_at, deleted_at, created_at, updated_at) "
                "VALUES (gen_random_uuid(), CAST(:pid AS uuid), CAST(:sid AS uuid), 'soap', "
                "'complete', CAST(:u AS uuid), false, :signed, :deleted, now(), now())"
            ),
            {
                "pid": patient,
                "sid": session_id,
                "u": _AVERY,
                "signed": held + timedelta(days=2) if signed else None,
                "deleted": held + timedelta(days=3) if deleted else None,
            },
        )
        session.commit()
    finally:
        _close_session(session, tokens)


def _last_seen(
    engine: Engine, schema: str, reader: str, patient: str, service_date: date = _SERVICE_DATE
) -> date | None:
    session, tokens = _open_session(engine, schema, reader)
    try:
        return last_seen_before(session, patient, service_date, UTC)
    finally:
        _close_session(session, tokens)


def _at(day: date, hour: int = 15) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=UTC)


def test_a_colleagues_visit_counts_for_the_clinician_with_the_grant(
    engine: Engine, tenant_schema: str
) -> None:
    patient = _client_of_averys(engine, tenant_schema)
    _visit(engine, tenant_schema, _BLAKE, patient, _at(date(2023, 7, 20)))
    assert _last_seen(engine, tenant_schema, _AVERY, patient) == date(2023, 7, 20)
    # Blake, with no grant, reads only the visit Blake held.
    _visit(engine, tenant_schema, _AVERY, patient, _at(date(2024, 2, 2)))
    assert _last_seen(engine, tenant_schema, _AVERY, patient) == date(2024, 2, 2)
    assert _last_seen(engine, tenant_schema, _BLAKE, patient) == date(2023, 7, 20)


def test_the_window_is_three_years_back_and_stops_before_the_date_of_service(
    engine: Engine, tenant_schema: str
) -> None:
    patient = _client_of_averys(engine, tenant_schema)
    _visit(engine, tenant_schema, _AVERY, patient, _at(date(2023, 6, 14), hour=23))
    _visit(engine, tenant_schema, _AVERY, patient, _at(_SERVICE_DATE, hour=1))
    assert _last_seen(engine, tenant_schema, _AVERY, patient) is None
    _visit(engine, tenant_schema, _AVERY, patient, _at(date(2023, 6, 15), hour=0))
    assert _last_seen(engine, tenant_schema, _AVERY, patient) == date(2023, 6, 15)


def test_a_cancelled_no_show_or_pending_visit_does_not_count(
    engine: Engine, tenant_schema: str
) -> None:
    patient = _client_of_averys(engine, tenant_schema)
    for hour, status in enumerate(("cancelled", "no_show", "pending"), start=8):
        _visit(engine, tenant_schema, _AVERY, patient, _at(date(2026, 1, 5), hour), status=status)
    assert _last_seen(engine, tenant_schema, _AVERY, patient) is None


def test_a_confirmed_visit_that_has_happened_counts_on_its_date(
    engine: Engine, tenant_schema: str
) -> None:
    """Nothing marks a visit completed by itself, so a confirmed past one stands in."""
    patient = _client_of_averys(engine, tenant_schema)
    _visit(engine, tenant_schema, _AVERY, patient, _at(_SERVICE_DATE, hour=3), status="confirmed")
    assert _last_seen(engine, tenant_schema, _AVERY, patient) is None
    _visit(engine, tenant_schema, _BLAKE, patient, _at(date(2025, 9, 3)), status="confirmed")
    assert _last_seen(engine, tenant_schema, _AVERY, patient) == date(2025, 9, 3)


def test_a_confirmed_visit_still_to_come_does_not_count(engine: Engine, tenant_schema: str) -> None:
    """A date of service a month out: a confirmed visit before it, but after today, is not one."""
    patient = _client_of_averys(engine, tenant_schema)
    today = datetime.now(UTC).date()
    later = today + timedelta(days=30)
    _visit(
        engine,
        tenant_schema,
        _AVERY,
        patient,
        _at(today + timedelta(days=10), 11),
        status="confirmed",
    )
    assert _last_seen(engine, tenant_schema, _AVERY, patient, later) is None
    _visit(
        engine,
        tenant_schema,
        _AVERY,
        patient,
        _at(today - timedelta(days=11), 11),
        status="confirmed",
    )
    assert _last_seen(engine, tenant_schema, _AVERY, patient, later) == today - timedelta(days=11)


def test_a_signed_note_counts_on_its_sessions_date(engine: Engine, tenant_schema: str) -> None:
    patient = _client_of_averys(engine, tenant_schema)
    _note(engine, tenant_schema, patient, _at(date(2026, 2, 1)), signed=False)
    _note(engine, tenant_schema, patient, _at(date(2026, 3, 1)), signed=True, deleted=True)
    assert _last_seen(engine, tenant_schema, _AVERY, patient) is None
    _note(engine, tenant_schema, patient, _at(date(2025, 11, 9)), signed=True)
    assert _last_seen(engine, tenant_schema, _AVERY, patient) == date(2025, 11, 9)


def test_a_note_on_a_deleted_session_does_not_count(engine: Engine, tenant_schema: str) -> None:
    patient = _client_of_averys(engine, tenant_schema)
    _note(engine, tenant_schema, patient, _at(date(2026, 3, 1)), signed=True, session_deleted=True)
    assert _last_seen(engine, tenant_schema, _AVERY, patient) is None


def test_a_signed_note_with_no_session_does_not_count(engine: Engine, tenant_schema: str) -> None:
    """Signing a note is not a visit: the copy says the client was seen on that date."""
    patient = _client_of_averys(engine, tenant_schema)
    _note(engine, tenant_schema, patient, _at(date(2026, 3, 1)), signed=True, standalone=True)
    assert _last_seen(engine, tenant_schema, _AVERY, patient) is None


def test_the_later_of_a_visit_and_a_note_is_named(engine: Engine, tenant_schema: str) -> None:
    patient = _client_of_averys(engine, tenant_schema)
    _visit(engine, tenant_schema, _BLAKE, patient, _at(date(2025, 4, 2)))
    _note(engine, tenant_schema, patient, _at(date(2024, 4, 2)), signed=True)
    assert _last_seen(engine, tenant_schema, _AVERY, patient) == date(2025, 4, 2)
    _note(engine, tenant_schema, patient, _at(date(2025, 12, 1)), signed=True)
    assert _last_seen(engine, tenant_schema, _AVERY, patient) == date(2025, 12, 1)


def _superbill_warnings(client: TestClient, patient: str, day: date) -> list[dict[str, str]]:
    """The superbill is issued; what its header warns of."""
    resp = client.get(f"/api/patients/{patient}/superbill?start={day}&end={day}")
    assert resp.status_code == 200, resp.text
    assert resp.content.startswith(b"%PDF")
    return json.loads(resp.headers[WARNINGS_HEADER])


def test_a_superbill_for_a_client_seen_last_year_warns_and_is_still_issued(
    engine: Engine, tenant_schema: str, client: TestClient
) -> None:
    patient = _client_of_averys(engine, tenant_schema)
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {tenant_schema}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _AVERY})
        conn.execute(
            text("UPDATE patients SET rate_cents = 15000 WHERE id = CAST(:pid AS uuid)"),
            {"pid": patient},
        )
    day = datetime.now(UTC).date() - timedelta(days=10)
    _visit(engine, tenant_schema, _AVERY, patient, _at(day), code="99203")
    assert _superbill_warnings(client, patient, day) == []

    last_year = day - timedelta(days=365)
    _visit(engine, tenant_schema, _BLAKE, patient, _at(last_year))
    assert _superbill_warnings(client, patient, day) == [
        {
            "severity": "warning",
            "code": "new_patient_seen_before",
            "message": f"This client was seen in this practice on {last_year:%m/%d/%Y}. "
            "If that visit was in the same specialty, a payer may not pay new-patient code 99203.",
            "field": "lines[0].cpt",
        }
    ]
