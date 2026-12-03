# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A cheque recorded against a signed visit settles it, on a real database.

Drives the real routes over Postgres as the ``pablo`` role: the payment lands
as one ``session`` row, the visit leaves ``/api/billing/unbilled-sessions``,
and the client's balance is zero rather than a credit.
"""

from __future__ import annotations

import itertools
import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from tests_integration.database.test_patient_charges_db import (  # noqa: F401 — fixtures, used by name
    _CLINICIAN_A,
    _CLINICIAN_B,
    _armed,
    _as,
    _seed_patient,
    client,
    tenant_schema,
)

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_RATE_CENTS = 15_000
_NOW = datetime(2026, 6, 1, 15, tzinfo=UTC)
#: A clinician's live appointments may not share a start time.
_HOURS = itertools.count()


def _signed_visit(engine: Engine, schema: str, patient_id: str) -> str:
    """A $150 visit with a signed note and its appointment; returns the appointment id."""
    session_id, appointment_id = str(uuid.uuid4()), str(uuid.uuid4())
    conn = _armed(engine, schema, _CLINICIAN_A)
    params = {
        "s": session_id,
        "a": appointment_id,
        "n": str(uuid.uuid4()),
        "pid": patient_id,
        "u": _CLINICIAN_A,
        "now": _NOW,
        "start": _NOW + timedelta(hours=next(_HOURS)),
        "rate": _RATE_CENTS,
    }
    for sql in (
        "UPDATE patients SET rate_cents = :rate WHERE id = CAST(:pid AS uuid)",
        "INSERT INTO therapy_sessions (id, user_id, patient_id, session_date, "
        "session_number, status, transcript, created_at) VALUES (CAST(:s AS uuid), "
        "CAST(:u AS uuid), CAST(:pid AS uuid), :now, 1, 'finalized', "
        'CAST(\'{"format": "txt", "content": ""}\' AS jsonb), :now)',
        "INSERT INTO notes (id, patient_id, session_id, note_type, content, status, "
        "author_user_id, restricted, created_at, updated_at, finalized_at) VALUES "
        "(CAST(:n AS uuid), CAST(:pid AS uuid), CAST(:s AS uuid), 'soap', CAST('{}' AS jsonb), "
        "'complete', CAST(:u AS uuid), false, :now, :now, :now)",
        "INSERT INTO appointments (id, user_id, patient_id, title, start_at, end_at, "
        "duration_minutes, status, session_type, is_exception, reminder_24h_sent, "
        "reminder_1h_sent, session_id, created_at) VALUES (CAST(:a AS uuid), CAST(:u AS uuid), "
        "CAST(:pid AS uuid), 'Session', :start, :start + interval '50 minutes', 50, "
        "'completed', 'individual', false, false, false, CAST(:s AS uuid), :now)",
    ):
        conn.execute(text(sql), params)
    conn.commit()
    conn.close()
    return appointment_id


@pytest.fixture
def visit_client(client: TestClient) -> TestClient:  # noqa: F811 — the imported fixture
    from app.routes import billing_queue, patient_write_offs

    client.app.include_router(billing_queue.router)  # type: ignore[attr-defined]
    client.app.include_router(patient_write_offs.router)  # type: ignore[attr-defined]
    return client


def _unbilled_appointment_ids(http: TestClient) -> set[str]:
    response = http.get("/api/billing/unbilled-sessions", headers=_as(_CLINICIAN_A))
    assert response.status_code == 200, response.text
    return {item["appointment_id"] for item in response.json()["items"]}


def _pay(http: TestClient, patient_id: str, appointment_id: str, amount_cents: int) -> int:
    return http.post(
        f"/api/patients/{patient_id}/payments",
        json={"amount_cents": amount_cents, "method": "check", "appointment_id": appointment_id},
        headers=_as(_CLINICIAN_A),
    ).status_code


def test_a_check_for_the_visit_clears_unbilled_and_nets_to_zero(
    engine: Engine,
    tenant_schema: str,  # noqa: F811 — the imported fixture
    visit_client: TestClient,
) -> None:
    patient_id = _seed_patient(engine, tenant_schema, _CLINICIAN_A, "Paidby-Check")
    appointment_id = _signed_visit(engine, tenant_schema, patient_id)
    assert appointment_id in _unbilled_appointment_ids(visit_client)

    assert _pay(visit_client, patient_id, appointment_id, _RATE_CENTS) == 200

    assert appointment_id not in _unbilled_appointment_ids(visit_client)
    balance = visit_client.get(f"/api/patients/{patient_id}/balance", headers=_as(_CLINICIAN_A))
    assert balance.status_code == 200
    assert balance.json()["balance_cents"] == 0
    assert _pay(visit_client, patient_id, appointment_id, _RATE_CENTS) == 409


def test_a_visit_that_cannot_settle_is_refused_and_writes_nothing(
    engine: Engine,
    tenant_schema: str,  # noqa: F811 — the imported fixture
    visit_client: TestClient,
) -> None:
    patient_id = _seed_patient(engine, tenant_schema, _CLINICIAN_A, "Partial-Payer")
    other_id = _seed_patient(engine, tenant_schema, _CLINICIAN_A, "Other-Client")
    hidden_id = _seed_patient(engine, tenant_schema, _CLINICIAN_B, "Not-Granted")
    appointment_id = _signed_visit(engine, tenant_schema, patient_id)

    assert _pay(visit_client, patient_id, appointment_id, _RATE_CENTS - 1) == 422
    assert _pay(visit_client, other_id, appointment_id, _RATE_CENTS) == 404
    assert _pay(visit_client, hidden_id, appointment_id, _RATE_CENTS) == 404
    assert _pay(visit_client, patient_id, str(uuid.uuid4()), _RATE_CENTS) == 404

    assert appointment_id in _unbilled_appointment_ids(visit_client)
    charges = visit_client.get(f"/api/patients/{patient_id}/charges", headers=_as(_CLINICIAN_A))
    assert charges.json() == []
