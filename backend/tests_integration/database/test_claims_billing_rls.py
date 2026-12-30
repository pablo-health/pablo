# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who may read and write a client's claims without a grant on the client.

``claims``, ``claim_lines`` and ``claim_events`` follow the client's grants,
and ``rls_practice_billing`` adds the practice's owner, admins and billers
(``practice_biller_sql``, the SQL form of ``billing_access.can_bill``). Built
with the real ``create_practice_schema`` under the NOBYPASSRLS ``pablo`` role.

The cast: the CLINICIAN who treats the client; the OWNER, an ADMIN, a STAFF
BILLER and a CLINICIAN BILLER (a clinician holding the biller role), none of
whom do; a COLLEAGUE who neither treats the client nor may bill; and a FRONT
DESK staff member, whose role is not billing.
"""

from __future__ import annotations

import json
import os
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests_integration.database.test_claims_rls import _claim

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

_CLINICIAN, _OWNER, _ADMIN, _COLLEAGUE = (str(uuid.uuid4()) for _ in range(4))
_STAFF_BILLER, _CLINICIAN_BILLER, _FRONT_DESK = (str(uuid.uuid4()) for _ in range(3))
_TABLES = ("claims", "claim_lines", "claim_events")
_BILLERS = pytest.mark.parametrize(
    "biller",
    [_OWNER, _ADMIN, _STAFF_BILLER, _CLINICIAN_BILLER],
    ids=["owner", "admin", "staff_biller", "clinician_biller"],
)
_NOT_BILLERS = pytest.mark.parametrize(
    "reader", [_COLLEAGUE, _FRONT_DESK], ids=["colleague", "front_desk"]
)


class _Practice:
    def __init__(self, practice_id: str, schema: str, client: str, coverage: str, payer: str):
        self.practice_id = practice_id
        self.schema = schema
        self.client = client
        self.coverage = coverage
        self.payer = payer


def _as(conn: Connection, schema: str, user_id: str | None, patient_id: str = "") -> None:
    conn.execute(text(f"SET search_path = {schema}, platform, public"))
    conn.execute(text("SELECT set_config('app.current_user_id', :u, false)"), {"u": user_id or ""})
    conn.execute(text("SELECT set_config('app.current_patient_id', :p, false)"), {"p": patient_id})


@pytest.fixture(scope="module")
def practice(engine: Engine) -> Iterator[_Practice]:
    from app.db.provisioning import create_practice_schema

    schema = f"practice_test_claim_billing_{uuid.uuid4().hex[:8]}"
    create_practice_schema(engine, schema)
    practice_id = f"test-practice-{uuid.uuid4().hex[:8]}"
    client, coverage, payer = (str(uuid.uuid4()) for _ in range(3))
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO platform.practices (id, name, schema_name, owner_email,"
                " owner_user_id, product, status, is_active, created_at)"
                " VALUES (:id, 'Group Practice', :schema, 'owner@example.com',"
                " CAST(:owner AS uuid), 'pablo', 'active', TRUE, now())"
            ),
            {"id": practice_id, "schema": schema, "owner": _OWNER},
        )
        _as(conn, schema, _CLINICIAN)
        conn.execute(
            text(
                "INSERT INTO patients (id, first_name, last_name, first_name_lower,"
                " last_name_lower, status, session_count, created_at, updated_at)"
                " VALUES (CAST(:p AS uuid), 'Sam', 'Client', 'sam', 'client', 'active', 0,"
                " now(), now())"
            ),
            {"p": client},
        )
        conn.execute(
            text(
                "INSERT INTO patient_clinicians (patient_id, user_id, granted_by)"
                " VALUES (CAST(:p AS uuid), :u, :u)"
            ),
            {"p": client, "u": _CLINICIAN},
        )
        conn.execute(
            text(
                "INSERT INTO practice_admins (user_id, granted_by, granted_at)"
                " VALUES (:a, :o, now())"
            ),
            {"a": _ADMIN, "o": _OWNER},
        )
        for staff in (_STAFF_BILLER, _FRONT_DESK):
            conn.execute(
                text(
                    "INSERT INTO practice_staff (user_id, made_by, made_at) VALUES (:s, :o, now())"
                ),
                {"s": staff, "o": _OWNER},
            )
        for member, role in (
            (_STAFF_BILLER, "biller"),
            (_CLINICIAN_BILLER, "biller"),
            (_FRONT_DESK, "front_desk"),
        ):
            conn.execute(
                text(
                    "INSERT INTO practice_member_roles (user_id, role, granted_by, granted_at)"
                    " VALUES (:m, :r, :o, now())"
                ),
                {"m": member, "r": role, "o": _OWNER},
            )
        conn.execute(
            text(
                "INSERT INTO payers (id, name, payer_id, created_at, updated_at)"
                " VALUES (CAST(:p AS uuid), 'Acme Health', 'ACME1', now(), now())"
            ),
            {"p": payer},
        )
        conn.execute(
            text(
                "INSERT INTO patient_coverage (id, patient_id, payer_id, member_id, active,"
                " created_at, updated_at) VALUES (CAST(:c AS uuid), CAST(:pid AS uuid),"
                " CAST(:p AS uuid), 'M-1', true, now(), now())"
            ),
            {"c": coverage, "pid": client, "p": payer},
        )
    yield _Practice(practice_id, schema, client, coverage, payer)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM platform.practices WHERE id = :id"), {"id": practice_id})
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))


@contextmanager
def _session(engine: Engine, practice: _Practice, user_id: str) -> Iterator[Session]:
    with engine.connect() as conn:
        _as(conn, practice.schema, user_id)
        conn.commit()  # or the session joins this transaction and its commit is not one
        session = Session(bind=conn)
        try:
            yield session
        finally:
            session.close()


def _insert_event(session: Session, claim_id: str, patient_id: str) -> None:
    session.execute(
        text(
            "INSERT INTO claim_events (id, claim_id, patient_id, kind, detail, occurred_at,"
            " created_at) VALUES (CAST(:id AS uuid), CAST(:c AS uuid), CAST(:p AS uuid),"
            " 'submitted', CAST(:d AS jsonb), now(), now())"
        ),
        {"id": str(uuid.uuid4()), "c": claim_id, "p": patient_id, "d": json.dumps({})},
    )


def _counts(engine: Engine, practice: _Practice, user_id: str | None, **patient: str) -> Any:
    with engine.connect() as conn:
        _as(conn, practice.schema, user_id, patient.get("patient_id", ""))
        return {
            table: conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()  # noqa: S608
            for table in _TABLES
        }


@_BILLERS
def test_a_biller_with_no_grant_writes_and_reads_back_a_claim(
    engine: Engine, practice: _Practice, biller: str
) -> None:
    from app.repositories.postgres.claims import PostgresClaimRepository

    with _session(engine, practice, biller) as session:
        repo = PostgresClaimRepository(session)
        created = repo.create(_claim(practice.client, practice.coverage, practice.payer))
        _insert_event(session, created.id, practice.client)
        session.commit()
        read = repo.get(created.id)
        assert read is not None
        assert [line.id for line in read.lines] == [line.id for line in created.lines]
        assert created.id in {c.id for c in repo.list_by_patient(practice.client)}
    seen = _counts(engine, practice, biller)
    assert all(seen[table] >= 1 for table in _TABLES), seen


@_NOT_BILLERS
def test_a_member_who_may_not_bill_reads_none_and_writes_none(
    engine: Engine, practice: _Practice, reader: str
) -> None:
    from app.repositories.postgres.claims import PostgresClaimRepository

    # Control: the treating clinician reads the rows the billers wrote.
    assert all(n >= 1 for n in _counts(engine, practice, _CLINICIAN).values())
    assert _counts(engine, practice, reader) == dict.fromkeys(_TABLES, 0)

    with _session(engine, practice, reader) as session:
        with pytest.raises(DBAPIError, match="row-level security"):
            PostgresClaimRepository(session).create(
                _claim(practice.client, practice.coverage, practice.payer)
            )
        session.rollback()
        claim_id = str(uuid.uuid4())
        with pytest.raises(DBAPIError, match="row-level security"):
            _insert_event(session, claim_id, practice.client)
        session.rollback()


def test_the_client_as_a_portal_principal_reads_none(engine: Engine, practice: _Practice) -> None:
    assert all(n >= 1 for n in _counts(engine, practice, _OWNER).values())
    assert _counts(engine, practice, None, patient_id=practice.client) == dict.fromkeys(_TABLES, 0)


@pytest.mark.parametrize(
    ("user_id", "expected"),
    [
        (_OWNER, True),
        (_ADMIN, True),
        (_STAFF_BILLER, True),
        (_CLINICIAN_BILLER, True),
        (_CLINICIAN, False),
        (_COLLEAGUE, False),
        (_FRONT_DESK, False),
    ],
    ids=[
        "owner",
        "admin",
        "staff_biller",
        "clinician_biller",
        "clinician",
        "colleague",
        "front_desk",
    ],
)
def test_the_sql_biller_test_and_can_bill_agree(
    engine: Engine, practice: _Practice, user_id: str, expected: bool
) -> None:
    from app.billing_access import can_bill
    from app.db.platform_models import PracticeRow
    from app.db.rls_inference.table import practice_biller_sql
    from app.models import User
    from app.repositories.postgres.practice_admin import PostgresPracticeAdminRepository

    with _session(engine, practice, user_id) as session:
        predicate = practice_biller_sql(practice.schema, "claims")
        in_sql = session.execute(text(f"SELECT {predicate}")).scalar_one()
        row = session.get(PracticeRow, practice.practice_id)
        assert row is not None
        user = User(
            id=user_id, email=f"{user_id}@example.com", name="Someone", created_at=datetime.now(UTC)
        )
        with (
            patch(
                "app.repositories.get_practice_admin_repository",
                return_value=PostgresPracticeAdminRepository(session),
            ),
            patch("app.permissions.practice_roles.get_db_session", return_value=session),
        ):
            in_python = can_bill(row, user)
    assert (in_sql, in_python) == (expected, expected)


_DIRECTORY_ROLE = "pablo_practice_directory"


@pytest.mark.parametrize(
    "reader",
    [_OWNER, _ADMIN, _STAFF_BILLER, _COLLEAGUE],
    ids=["owner", "admin", "staff_biller", "colleague"],
)
def test_the_directory_role_evaluates_the_billing_policy(
    engine: Engine, practice: _Practice, reader: str
) -> None:
    """The billing policy names no role, so the directory role evaluates its arms too."""
    from app.repositories.postgres.claims import PostgresClaimRepository

    with _session(engine, practice, _CLINICIAN) as session:
        created = PostgresClaimRepository(session).create(
            _claim(practice.client, practice.coverage, practice.payer)
        )
        session.commit()
    with engine.connect() as conn:
        _as(conn, practice.schema, reader)
        conn.execute(text(f"SET ROLE {_DIRECTORY_ROLE}"))
        read = conn.execute(
            text("SELECT DISTINCT c.id FROM claims c JOIN claim_lines l ON l.claim_id = c.id")
        ).scalars()
        assert created.id in {str(claim_id) for claim_id in read}
        # The real reader of claims as the role, called as the app calls it.
        conn.execute(text("RESET ROLE"))
        conn.execute(
            text("SELECT * FROM practice_clinician_summary(now() - interval '1 day', now(), now())")
        ).all()


def test_the_directory_role_reads_only_what_the_billing_policy_needs(
    engine: Engine, practice: _Practice
) -> None:
    with engine.connect() as conn:
        granted = conn.execute(
            text(
                "SELECT table_schema = 'platform', table_name, column_name"
                " FROM information_schema.column_privileges"
                " WHERE grantee = :role"
                " AND table_name IN ('practice_admins', 'practice_member_roles', 'practices')"
                " AND table_schema IN (:schema, 'platform')"
            ),
            {"role": _DIRECTORY_ROLE, "schema": practice.schema},
        ).all()
    assert sorted(tuple(row) for row in granted) == [
        (False, "practice_admins", "user_id"),
        (False, "practice_member_roles", "role"),
        (False, "practice_member_roles", "user_id"),
        (True, "practices", "owner_user_id"),
        (True, "practices", "schema_name"),
    ]


def test_a_biller_whose_role_is_revoked_reads_none_on_the_next_query(
    engine: Engine, practice: _Practice
) -> None:
    member = str(uuid.uuid4())

    def _run(sql: str) -> None:
        with engine.begin() as conn:
            _as(conn, practice.schema, _OWNER)
            conn.execute(text(sql), {"m": member, "o": _OWNER})

    _run(
        "INSERT INTO practice_member_roles (user_id, role, granted_by, granted_at)"
        " VALUES (:m, 'biller', :o, now())"
    )
    assert all(n >= 1 for n in _counts(engine, practice, member).values())
    _run("DELETE FROM practice_member_roles WHERE user_id = CAST(:m AS uuid) AND granted_by = :o")
    assert _counts(engine, practice, member) == dict.fromkeys(_TABLES, 0)
