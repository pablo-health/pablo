# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Real-Postgres tests for the drafting lease on a session.

The unit suite (``tests/test_soap_delivery_guard.py``) proves the guard
against the in-memory repository. These prove the conditional write itself:
of two deliveries that try to take one session at once, exactly one wins, and
a live hold refuses while a stale or empty one is taken.
"""

from __future__ import annotations

import os
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from app.db.models import Base, TherapySessionRow
from app.models.enums import SessionStatus
from app.repositories.postgres.session import PostgresTherapySessionRepository
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy import Table
    from sqlalchemy.engine import Engine
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.skipif(
    os.environ.get("DATABASE_BACKEND") != "postgres", reason="needs a real Postgres"
)

NOW = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)
STALE_BEFORE = NOW - timedelta(seconds=960)
QUEUED_AFTER = NOW - timedelta(seconds=120)


def _with_parents(table: Table) -> list[Table]:
    """The table and every table its foreign keys reach, parents first."""
    seen: dict[str, Table] = {}

    def _visit(t: Table) -> None:
        for fk in t.foreign_keys:
            if fk.column.table.name not in seen and fk.column.table is not t:
                _visit(fk.column.table)  # type: ignore[arg-type]
        seen.setdefault(t.name, t)

    _visit(table)
    return list(seen.values())


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    schema = f"lease_{uuid.uuid4().hex[:12]}"
    eng = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)

    # On every checkout, not once per connection: a checkin reset can drop it.
    @event.listens_for(eng, "checkout")
    def _search_path(dbapi_conn, _record, _proxy) -> None:  # type: ignore[no-untyped-def]
        with dbapi_conn.cursor() as cur:
            cur.execute(f"SET search_path = {schema}, public")

    with eng.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
    with eng.begin() as conn:
        Base.metadata.create_all(
            conn, tables=_with_parents(Base.metadata.tables["therapy_sessions"])
        )
    yield eng
    with eng.begin() as conn:
        conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
    eng.dispose()


def _seed(engine: Engine, *, status: str, stamp: datetime | None, queued_at: datetime = NOW) -> str:
    session_id = str(uuid.uuid4())
    with sessionmaker(bind=engine)() as db, db.begin():
        db.add(
            TherapySessionRow(
                id=session_id,
                user_id=str(uuid.uuid4()),
                patient_id=str(uuid.uuid4()),
                session_date=NOW,
                session_number=1,
                status=status,
                transcript={"format": "txt", "content": ""},
                created_at=queued_at - timedelta(hours=1),
                updated_at=queued_at,
                processing_started_at=stamp,
            )
        )
    return session_id


def _take(db: Session, session_id: str) -> bool:
    return PostgresTherapySessionRepository(db).take_generation_lease(
        session_id, now=NOW, stale_before=STALE_BEFORE, queued_after=QUEUED_AFTER
    )


QUEUED = NOW - timedelta(minutes=5)
JUST_QUEUED = NOW - timedelta(seconds=30)
PROCESSING = SessionStatus.PROCESSING.value


@pytest.mark.parametrize(
    ("status", "stamp", "queued_at", "won"),
    [
        (PROCESSING, None, QUEUED, True),
        (PROCESSING, NOW - timedelta(hours=1), QUEUED, True),
        (PROCESSING, NOW - timedelta(seconds=30), QUEUED, False),
        # Stale, and later than the session's last write: only the stale arm frees it.
        (PROCESSING, NOW - timedelta(minutes=20), NOW - timedelta(minutes=25), True),
        # The stamp older releases wrote when they queued the job: no hold.
        (PROCESSING, JUST_QUEUED, JUST_QUEUED, True),
        # A drafting attempt's hold, then an edit to the session: still held.
        (PROCESSING, NOW - timedelta(minutes=7), NOW - timedelta(minutes=1), False),
        (PROCESSING, QUEUED, QUEUED, False),
        (SessionStatus.PENDING_REVIEW.value, None, QUEUED, False),
    ],
)
def test_the_lease_is_taken_only_when_free(
    engine: Engine, status: str, stamp: datetime | None, queued_at: datetime, won: bool
) -> None:
    session_id = _seed(engine, status=status, stamp=stamp, queued_at=queued_at)
    with sessionmaker(bind=engine)() as db, db.begin():
        assert _take(db, session_id) is won
    with engine.connect() as conn:
        stored = conn.execute(
            text("SELECT processing_started_at FROM therapy_sessions WHERE id = :id"),
            {"id": session_id},
        ).scalar_one()
    assert stored == (NOW if won else stamp)


def test_two_concurrent_takers_one_wins(engine: Engine) -> None:
    session_id = _seed(engine, status=PROCESSING, stamp=None, queued_at=QUEUED)
    first = sessionmaker(bind=engine)()
    second_result: list[bool] = []

    first.begin()
    assert _take(first, session_id) is True  # holds the row lock, uncommitted

    def _second() -> None:
        with sessionmaker(bind=engine)() as db, db.begin():
            second_result.append(_take(db, session_id))

    racer = threading.Thread(target=_second)
    racer.start()
    racer.join(timeout=1)
    assert racer.is_alive(), "the second taker should wait on the first's row lock"

    first.commit()
    first.close()
    racer.join(timeout=10)

    assert second_result == [False]
