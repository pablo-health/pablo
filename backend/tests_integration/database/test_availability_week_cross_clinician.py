# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The owner saves a colleague's week, against a real practice schema with row security on.

``availability_rules`` is visible only to the clinician it belongs to, so the
route runs the colleague's week as the colleague. These cases prove what that
means on real rows: the saved rows are the colleague's, the colleague reads
them, the owner's own week is untouched, and afterwards the request session is
the owner again and sees only the owner's rules. A refused save changes nothing.
The owner's adds and removes of a colleague's time off (``/api/availability/rules``)
are held to the same.

Run: ``make test-integration``.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from app.api_errors import register_exception_handlers
from app.auth.service import (
    TenantContext,
    get_current_user,
    get_tenant_context,
    require_active_subscription,
)
from app.db import arm_current_user_id, request_principal_restored, set_tenant_schema
from app.db.provisioning import create_practice_schema
from app.models import User
from app.practice_locations.model import PracticeLocation
from app.practice_locations.postgres import PostgresPracticeLocationRepository
from app.repositories.postgres.availability_rule import PostgresAvailabilityRuleRepository
from app.routes import availability_week, schedule_owner, scheduling
from app.scheduling_engine.models.availability import AvailabilityRule, RuleType
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests_integration.database.armed_conn import armed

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

_SUFFIX = uuid.uuid4().hex[:8]
_SCHEMA = f"practice_test_week_whose_{_SUFFIX}"
_PRACTICE_ID = f"week-whose-{_SUFFIX}"
_OWNER = str(uuid.uuid4())
_COLLEAGUE = str(uuid.uuid4())
_OWNER_EMAIL = f"owner-{_SUFFIX}@example.test"
_COLLEAGUE_EMAIL = f"colleague-{_SUFFIX}@example.test"
_OFFICE = str(uuid.uuid4())
_NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
_WEEK = "/api/availability/week"
_RULES = "/api/availability/rules"

OWNER = User(
    id=_OWNER,
    email=_OWNER_EMAIL,
    name="Olive Owner",
    created_at=_NOW,
    baa_accepted_at=_NOW,
    baa_version="2024-01-01",
)


@pytest.fixture(scope="module")
def practice(engine: Engine) -> Iterator[Engine]:
    """A practice of two: its owner and a colleague, and one office."""
    create_practice_schema(engine, _SCHEMA)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO platform.practices (id, name, schema_name, owner_email,"
                " owner_user_id, product, status, is_active, created_at)"
                " VALUES (:i, 'Week Test', :s, :e, CAST(:o AS uuid), 'pablo', 'active',"
                " true, now())"
            ),
            {"i": _PRACTICE_ID, "s": _SCHEMA, "e": _OWNER_EMAIL, "o": _OWNER},
        )
        for user_id, email, name in (
            (_OWNER, _OWNER_EMAIL, "Olive Owner"),
            (_COLLEAGUE, _COLLEAGUE_EMAIL, "Avery Colleague"),
        ):
            conn.execute(
                text(
                    "INSERT INTO platform.users (id, email, name, created_at, status,"
                    " is_platform_admin, chat_quality_review_opt_in,"
                    " session_notes_quality_review_opt_in, inbox_quality_review_opt_in)"
                    " VALUES (CAST(:i AS uuid), :e, :n, now(), 'approved', false,"
                    " false, false, false)"
                ),
                {"i": user_id, "e": email, "n": name},
            )
            conn.execute(
                text(
                    "INSERT INTO platform.email_tenant_mappings"
                    " (email, tenant_id, practice_id, created_at) VALUES (:e, 't', :p, now())"
                ),
                {"e": email, "p": _PRACTICE_ID},
            )
    seed = armed(engine, _SCHEMA, _OWNER)
    with Session(bind=seed) as session:
        PostgresPracticeLocationRepository(session).save(
            PracticeLocation(
                id=_OFFICE, name="Westside", position=1, created_at=_NOW, updated_at=_NOW
            )
        )
        session.commit()
    seed.close()
    yield engine
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM platform.email_tenant_mappings WHERE practice_id = :p"),
            {"p": _PRACTICE_ID},
        )
        conn.execute(
            text("DELETE FROM platform.companion_practice_slugs WHERE practice_id = :p"),
            {"p": _PRACTICE_ID},
        )
        conn.execute(text("DELETE FROM platform.practices WHERE id = :p"), {"p": _PRACTICE_ID})
        conn.execute(
            text("DELETE FROM platform.users WHERE id = ANY(CAST(:ids AS uuid[]))"),
            {"ids": [_OWNER, _COLLEAGUE]},
        )
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{_SCHEMA}" CASCADE'))


