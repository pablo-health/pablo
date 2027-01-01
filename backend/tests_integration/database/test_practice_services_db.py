# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The owner sets who offers a service, against a real practice schema with row security on.

Each clinician's services and rules are visible only to them, so the routes
read and write each copy as its clinician. These cases prove it on real rows:
what the colleague then sees under their own connection, that a booked visit
keeps its label, that a refused write changes nobody's copy, and that the
request session is the owner's again afterwards.

Run: ``make test-integration``.
"""

from __future__ import annotations

import contextlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from app.api_errors import NotFoundError, register_exception_handlers
from app.auth.service import (
    TenantContext,
    get_current_user,
    get_tenant_context,
    require_active_subscription,
)
from app.db import arm_current_user_id, request_principal_restored, set_tenant_schema
from app.repositories.postgres.appointment_type import PostgresAppointmentTypeRepository
from app.repositories.postgres.availability_rule import PostgresAvailabilityRuleRepository
from app.routes import practice_services, scheduling
from app.routes._appointment_type import apply_appointment_type
from app.routes.appointment_types import list_appointment_types
from app.scheduling_engine.models.availability import AvailabilityRule, RuleType
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests_integration.database.armed_conn import armed
from tests_integration.database.test_availability_week_cross_clinician import (  # noqa: F401
    _COLLEAGUE,
    _NOW,
    _OWNER,
    _PRACTICE_ID,
    _SCHEMA,
    OWNER,
    practice,
    pytestmark,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Engine

_SERVICES = "/api/practice/services"
_WHO = f"{_SERVICES}/clinicians?name=Intake&minutes=60"


def _as(engine: Engine, user_id: str, sql: str, **params: Any) -> list[Any]:
    """Run *sql* on *user_id*'s own connection, committed; the rows it returns, if any."""
    conn = armed(engine, _SCHEMA, user_id)
    result = conn.execute(text(sql), params)
    rows = list(result.all()) if result.returns_rows else []
    conn.commit()
    conn.close()
    return rows


def _add_type(engine: Engine, user_id: str, name: str) -> str:
    type_id = str(uuid.uuid4())
    _as(
        engine,
        user_id,
        "INSERT INTO appointment_types (id, user_id, name, duration_minutes, default_fee_cents,"
        " audience, earliest_offer_business_days, horizon, horizon_unit, self_bookable,"
        " offerable, where_offered, created_at, updated_at) VALUES (CAST(:t AS uuid),"
        " CAST(:u AS uuid), :n, 60, 15000, 'new', 0, 21, 'days', false, true, 'video',"
        " now(), now())",
        t=type_id,
        u=user_id,
        n=name,
    )
    return type_id


def _scoped(user_id: str, type_id: str, rule_type: RuleType, params: dict[str, Any]) -> None:
    conn = armed(_ENGINE[0], _SCHEMA, user_id)
    with Session(bind=conn) as session:
        PostgresAvailabilityRuleRepository(session).create(
            AvailabilityRule(
                id=str(uuid.uuid4()),
                user_id=user_id,
                rule_type=rule_type,
                enforcement="hard",
                params=params,
                appointment_type_id=type_id,
                created_at=_NOW,
                updated_at=_NOW,
            )
        )
        session.commit()
    conn.close()


_ENGINE: list[Engine] = []


@pytest.fixture
def intake(practice: Engine) -> Iterator[dict[str, str]]:  # noqa: F811 — the imported fixture
    """Both offer Intake (Tuesday 9-12 for each); the owner caps theirs; the colleague has a visit.

    The colleague also has Couples, a name the owner's Intake cannot be renamed to.
    """
    _ENGINE[:] = [practice]
    ids = {user_id: _add_type(practice, user_id, "Intake") for user_id in (_OWNER, _COLLEAGUE)}
    _add_type(practice, _COLLEAGUE, "Couples")
    tuesday = {"day_of_week": 1, "start": "09:00", "end": "12:00"}
    for user_id, type_id in ids.items():
        _scoped(user_id, type_id, RuleType.WORKING_HOURS, tuesday)
    _scoped(_OWNER, ids[_OWNER], RuleType.MAX_PER_WEEK, {"max": 3})
    patient = str(uuid.uuid4())
    _as(
        practice,
        _COLLEAGUE,
        "INSERT INTO patients (id, first_name, last_name, first_name_lower, last_name_lower,"
        " status, session_count, created_at, updated_at) VALUES (CAST(:p AS uuid), 'Test',"
        " 'Client', 'test', 'client', 'active', 0, now(), now());"
        " INSERT INTO patient_clinicians (patient_id, user_id, granted_by)"
        " VALUES (CAST(:p AS uuid), :u, :u);"
        " INSERT INTO appointments (id, user_id, patient_id, title, start_at, end_at,"
        " duration_minutes, status, session_type, is_exception, reminder_24h_sent,"
        " reminder_1h_sent, appointment_type_id, created_at) VALUES (CAST(:a AS uuid),"
        " CAST(:u AS uuid), CAST(:p AS uuid), 'Intake', :s, :s + interval '60 minutes', 60,"
        " 'confirmed', 'Intake', false, false, false, CAST(:t AS uuid), now())",
        p=patient,
        u=_COLLEAGUE,
        a=str(uuid.uuid4()),
        s=datetime.now(UTC) + timedelta(days=3),
        t=ids[_COLLEAGUE],
    )
    yield ids
    for user_id in (_OWNER, _COLLEAGUE):
        _as(
            practice,
            user_id,
            "DELETE FROM appointments; DELETE FROM patient_clinicians;"
            " DELETE FROM availability_rules; DELETE FROM appointment_types",
        )
    _as(practice, _COLLEAGUE, "DELETE FROM patients")


