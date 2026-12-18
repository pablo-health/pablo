# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Two whole-week saves for one clinician at once: the second waits for the first.

``PUT /api/availability/week`` reads the stored week, deletes it and writes
the new one. Without ``lock_week`` both saves read the same rows and both
insert, so the clinician's week becomes the union of the two.

Run: ``make test-integration``.
"""

from __future__ import annotations

import contextlib
import os
import threading
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from app.db.provisioning import create_practice_schema
from app.repositories.postgres.availability_rule import PostgresAvailabilityRuleRepository
from app.scheduling_engine.models.availability import AvailabilityRule, RuleType
from sqlalchemy import text
from sqlalchemy.orm import Session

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

_CLINICIAN = str(uuid.uuid4())
_NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


@pytest.fixture
def schema(engine: Engine) -> Iterator[str]:
    name = f"practice_test_week_race_{uuid.uuid4().hex[:8]}"
    create_practice_schema(engine, name)
    yield name
    with engine.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{name}" CASCADE'))
        conn.commit()


def _armed(engine: Engine, schema: str) -> Connection:
    """A connection in ``schema`` as the clinician, committed so a Session can own the next one."""
    conn = engine.connect()
    conn.execute(text(f"SET search_path = {schema}, platform, public"))
    conn.execute(text("SELECT set_config('app.current_user_id', :u, false)"), {"u": _CLINICIAN})
    conn.commit()
    return conn


def _hours(label: str) -> AvailabilityRule:
    return AvailabilityRule(
        id=str(uuid.uuid4()),
        user_id=_CLINICIAN,
        rule_type=RuleType.WORKING_HOURS,
        enforcement="hard",
        params={"day_of_week": 0, "start": "09:00", "end": "17:00", "place": "video", "n": label},
        created_at=_NOW,
        updated_at=_NOW,
    )


def test_two_saves_at_once_leave_one_week(engine: Engine, schema: str) -> None:
    seed = _armed(engine, schema)
    with Session(bind=seed) as session:
        PostgresAvailabilityRuleRepository(session).create(_hours("before"))
        session.commit()
    seed.close()

    both_read = threading.Barrier(2)
    errors: list[BaseException] = []

    def save(label: str) -> None:
        conn = _armed(engine, schema)
        session = Session(bind=conn)
        try:
            repo = PostgresAvailabilityRuleRepository(session)
            repo.lock_week(_CLINICIAN)
            stored = repo.list_by_user(_CLINICIAN)
            # Unlocked, both saves get here holding the same rows. Locked, the
            # second is still waiting in lock_week, so the first goes on alone.
            with contextlib.suppress(threading.BrokenBarrierError):
                both_read.wait(timeout=3)
            for rule in stored:
                repo.delete(rule.id, _CLINICIAN)
            repo.create(_hours(label))
            session.commit()
        except BaseException as exc:
            session.rollback()
            errors.append(exc)
        finally:
            session.close()
            conn.close()

    threads = [threading.Thread(target=save, args=(label,)) for label in ("one", "two")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    check = _armed(engine, schema)
    with Session(bind=check) as session:
        after = PostgresAvailabilityRuleRepository(session).list_by_user(_CLINICIAN)
    check.close()
    assert len(after) == 1
    assert after[0].params["n"] in {"one", "two"}
