# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The coverage CSV import on real Postgres: matching, the replace rule, payers.

Runs as clinician A on a tenant session with A's principal armed, so the
patient grant decides which clients a row can reach, as it does in a request.

Run: ``make test-integration``.
"""

from __future__ import annotations

import os
import uuid
from datetime import date
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text
from tests.patient_seeds import seed_patient

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Engine
    from sqlalchemy.orm import Session

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_CLINICIAN_A = "3c5f2c0a-8b2e-5b9f-9e8d-8e4b7c3e3c03"
_CLINICIAN_B = "4d6a3d1b-9c3f-5cae-8f9e-9f5c8d4f4d04"


@pytest.fixture
def tenant(engine: Engine) -> Iterator[str]:
    from app.db.provisioning import create_practice_schema

    schema = f"practice_test_cov_import_{uuid.uuid4().hex[:8]}"
    create_practice_schema(engine, schema)
    yield schema
    with engine.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        conn.commit()


@pytest.fixture
def as_clinician(engine: Engine, tenant: str) -> Iterator[Any]:
    """Open a tenant session armed as a clinician; every one opened is closed after."""
    from app.db import _current_tenant_schema, _current_user_id, arm_current_user_id
    from sqlalchemy.orm import Session as OrmSession

    opened: list[tuple[Session, Any, Any]] = []

    def open_as(user_id: str) -> Session:
        tokens = (_current_tenant_schema.set(tenant), _current_user_id.set(user_id))
        session = OrmSession(bind=engine)
        session.execute(text(f"SET search_path = {tenant}, platform, public"))
        arm_current_user_id(session, user_id)
        opened.append((session, *tokens))
        return session

    yield open_as
    for session, schema_token, uid_token in reversed(opened):
        session.close()
        _current_user_id.reset(uid_token)
        _current_tenant_schema.reset(schema_token)


def _client(session: Session, user_id: str, first: str, last: str, dob: str) -> str:
    from app.repositories.postgres.patient import PostgresPatientRepository

    repo = PostgresPatientRepository(session)
    patient_id = seed_patient(repo, user_id, first_name=first, last_name=last, date_of_birth=dob).id
    session.commit()
    return patient_id


def _row(row_number: int, first: str, last: str, dob: date, **fields: Any) -> Any:
    from app.migration.readers.coverage_csv import CoverageCsvRow

    values: dict[str, Any] = {
        "payer_name": "Aetna",
        "payer_id": "60054",
        "member_id": "W100",
        "group_number": None,
        "plan_name": None,
        "relationship": "self",
        "subscriber_first_name": None,
        "subscriber_last_name": None,
        "subscriber_date_of_birth": None,
    } | fields
    return CoverageCsvRow(
        row_number=row_number, first_name=first, last_name=last, date_of_birth=dob, **values
    )


def _import(session: Session, *rows: Any) -> Any:
    from app.migration.readers.coverage_csv import CoverageCsv
    from app.repositories.postgres.coverage import (
        PostgresPatientCoverageRepository,
        PostgresPayerRepository,
    )
    from app.repositories.postgres.patient import PostgresPatientRepository
    from app.services.coverage_import import import_coverage

    result = import_coverage(
        CoverageCsv(rows=list(rows)),
        _CLINICIAN_A,
        PostgresPatientRepository(session),
        PostgresPayerRepository(session),
        PostgresPatientCoverageRepository(session),
    )
    session.commit()
    return result


def _plans(session: Session, patient_id: str) -> list[Any]:
    from app.repositories.postgres.coverage import PostgresPatientCoverageRepository

    return PostgresPatientCoverageRepository(session).list_by_patient(patient_id)


def test_matches_on_name_and_birth_date_among_the_callers_clients(as_clinician: Any) -> None:
    from app.services.coverage_import import NO_CLIENT, TWO_CLIENTS

    a = as_clinician(_CLINICIAN_A)
    ada = _client(a, _CLINICIAN_A, "Ada", "Lovelace", "1990-01-31")
    _client(a, _CLINICIAN_A, "Ada", "Lovelace", "1971-03-03")
    _client(a, _CLINICIAN_A, "Sam", "Twin", "2001-07-07")
    _client(a, _CLINICIAN_A, "Sam", "Twin", "2001-07-07")
    grace = _client(as_clinician(_CLINICIAN_B), _CLINICIAN_B, "Grace", "Hopper", "1985-12-09")

    result = _import(
        a,
        _row(2, " ada ", "LOVELACE", date(1990, 1, 31)),
        _row(3, "Ada", "Lovelace", date(1990, 2, 1)),
        _row(4, "Sam", "Twin", date(2001, 7, 7)),
        _row(5, "Grace", "Hopper", date(1985, 12, 9)),
        _row(6, "Ada", "Lovelace", date(1990, 1, 31), member_id="W200"),
    )

    assert (result.created, result.updated, result.unchanged) == (1, 0, 0)
    assert [(p.row_number, p.problem) for p in result.rejected] == [
        (3, NO_CLIENT),
        (4, TWO_CLIENTS),
        (5, NO_CLIENT),
        (6, "Row 2 already has this client's insurance."),
    ]
    assert [plan.member_id for plan in _plans(a, ada)] == ["W100"]
    # Control for the ungranted row: the colleague's client exists and has no plan.
    assert _plans(as_clinician(_CLINICIAN_B), grace) == []


def test_reimport_keeps_the_plan_and_a_new_member_id_replaces_it(as_clinician: Any) -> None:
    from app.repositories.postgres.coverage import PostgresPayerRepository

    a = as_clinician(_CLINICIAN_A)
    ada = _client(a, _CLINICIAN_A, "Ada", "Lovelace", "1990-01-31")
    dob = date(1990, 1, 31)

    first = _import(a, _row(2, "Ada", "Lovelace", dob, group_number="G-1"))
    assert first.created == 1

    again = _import(a, _row(2, "Ada", "Lovelace", dob, plan_name="Choice POS II"))
    assert (again.created, again.updated, again.unchanged) == (0, 1, 0)
    (kept,) = _plans(a, ada)
    assert (kept.group_number, kept.plan_name) == ("G-1", "Choice POS II")

    same = _import(a, _row(2, "Ada", "Lovelace", dob, group_number="G-OTHER"))
    assert (same.updated, same.unchanged) == (0, 1)
    assert _plans(a, ada)[0].group_number == "G-1"

    replaced = _import(
        a, _row(2, "Ada", "Lovelace", dob, payer_name="Cigna", payer_id="62308", member_id="C9")
    )
    assert (replaced.created, replaced.updated) == (0, 1)
    newest, old = _plans(a, ada)
    assert (newest.member_id, newest.active) == ("C9", True)
    assert (old.member_id, old.active) == ("W100", False)
    assert sorted(p.name for p in PostgresPayerRepository(a).list()) == ["Aetna", "Cigna"]


def test_a_payer_id_alone_finds_a_payer_on_the_list(as_clinician: Any) -> None:
    from app.services.coverage_import import UNKNOWN_PAYER_ID

    a = as_clinician(_CLINICIAN_A)
    ada = _client(a, _CLINICIAN_A, "Ada", "Lovelace", "1990-01-31")
    grace = _client(a, _CLINICIAN_A, "Grace", "Hopper", "1985-12-09")

    unknown = _import(a, _row(2, "Ada", "Lovelace", date(1990, 1, 31), payer_name=None))
    assert [(p.row_number, p.problem) for p in unknown.rejected] == [(2, UNKNOWN_PAYER_ID)]

    _import(a, _row(2, "Grace", "Hopper", date(1985, 12, 9)))
    known = _import(a, _row(2, "Ada", "Lovelace", date(1990, 1, 31), payer_name=None))
    assert known.created == 1
    assert _plans(a, ada)[0].payer_id == _plans(a, grace)[0].payer_id