@pytest.fixture
def owner_request(intake: dict[str, str]) -> Iterator[tuple[TestClient, Session]]:
    """The owner's request: their session, armed as the middleware arms it, and the routes."""
    with request_principal_restored():
        session = Session(_ENGINE[0])
        set_tenant_schema(session, _SCHEMA)
        arm_current_user_id(session, _OWNER)
        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(practice_services.router)
        app.dependency_overrides[get_current_user] = lambda: OWNER
        app.dependency_overrides[require_active_subscription] = lambda: OWNER
        app.dependency_overrides[get_tenant_context] = lambda: TenantContext(
            user_id=_OWNER, practice_id=_PRACTICE_ID, practice_schema=_SCHEMA
        )
        with (
            patch("app.auth.service._resolve_practice", return_value=(_PRACTICE_ID, _SCHEMA)),
            patch("app.db.get_db_session", return_value=session),
            patch.object(practice_services, "get_db_session", return_value=session),
            patch.object(scheduling, "get_db_session", return_value=session),
        ):
            try:
                yield TestClient(app, raise_server_exceptions=False), session
            finally:
                session.rollback()
                session.close()


def _types_of(user_id: str) -> list[tuple[str, str, int]]:
    """(owner, name, fee) of every type *user_id* sees on their own connection."""
    rows = _as(
        _ENGINE[0], user_id, "SELECT user_id, name, default_fee_cents FROM appointment_types"
    )
    return sorted((str(u), n, f) for u, n, f in rows)


def _scoped_rules_of(user_id: str) -> list[tuple[str, str]]:
    rows = _as(
        _ENGINE[0],
        user_id,
        "SELECT rule_type, appointment_type_id FROM availability_rules"
        " WHERE appointment_type_id IS NOT NULL",
    )
    return sorted((str(r), str(t)) for r, t in rows)


@contextlib.contextmanager
def _colleague_reads() -> Iterator[PostgresAppointmentTypeRepository]:
    """The colleague's own request session, as their Services page and bookings read it."""
    with request_principal_restored():
        session = Session(_ENGINE[0])
        set_tenant_schema(session, _SCHEMA)
        arm_current_user_id(session, _COLLEAGUE)
        try:
            yield PostgresAppointmentTypeRepository(session)
            session.commit()
        finally:
            session.close()


def _colleague_lists() -> list[str]:
    """The names the colleague's own GET /api/appointment-types returns."""
    ctx = TenantContext(user_id=_COLLEAGUE, practice_id=_PRACTICE_ID, practice_schema=_SCHEMA)
    with _colleague_reads() as repo:
        return sorted(t.name for t in list_appointment_types(ctx=ctx, type_repo=repo).data)


def _the_owner_again(session: Session) -> None:
    assert (
        session.execute(text("SELECT current_setting('app.current_user_id', true)")).scalar()
        == _OWNER
    )
    assert {
        str(u) for u in session.execute(text("SELECT user_id FROM appointment_types")).scalars()
    } == {_OWNER}