def _hours(user_id: str, day: int, start: str, end: str) -> AvailabilityRule:
    return AvailabilityRule(
        id=str(uuid.uuid4()),
        user_id=user_id,
        rule_type=RuleType.WORKING_HOURS,
        enforcement="hard",
        params={"day_of_week": day, "start": start, "end": end, "place": "video"},
        created_at=_NOW,
        updated_at=_NOW,
    )


def _read_as(engine: Engine, user_id: str) -> list[tuple[str, int, str, str]]:
    """Every rule *user_id* can see on their own connection: (owner, day, start, end).

    A bare connection, not a ``Session``: a session's ``after_begin`` listener
    would re-arm the principal the owner's request left in this thread's context.
    """
    conn = armed(engine, _SCHEMA, user_id)
    rows = conn.execute(
        text("SELECT user_id, params FROM availability_rules ORDER BY params->>'start'")
    ).all()
    conn.close()
    return [
        (str(owner), params["day_of_week"], params["start"], params["end"])
        for owner, params in rows
    ]


@pytest.fixture
def weeks(practice: Engine) -> Iterator[Engine]:
    """The owner works Tuesday 8-10 and the colleague Monday 10-11; cleared afterwards."""
    for user_id, rule in (
        (_OWNER, _hours(_OWNER, 1, "08:00", "10:00")),
        (_COLLEAGUE, _hours(_COLLEAGUE, 0, "10:00", "11:00")),
    ):
        conn = armed(practice, _SCHEMA, user_id)
        with Session(bind=conn) as session:
            PostgresAvailabilityRuleRepository(session).create(rule)
            session.commit()
        conn.close()
    yield practice
    for user_id in (_OWNER, _COLLEAGUE):
        conn = armed(practice, _SCHEMA, user_id)
        conn.execute(text("DELETE FROM availability_rules"))
        conn.commit()
        conn.close()


@pytest.fixture
def owner_request(weeks: Engine) -> Iterator[tuple[TestClient, Session]]:
    """The owner's request: their session, armed as the middleware arms it, and the route."""
    with request_principal_restored():
        yield from _owner_request(weeks)


def _owner_request(weeks: Engine) -> Iterator[tuple[TestClient, Session]]:
    session = Session(weeks)
    set_tenant_schema(session, _SCHEMA)
    arm_current_user_id(session, _OWNER)

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(availability_week.router)
    app.include_router(scheduling.router)
    app.dependency_overrides[get_current_user] = lambda: OWNER
    app.dependency_overrides[require_active_subscription] = lambda: OWNER
    app.dependency_overrides[get_tenant_context] = lambda: TenantContext(
        user_id=_OWNER, practice_id=_PRACTICE_ID, practice_schema=_SCHEMA
    )
    with (
        patch("app.auth.service._resolve_practice", return_value=(_PRACTICE_ID, _SCHEMA)),
        patch("app.db.get_db_session", return_value=session),
        patch.object(availability_week, "get_db_session", return_value=session),
        patch.object(schedule_owner, "get_db_session", return_value=session),
        patch.object(scheduling, "get_db_session", return_value=session),
    ):
        try:
            yield TestClient(app, raise_server_exceptions=False), session
        finally:
            session.rollback()
            session.close()


def _monday(start: str, end: str) -> dict[str, Any]:
    return {
        "day_of_week": 0,
        "start": start,
        "end": end,
        "place": "office",
        "location_id": _OFFICE,
    }


def _put_colleague(client: TestClient, blocks: list[dict[str, Any]]) -> Any:
    return client.put(
        f"{_WEEK}?user_id={_COLLEAGUE}", json={"repeats": "every_week", "blocks": blocks}
    )


