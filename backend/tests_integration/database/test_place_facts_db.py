# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Real-Postgres tests for the place facts the availability engine judges with.

The engine tests prove the judgement over the in-memory repository; these
prove the read: a clinician's own services and where each is offered, and
the practice's archived offices, under the clinician's own armed session.

Run: ``make test-integration``.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from app.db import _current_tenant_schema, arm_current_user_id, set_tenant_schema
from app.practice_locations.model import PracticeLocation
from app.practice_locations.postgres import PostgresPracticeLocationRepository
from app.repositories.postgres.appointment_type import PostgresAppointmentTypeRepository
from app.repositories.postgres.availability_rule import PostgresAvailabilityRuleRepository
from app.scheduling_engine.models.appointment_type import AppointmentType
from app.scheduling_engine.models.slot_place import PlaceFacts
from sqlalchemy import text
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.scheduling_engine.models.appointment_type import WhereOffered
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

    schema = f"practice_test_place_facts_{uuid.uuid4().hex[:8]}"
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


def _as_clinician(session: Session) -> str:
    session.commit()
    user_id = str(uuid.uuid4())
    arm_current_user_id(session, user_id)
    return user_id


def _service(session: Session, user_id: str, name: str, where: WhereOffered) -> str:
    created = PostgresAppointmentTypeRepository(session).create(
        AppointmentType(
            id=str(uuid.uuid4()),
            user_id=user_id,
            name=name,
            where_offered=where,
            created_at=_NOW,
            updated_at=_NOW,
        )
    )
    return created.id


def _office(session: Session, name: str, position: int, *, archived: bool) -> str:
    saved = PostgresPracticeLocationRepository(session).save(
        PracticeLocation(
            id=str(uuid.uuid4()),
            name=name,
            position=position,
            created_at=_NOW,
            updated_at=_NOW,
            archived_at=_NOW if archived else None,
        )
    )
    return saved.id


def test_place_facts_read_the_clinicians_services_and_the_archived_offices(
    session: Session,
) -> None:
    colleague = _as_clinician(session)
    _service(session, colleague, "Colleague's intake", "in_person")
    session.commit()

    me = _as_clinician(session)
    in_person = _service(session, me, "Intake", "in_person")
    video = _service(session, me, "Check-in", "video")
    either = _service(session, me, "Session", "either")
    _office(session, "Main", 1, archived=False)
    closed = _office(session, "Old office", 2, archived=True)
    session.commit()
    arm_current_user_id(session, me)

    facts = PostgresAvailabilityRuleRepository(session).place_facts(me)

    assert facts == PlaceFacts(
        where_offered={in_person: "in_person", video: "video", either: "either"},
        closed_location_ids=frozenset({closed}),
    )


def test_a_practice_with_nothing_set_narrows_nothing(session: Session) -> None:
    me = _as_clinician(session)

    assert PostgresAvailabilityRuleRepository(session).place_facts(me) == PlaceFacts()