def test_taking_the_colleague_off_and_on_again(
    intake: dict[str, str], owner_request: tuple[TestClient, Session]
) -> None:
    client, session = owner_request
    listed = client.get(_SERVICES)
    assert listed.status_code == 200, listed.text
    [service] = [s for s in listed.json()["data"] if s["name"] == "Intake"]
    assert service["offered_by"] == [_OWNER, _COLLEAGUE]

    asked = client.put(_WHO, json={"user_ids": [_OWNER]})
    assert asked.status_code == 409, asked.text
    assert asked.json()["error"]["details"]["count"] == 1
    off = client.put(_WHO, json={"user_ids": [_OWNER], "upcoming": "keep"})
    assert off.status_code == 200, off.text
    _the_owner_again(session)
    session.commit()

    assert _types_of(_COLLEAGUE) == [(_COLLEAGUE, "Couples", 15000)]
    assert _scoped_rules_of(_COLLEAGUE) == []
    [(label, type_id)] = _as(
        _ENGINE[0], _COLLEAGUE, "SELECT session_type, appointment_type_id FROM appointments"
    )
    assert (label, type_id) == ("Intake", None)
    # The colleague's own reads: the list does not seed Intake back, and booking it is 404.
    assert _colleague_lists() == ["Couples"]
    with _colleague_reads() as repo, pytest.raises(NotFoundError):
        apply_appointment_type(
            {"appointment_type_id": intake[_COLLEAGUE]}, user_id=_COLLEAGUE, type_repo=repo
        )
    assert _types_of(_COLLEAGUE) == [(_COLLEAGUE, "Couples", 15000)]

    on = client.put(_WHO, json={"user_ids": [_OWNER, _COLLEAGUE]})
    assert on.status_code == 200, on.text
    assert on.json()["when_varies"] is False
    _the_owner_again(session)
    session.commit()

    assert _types_of(_COLLEAGUE) == [
        (_COLLEAGUE, "Couples", 15000),
        (_COLLEAGUE, "Intake", 15000),
    ]
    copy = on.json()["type_ids"][_COLLEAGUE]
    # The week came with the copy; the owner's own weekly cap did not.
    assert _scoped_rules_of(_COLLEAGUE) == [("working_hours", copy)]
    assert (
        _hours_of(_COLLEAGUE, copy) == _hours_of(_OWNER, intake[_OWNER]) == [(1, "09:00", "12:00")]
    )


def _hours_of(user_id: str, type_id: str) -> list[tuple[int, str, str]]:
    """The service's own hours, read on *user_id*'s own connection (a Session would re-arm)."""
    rows = _as(
        _ENGINE[0],
        user_id,
        "SELECT params FROM availability_rules"
        " WHERE rule_type = 'working_hours' AND appointment_type_id = CAST(:t AS uuid)",
        t=type_id,
    )
    return sorted((p["day_of_week"], p["start"], p["end"]) for (p,) in rows)


def test_a_rename_one_clinician_cannot_take_renames_nobody(
    intake: dict[str, str], owner_request: tuple[TestClient, Session]
) -> None:
    client, session = owner_request
    refused = client.patch(f"{_SERVICES}?name=Intake&minutes=60", json={"name": "couples"})
    assert refused.status_code == 409, refused.text
    _the_owner_again(session)
    session.commit()
    assert _types_of(_OWNER) == [(_OWNER, "Intake", 15000)]
    assert _types_of(_COLLEAGUE) == [
        (_COLLEAGUE, "Couples", 15000),
        (_COLLEAGUE, "Intake", 15000),
    ]


def test_one_fee_and_one_week_are_written_to_both_copies(
    intake: dict[str, str], owner_request: tuple[TestClient, Session]
) -> None:
    client, session = owner_request
    fee = client.patch(f"{_SERVICES}?name=Intake&minutes=60", json={"default_fee_cents": 18000})
    assert fee.status_code == 200, fee.text
    week = [{"day_of_week": d, "offered": "any", "ranges": []} for d in range(7)]
    week[0] = {
        "day_of_week": 0,
        "offered": "times",
        "ranges": [{"start": "09:00", "end": "12:00"}],
    }
    week[2] = {**week[0], "day_of_week": 2}
    saved = client.put(f"{_SERVICES}/when?name=Intake&minutes=60", json={"days": week})
    assert saved.status_code == 200, saved.text
    assert saved.json()["when_varies"] is False
    _the_owner_again(session)
    session.commit()

    assert _types_of(_COLLEAGUE)[1] == (_COLLEAGUE, "Intake", 18000)
    assert _types_of(_OWNER) == [(_OWNER, "Intake", 18000)]
    monday_and_wednesday = [(0, "09:00", "12:00"), (2, "09:00", "12:00")]
    assert _hours_of(_OWNER, intake[_OWNER]) == monday_and_wednesday
    assert _hours_of(_COLLEAGUE, intake[_COLLEAGUE]) == monday_and_wednesday


def test_a_deleted_service_stays_deleted_after_the_colleague_reads(
    intake: dict[str, str], owner_request: tuple[TestClient, Session]
) -> None:
    client, session = owner_request
    deleted = client.delete(f"{_SERVICES}?name=Intake&minutes=60&upcoming=keep")
    assert deleted.status_code == 204, deleted.text
    session.commit()

    assert _colleague_lists() == ["Couples"]
    assert _types_of(_COLLEAGUE) == [(_COLLEAGUE, "Couples", 15000)]
