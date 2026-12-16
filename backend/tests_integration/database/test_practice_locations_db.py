# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Real-Postgres tests for the practice's offices.

The route tests prove the API over the in-memory repository; these prove the
table: every clinician reads the same offices (it is not row-scoped), the
partial unique index refuses a second active office with the same name and
lets an archived one's name be reused, and the first office takes the
billing profile's address.

Run: ``make test-integration``.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from app.db import _current_tenant_schema, arm_current_user_id, set_tenant_schema
from app.practice_locations.model import LocationNameTakenError, PracticeLocation
from app.practice_locations.postgres import PostgresPracticeLocationRepository
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Engine


_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason=(
        "PostgreSQL not configured. Set DATABASE_URL and "
        "DATABASE_BACKEND=postgres; testcontainers should set both."
    ),
)

_NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    """A session in a practice schema of its own, dropped afterwards."""
    from app.db.provisioning import create_practice_schema

    schema = f"practice_test_locations_{uuid.uuid4().hex[:8]}"
    create_practice_schema(engine, schema)
    sess = Session(bind=engine)
    set_tenant_schema(sess, schema)
    try:
        yield sess
    finally:
        sess.rollback()
        sess.close()
        _current_tenant_schema.set(None)
        with engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            conn.commit()


def _as_clinician(session: Session) -> PostgresPracticeLocationRepository:
    session.commit()
    arm_current_user_id(session, str(uuid.uuid4()))
    return PostgresPracticeLocationRepository(session)


def _office(name: str, position: int = 2, *, archived: bool = False) -> PracticeLocation:
    return PracticeLocation(
        id=str(uuid.uuid4()),
        name=name,
        position=position,
        created_at=_NOW,
        updated_at=_NOW,
        color="#2563eb",
        icon="building",
        archived_at=_NOW if archived else None,
    )


def test_two_clinicians_read_the_same_offices(session: Session) -> None:
    repo = _as_clinician(session)
    downtown = repo.save(_office("Downtown"))
    session.commit()

    colleague = _as_clinician(session)
    (found,) = colleague.list()

    assert found == downtown
    assert colleague.get(downtown.id) == downtown


def test_an_active_name_in_another_case_is_refused(session: Session) -> None:
    repo = _as_clinician(session)
    repo.save(_office("Downtown"))

    with pytest.raises(LocationNameTakenError):
        repo.save(_office("DOWNTOWN", position=3))
    assert [o.name for o in repo.list()] == ["Downtown"]  # the savepoint kept the first


def test_the_index_itself_refuses_a_duplicate_active_name(session: Session) -> None:
    _as_clinician(session)
    insert = text(
        "INSERT INTO practice_locations (id, name, position, created_at, updated_at) "
        "VALUES (CAST(:id AS uuid), :name, 1, now(), now())"
    )
    session.execute(insert, {"id": str(uuid.uuid4()), "name": "Annex"})
    with pytest.raises(IntegrityError):
        session.execute(insert, {"id": str(uuid.uuid4()), "name": "annex"})


def test_an_archived_name_is_free_to_reuse(session: Session) -> None:
    repo = _as_clinician(session)
    old = repo.save(_office("Downtown", archived=True))
    repo.save(_office("Downtown", position=3))

    assert [o.name for o in repo.list(include_archived=True)] == ["Downtown", "Downtown"]
    old.archived_at = None
    with pytest.raises(LocationNameTakenError):
        repo.save(old)


def test_the_first_office_takes_the_billing_address_once(session: Session) -> None:
    _as_clinician(session)
    session.execute(
        text(
            "INSERT INTO practice_billing_profile (id, address_line1, city, state, postal_code, "
            "created_at, updated_at) "
            "VALUES (1, '12 Elm St', 'Springfield', 'IL', '62701', now(), now())"
        )
    )
    repo = PostgresPracticeLocationRepository(session)

    repo.ensure_first_office()
    repo.ensure_first_office()

    (office,) = repo.list(include_archived=True)
    assert (office.name, office.position) == ("Office", 1)
    assert (office.address_line1, office.city, office.state, office.postal_code) == (
        "12 Elm St",
        "Springfield",
        "IL",
        "62701",
    )
    assert office.address_line2 is None


def test_no_billing_profile_gives_an_office_with_no_address(session: Session) -> None:
    repo = _as_clinician(session)
    repo.ensure_first_office()
    (office,) = repo.list()
    assert office.name == "Office"
    assert office.address_line1 is None


def test_an_id_that_is_not_a_uuid_is_simply_not_found(session: Session) -> None:
    assert _as_clinician(session).get("not-a-uuid") is None