def test_the_owner_saves_a_colleagues_week_as_the_colleague(
    weeks: Engine, owner_request: tuple[TestClient, Session]
) -> None:
    client, session = owner_request
    saved = _put_colleague(client, [_monday("09:00", "12:00")])
    assert saved.status_code == 200, saved.text
    assert [(b["start"], b["end"]) for b in saved.json()["blocks"]] == [("09:00", "12:00")]
    read = client.get(f"{_WEEK}?user_id={_COLLEAGUE}")
    assert read.status_code == 200, read.text
    assert read.json() == saved.json()

    # Afterwards the request session is the owner's again, and sees only the owner's rules.
    assert (
        session.execute(text("SELECT current_setting('app.current_user_id', true)")).scalar()
        == _OWNER
    )
    assert [
        str(row)
        for row in session.execute(text("SELECT user_id FROM availability_rules")).scalars()
    ] == [_OWNER]
    session.commit()

    assert _read_as(weeks, _COLLEAGUE) == [(_COLLEAGUE, 0, "09:00", "12:00")]
    assert _read_as(weeks, _OWNER) == [(_OWNER, 1, "08:00", "10:00")]


def test_a_refused_save_leaves_the_colleagues_week_as_it_was(
    weeks: Engine, owner_request: tuple[TestClient, Session]
) -> None:
    client, session = owner_request
    video = {"day_of_week": 0, "start": "11:00", "end": "13:00", "place": "video"}
    refused = _put_colleague(client, [_monday("09:00", "12:00"), video])
    assert refused.status_code == 409, refused.text
    assert (
        session.execute(text("SELECT current_setting('app.current_user_id', true)")).scalar()
        == _OWNER
    )
    session.commit()

    assert _read_as(weeks, _COLLEAGUE) == [(_COLLEAGUE, 0, "10:00", "11:00")]
    assert _read_as(weeks, _OWNER) == [(_OWNER, 1, "08:00", "10:00")]


def _rule_types_as(engine: Engine, user_id: str) -> list[tuple[str, str]]:
    """Every rule *user_id* can see on their own connection: (owner, rule type)."""
    conn = armed(engine, _SCHEMA, user_id)
    rows = conn.execute(text("SELECT user_id, rule_type FROM availability_rules")).all()
    conn.close()
    return sorted((str(owner), rule_type) for owner, rule_type in rows)


def _principal_is_the_owners(session: Session) -> None:
    assert (
        session.execute(text("SELECT current_setting('app.current_user_id', true)")).scalar()
        == _OWNER
    )
    assert [
        str(row)
        for row in session.execute(text("SELECT user_id FROM availability_rules")).scalars()
    ] == [_OWNER]


def test_the_owner_adds_and_removes_a_colleagues_time_off_as_the_colleague(
    weeks: Engine, owner_request: tuple[TestClient, Session]
) -> None:
    client, session = owner_request
    added = client.post(
        f"{_RULES}?user_id={_COLLEAGUE}",
        json={"rule_type": "block_specific_dates", "params": {"dates": ["2027-03-01"]}},
    )
    assert added.status_code == 201, added.text
    assert added.json()["user_id"] == _COLLEAGUE
    listed = client.get(f"{_RULES}?user_id={_COLLEAGUE}")
    assert listed.status_code == 200, listed.text
    assert [rule["id"] for rule in listed.json()["data"]] == [added.json()["id"]]
    _principal_is_the_owners(session)
    session.commit()

    assert _rule_types_as(weeks, _COLLEAGUE) == [
        (_COLLEAGUE, "block_specific_dates"),
        (_COLLEAGUE, "working_hours"),
    ]
    assert _rule_types_as(weeks, _OWNER) == [(_OWNER, "working_hours")]

    removed = client.delete(f"{_RULES}/{added.json()['id']}?user_id={_COLLEAGUE}")
    assert removed.status_code == 204, removed.text
    _principal_is_the_owners(session)
    session.commit()

    assert _rule_types_as(weeks, _COLLEAGUE) == [(_COLLEAGUE, "working_hours")]
    assert _rule_types_as(weeks, _OWNER) == [(_OWNER, "working_hours")]
