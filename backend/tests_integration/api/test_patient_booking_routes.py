# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A patient booking their own appointment, against a real provisioned tenant.

The routes run as a patient principal, and the two things worth proving about
them cannot be shown against fakes:

**The slot response leaks nothing.** Free slots are computed from the WHOLE
diary — a time is free precisely because no other patient holds it — so the
computation necessarily reads every appointment in the practice. The test seeds
another patient's appointment and asserts that the hour disappears from the
offers AND that nothing about that patient, that appointment, or its owner
appears anywhere in the response body.

**A booking cannot land on a taken slot.** The conflict check runs on the
clinician-armed session; on the patient's own session it would see only the
caller's rows and every hour another patient holds would look free. The test
books directly on top of another patient's appointment and requires a refusal.

Both are the "two principals on one transaction" class that the patient
principal's review found six times. They pass trivially if the route ever
collapses to one session, which is why each is paired with a control asserting
the slot IS offered when nobody holds it.

The principal is synthesized through ``dependency_overrides`` — magic-link
issuance is a separate bead, and the resolver is not what is under test here.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Engine

_DB_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _DB_URL or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason=(
        "PostgreSQL not configured. Set DATABASE_URL and "
        "DATABASE_BACKEND=postgres; testcontainers should set both."
    ),
)

_SUFFIX = uuid.uuid4().hex[:8]
_SCHEMA = f"practice_test_pb_{_SUFFIX}"
_PRACTICE_ID = f"practice-pb-{_SUFFIX}"
_CLINICIAN = str(uuid.uuid4())
_SESSION_TYPE = "Therapy session"


#: The clinician's own timezone, seeded explicitly rather than left to the
#: UserPreferences default. Availability is expressed in this frame — working
#: hours, the calendar date ``get_free_slots`` takes, and therefore every slot
#: boundary — so a test that writes times in UTC is writing them in the wrong
#: frame. Deliberately not UTC: a UTC practice would make the route's timezone
#: handling untestable by making it a no-op.
_TZ_NAME = "America/New_York"
_TZ = ZoneInfo(_TZ_NAME)

#: A round working day, and an hourly alignment rule to go with it, so the
#: bookable lattice is exactly 09:00, 10:00 ... 16:00 local.
#:
#: This matters more than it looks. The engine starts at the working-hours
#: boundary and strides by duration-plus-buffers, so an all-day 00:00-23:59
#: rule with a 50-minute type puts slot starts at local 00:00, 00:50, 01:40 ...
#: — a lattice whose intersection with round hours is unguessable, and which
#: has nothing to do with what the tests mean to assert. Pinning the day and
#: the alignment makes "10:00 is bookable" a fact about the seeded rules
#: instead of an arithmetic coincidence.
_WORK_START_HOUR = 9
_WORK_END_HOUR = 17


#: Far enough out to clear any sane min_notice, close enough to sit inside a
#: 60-day horizon. Monday, so a weekday working-hours rule covers it.
def _target_date() -> date:
    """The local calendar date these tests book on."""
    day = (datetime.now(UTC) + timedelta(days=14)).astimezone(_TZ).date()
    return day + timedelta(days=(7 - day.weekday()) % 7)


def _at(hour: int, minute: int = 0) -> datetime:
    """The UTC instant of a wall-clock time in the clinician's timezone.

    Every time in this module goes through here. Writing ``.replace(hour=10)``
    on a UTC midnight instead means "10:00 UTC", which is 06:00 to the
    clinician whose availability decides whether it is bookable.
    """
    return datetime.combine(_target_date(), time(hour, minute), tzinfo=_TZ).astimezone(UTC)


def _date_param() -> str:
    """The ``date`` query parameter — a LOCAL calendar date, per the engine."""
    return _target_date().isoformat()


@pytest.fixture(scope="module", autouse=True)
def _arming_here_stays_here() -> Iterator[None]:
    """Hand back the request ContextVars as this module found them.

    The seeding helpers below arm the clinician (and a patient) with
    ``arm_current_user_id`` / ``arm_current_patient_id`` in the pytest
    thread, which sets the process's request ContextVars. Those are this
    module's business and must not be the next module's starting principal.
    """
    from app.db import (
        _current_patient_id,
        _current_tenant_schema,
        _current_user_id,
    )

    tokens = [
        (var, var.set(var.get()))
        for var in (_current_user_id, _current_patient_id, _current_tenant_schema)
    ]
    yield
    for var, token in reversed(tokens):
        var.reset(token)


def _seed_owner_timezone(engine: Engine) -> None:
    """Pin the clinician's timezone instead of relying on the model default.

    The route reads it to decide which local day a booking falls on. Leaving it
    implicit means these tests would start passing or failing on a change to an
    unrelated default, and would silently become a UTC-only exercise if that
    default ever moved to UTC.
    """
    from app.models.user import UserPreferences
    from app.repositories.postgres.user import (
        PostgresUserRepository,
    )
    from sqlalchemy.orm import (
        Session as OrmSession,
    )

    with OrmSession(bind=engine) as s:
        PostgresUserRepository(s).save_preferences(_CLINICIAN, UserPreferences(timezone=_TZ_NAME))
        s.commit()


def _seed_working_hours(engine: Engine) -> None:
    """An all-day rule on the target weekday.

    Written through the repository rather than as raw SQL: the rule's shape
    lives in a JSONB ``params`` column, and a hand-written INSERT here would be
    a second, silently-drifting copy of that schema.
    """
    from app.db import (
        arm_current_user_id,
        set_tenant_schema,
    )
    from app.repositories.postgres.availability_rule import (
        PostgresAvailabilityRuleRepository,
    )
    from app.scheduling_engine.models.availability import (
        AvailabilityRule,
        EnforcementLevel,
        RuleType,
    )
    from sqlalchemy.orm import (
        Session as OrmSession,
    )

    now = datetime.now(UTC)
    with OrmSession(bind=engine) as s:
        set_tenant_schema(s, _SCHEMA)
        arm_current_user_id(s, _CLINICIAN)
        repo = PostgresAvailabilityRuleRepository(s)
        for rule_type, params in (
            (
                RuleType.WORKING_HOURS,
                {
                    "day_of_week": _target_date().weekday(),
                    "start": f"{_WORK_START_HOUR:02d}:00",
                    "end": f"{_WORK_END_HOUR:02d}:00",
                },
            ),
            # Without this the stride is the raw duration and slot starts walk
            # off the hour after the first one. With it the lattice is the set
            # of round local hours inside the working day, which is what the
            # tests below assume and now actually get.
            (RuleType.SESSION_DEFAULTS, {"alignment": "hour"}),
        ):
            repo.create(
                AvailabilityRule(
                    id=str(uuid.uuid4()),
                    user_id=_CLINICIAN,
                    rule_type=rule_type.value,
                    enforcement=EnforcementLevel.SOFT.value,
                    params=params,
                    created_at=now,
                    updated_at=now,
                )
            )
        s.commit()


@pytest.fixture(scope="module")
def practice(engine: Engine) -> Iterator[dict[str, Any]]:
    """A provisioned practice with an owner, two patients, hours and a type."""
    from app.db.platform_models import (
        PlatformUserRow,
        PracticeRow,
    )
    from app.db.provisioning import (
        create_practice_schema,
    )
    from sqlalchemy.orm import (
        Session as OrmSession,
    )

    with engine.connect() as conn:
        conn.execute(text("SET search_path = practice, platform, public"))
        conn.commit()
    create_practice_schema(engine, _SCHEMA)

    now = datetime.now(UTC)
    with OrmSession(bind=engine) as s:
        s.add(
            PlatformUserRow(
                id=_CLINICIAN, email=f"{_PRACTICE_ID}@example.test", name="Owner", created_at=now
            )
        )
        s.add(
            PracticeRow(
                id=_PRACTICE_ID,
                name="Booking Test Practice",
                schema_name=_SCHEMA,
                owner_email=f"{_PRACTICE_ID}@example.test",
                # Left empty on purpose. Setting it here by hand was what let
                # every route below pass while the column was never written on
                # any real practice: the suite supplied the one thing the
                # engine did not, and the whole self-booking surface was
                # unreachable in production with nothing failing. The owner is
                # recorded the way a practice actually acquires one, below.
                owner_user_id=None,
                created_at=now,
            )
        )
        s.commit()

    # As the authenticated path does, with the same call — so a change that
    # stops recording the owner takes these tests down rather than leaving them
    # green over a fixture that had already decided the answer.
    from app.db.practice_owner import record_owner_on_sign_in

    assert record_owner_on_sign_in(_PRACTICE_ID, f"{_PRACTICE_ID}@example.test", _CLINICIAN)
    with OrmSession(bind=engine) as s:
        recorded = s.get(PracticeRow, _PRACTICE_ID)
        assert recorded is not None
        assert recorded.owner_user_id == _CLINICIAN

    patient_a, patient_b = str(uuid.uuid4()), str(uuid.uuid4())
    type_id = str(uuid.uuid4())
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN})
        for pid, first in ((patient_a, "Ada"), (patient_b, "Grace")):
            conn.execute(
                text(
                    "INSERT INTO patients (id, first_name, last_name, first_name_lower, "
                    "last_name_lower, status, session_count, created_at, updated_at) "
                    "VALUES (CAST(:p AS uuid), :f, 'Tester', lower(:f), 'tester', 'active', "
                    "0, now(), now())"
                ),
                {"p": pid, "f": first},
            )
            conn.execute(
                text(
                    "INSERT INTO patient_clinicians (patient_id, user_id, granted_by) "
                    "VALUES (CAST(:p AS uuid), :u, :u)"
                ),
                {"p": pid, "u": _CLINICIAN},
            )
        # Horizon 60, the practice's own, so the type's window never narrows
        # the target day; the window tests below narrow it on purpose.
        conn.execute(
            text(
                "INSERT INTO appointment_types (id, user_id, name, duration_minutes, "
                "self_bookable, horizon, created_at, updated_at) "
                "VALUES (CAST(:i AS uuid), CAST(:u AS uuid), :n, 50, true, 60, now(), now())"
            ),
            {"i": type_id, "u": _CLINICIAN, "n": _SESSION_TYPE},
        )
    _seed_owner_timezone(engine)
    _seed_working_hours(engine)

    yield {"schema": _SCHEMA, "a": patient_a, "b": patient_b, "type_id": type_id}

    with engine.begin() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{_SCHEMA}" CASCADE'))
        conn.execute(text("DELETE FROM platform.practices WHERE id = :i"), {"i": _PRACTICE_ID})
        conn.execute(
            text("DELETE FROM platform.users WHERE id = CAST(:i AS uuid)"), {"i": _CLINICIAN}
        )


def _set_policy(engine: Engine, **fields: Any) -> None:
    """Write the practice's scheduling policy, upserting the singleton row."""
    from app.scheduling_engine.services.scheduling_policy import (
        update_policy,
    )
    from sqlalchemy.orm import (
        Session as OrmSession,
    )

    with OrmSession(bind=engine) as s:
        s.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        s.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN})
        update_policy(s, fields)
        s.commit()


def _client(  # type: ignore[no-untyped-def]
    practice: dict[str, Any], patient_id: str, *, stepped_up: bool = True
):
    """A TestClient whose patient principal is the given id.

    ``dependency_overrides`` rather than a real magic link: issuance is its own
    bead, and the resolver is not what these tests are about. What matters is
    that the routes receive a PatientContext of the same shape the real
    resolver produces — including ``auth_strength``, which the write routes
    enforce.
    """
    from app.auth.patient_context import (
        AuthStrength,
        get_patient_context,
    )
    from app.auth.route_access import (
        subscription_exempt,
    )
    from app.main import app

    from tests_integration.api._patient_client import (
        armed_patient_context,
        fresh_context_client,
    )

    strength = AuthStrength.STEPPED_UP if stepped_up else AuthStrength.SINGLE_FACTOR
    app.dependency_overrides[get_patient_context] = lambda: armed_patient_context(
        practice["schema"], patient_id, strength
    )
    app.dependency_overrides[subscription_exempt] = lambda: None
    client = fresh_context_client(app)
    try:
        yield client
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def patient_a_client(practice: dict[str, Any]):  # type: ignore[no-untyped-def]
    yield from _client(practice, practice["a"])


@pytest.fixture
def single_factor_client(practice: dict[str, Any]):  # type: ignore[no-untyped-def]
    """Patient A, holding only what an unredeemed invite link proves."""
    yield from _client(practice, practice["a"], stepped_up=False)


def _seed_appointment(
    engine: Engine, patient_id: str, start: datetime, *, appointment_type_id: str | None = None
) -> str:
    """An appointment on the clinician's diary, booked clinician-side.

    Through the real ``SchedulingService`` rather than an INSERT. ``appointments``
    carries NOT NULL columns whose defaults are Python-side (``is_exception``
    among them), so hand-written SQL needs editing every time one lands — and
    more to the point, a fixture that writes rows the application could not
    produce is testing against a database state that cannot occur.
    """
    from app.db import (
        arm_current_user_id,
        set_tenant_schema,
    )
    from app.repositories.postgres.appointment import (
        PostgresAppointmentRepository,
    )
    from app.scheduling_engine.services.scheduling import (
        SchedulingService,
    )
    from sqlalchemy.orm import (
        Session as OrmSession,
    )

    with OrmSession(bind=engine) as s:
        set_tenant_schema(s, _SCHEMA)
        arm_current_user_id(s, _CLINICIAN)
        created = SchedulingService(PostgresAppointmentRepository(s)).create_appointment(
            _CLINICIAN,
            data={
                "patient_id": patient_id,
                "title": "Booked",
                "start_at": start,
                "end_at": start + timedelta(minutes=50),
                "duration_minutes": 50,
                "session_type": _SESSION_TYPE,
                "appointment_type_id": appointment_type_id,
            },
        )
        s.commit()
    return created.id


def _starts(response: Any) -> set[datetime]:
    """The offered start instants, parsed rather than string-matched."""
    return {
        datetime.fromisoformat(s["start_at"].replace("Z", "+00:00")).astimezone(UTC)
        for s in response.json()["data"]
    }


def _clear_appointments(engine: Engine) -> None:
    """Delete every appointment, as the clinician whose diary they are in.

    Armed here, in the delete's own transaction. Unarmed, row-level security
    lets the DELETE match nothing, silently; this helper once only worked
    because an earlier helper's session-level setting was still riding the
    pooled connection.
    """
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN})
        conn.execute(text("DELETE FROM appointments"))


# ---------------------------------------------------------------------------
# Dark by default
# ---------------------------------------------------------------------------


def test_slots_are_refused_until_the_practice_turns_self_booking_on(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """A practice that has not decided has not agreed.

    403 rather than an empty list: "you may not" and "there is nothing free"
    are different answers and a patient should be able to tell them apart.
    """
    _set_policy(engine, self_book_existing=False)

    response = patient_a_client.get("/api/patient/booking/slots", params={"date": _date_param()})

    assert response.status_code == 403, response.text
    assert response.json()["detail"]["error"]["code"] == "SELF_BOOKING_DISABLED"


def test_booking_is_refused_until_the_practice_turns_self_booking_on(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    _set_policy(engine, self_book_existing=False)
    start = _at(10)

    response = patient_a_client.post(
        "/api/patient/booking",
        json={"start_at": start.isoformat(), "session_type": _SESSION_TYPE},
    )

    assert response.status_code == 403, response.text
    assert response.json()["detail"]["error"]["code"] == "SELF_BOOKING_DISABLED"


def test_a_single_factor_principal_cannot_book(
    engine: Engine, practice: dict[str, Any], single_factor_client: Any
) -> None:
    """An invite link that reached the wrong inbox is one factor in a
    stranger's hands, and booking writes to a real clinician's calendar.

    Checked BEFORE the policy gate, so a practice with self-booking switched on
    is exactly where this matters — a test that only passed while booking was
    disabled would be proving nothing.
    """
    _set_policy(
        engine,
        self_book_existing=True,
        self_book_mode="auto",
        min_notice_hours=1,
        max_horizon_days=60,
    )

    response = single_factor_client.post(
        "/api/patient/booking",
        json={
            "start_at": _at(9).isoformat(),
            "session_type": _SESSION_TYPE,
        },
    )

    assert response.status_code == 403, response.text
    assert response.json()["detail"]["error"]["code"] == "STEP_UP_REQUIRED"


# ---------------------------------------------------------------------------
# The leak test
# ---------------------------------------------------------------------------


def test_a_slot_another_patient_holds_is_absent_and_unmentioned(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """The one that matters. Free slots are computed from the whole diary, so
    the computation reads patient B's appointment; the response must carry no
    trace of it."""
    _set_policy(engine, self_book_existing=True, min_notice_hours=1, max_horizon_days=60)
    _clear_appointments(engine)
    taken = _at(10)

    date = _date_param()
    before = patient_a_client.get("/api/patient/booking/slots", params={"date": date})
    assert before.status_code == 200, before.text
    offered_before = _starts(before)
    # Control: without it, "absent" below would prove nothing — an empty list
    # passes every absence assertion ever written.
    assert taken in offered_before, (
        f"the {taken:%H:%M} slot was never offered even when free — the fixture "
        f"is wrong, not the route. Offered: {sorted(offered_before)[:6]}"
    )

    _seed_appointment(engine, practice["b"], taken)

    after = patient_a_client.get("/api/patient/booking/slots", params={"date": date})
    assert after.status_code == 200, after.text
    body = after.text
    offered_after = _starts(after)

    # The exact instant, not the hour: a 50-minute appointment at 10:00 leaves
    # 10:50 genuinely free, and an hour-prefix match would call that a leak.
    assert taken not in offered_after, (
        f"the {taken:%H:%M} slot another patient holds was offered as free"
    )
    # And nothing about who holds it.
    for leaked in (practice["b"], _CLINICIAN, "Grace", "Booked", "confirmed", "patient_id"):
        assert leaked not in body, f"slot response leaked {leaked!r}: {body[:400]}"


def test_the_slot_response_carries_only_times(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """Field-level, not just substring: the shape itself must be three keys."""
    _set_policy(engine, self_book_existing=True, min_notice_hours=1, max_horizon_days=60)
    _clear_appointments(engine)

    response = patient_a_client.get("/api/patient/booking/slots", params={"date": _date_param()})

    assert response.status_code == 200, response.text
    slots = response.json()["data"]
    assert slots, "no slots offered — the fixture's working hours are wrong"
    for slot in slots:
        assert set(slot) == {"start_at", "end_at", "duration_minutes"}, slot


# ---------------------------------------------------------------------------
# Booking
# ---------------------------------------------------------------------------


def test_a_booking_lands_pending_in_request_mode(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """``request`` is the default: the practice sees a request, not a fait
    accompli."""
    _set_policy(
        engine,
        self_book_existing=True,
        self_book_mode="request",
        min_notice_hours=1,
        max_horizon_days=60,
    )
    _clear_appointments(engine)
    start = _at(11)

    response = patient_a_client.post(
        "/api/patient/booking",
        json={"start_at": start.isoformat(), "session_type": _SESSION_TYPE},
    )

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "pending"


def test_auto_mode_books_it_outright(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    _set_policy(
        engine,
        self_book_existing=True,
        self_book_mode="auto",
        min_notice_hours=1,
        max_horizon_days=60,
    )
    _clear_appointments(engine)
    start = _at(12)

    response = patient_a_client.post(
        "/api/patient/booking",
        json={"start_at": start.isoformat(), "session_type": _SESSION_TYPE},
    )

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "confirmed"


def test_a_type_with_the_longest_allowed_name_can_be_booked(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """A type name may be 100 characters, and the appointment keeps it whole."""
    _open_policy(engine)
    _clear_appointments(engine)
    long_name = ("Initial consultation for couples " * 4)[:100]
    long_type = str(uuid.uuid4())
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN})
        conn.execute(
            text(
                "INSERT INTO appointment_types (id, user_id, name, duration_minutes, "
                "self_bookable, horizon, created_at, updated_at) "
                "VALUES (CAST(:i AS uuid), CAST(:u AS uuid), :n, 50, true, 60, now(), now())"
            ),
            {"i": long_type, "u": _CLINICIAN, "n": long_name},
        )

    try:
        response = patient_a_client.post(
            "/api/patient/booking",
            json={"start_at": _at(13).isoformat(), "session_type": long_name},
        )

        assert response.status_code == 201, response.text
        assert response.json()["session_type"] == long_name
    finally:
        _clear_appointments(engine)
        with engine.begin() as conn:
            conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
            # Armed, or row-level security lets the DELETE match nothing.
            conn.execute(
                text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN}
            )
            conn.execute(
                text("DELETE FROM appointment_types WHERE id = CAST(:i AS uuid)"),
                {"i": long_type},
            )


def test_a_booking_cannot_land_on_another_patients_appointment(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """The double-booking test. Under the patient GUC the conflict check would
    see none of patient B's rows and this would succeed."""
    _set_policy(
        engine,
        self_book_existing=True,
        self_book_mode="auto",
        min_notice_hours=1,
        max_horizon_days=60,
    )
    _clear_appointments(engine)
    taken = _at(13)
    _seed_appointment(engine, practice["b"], taken)

    response = patient_a_client.post(
        "/api/patient/booking",
        json={"start_at": taken.isoformat(), "session_type": _SESSION_TYPE},
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["error"]["code"] == "SLOT_TAKEN"
    # And it says nothing about who holds it.
    assert practice["b"] not in response.text


def test_a_time_the_engine_would_never_offer_is_refused(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """The one the other tests could not catch.

    Every booking test above books a slot the listing endpoint offered, so all
    of them pass whether or not the route enforces anything: the listing already
    applied the rules. This posts a time the engine would never return — 03:00,
    far outside the seeded working hours — and requires a refusal.

    Without the availability engine wired into ``SchedulingService`` the only
    check on a booking is a raw overlap test, so 03:00 is free and this returns
    201. Every rule type at both enforcement levels is bypassed the same way:
    working hours, blocked days, blocked date ranges, per-day caps, buffers.
    """
    _set_policy(
        engine,
        self_book_existing=True,
        self_book_mode="auto",
        min_notice_hours=1,
        max_horizon_days=60,
    )
    _clear_appointments(engine)
    # 03:00 sits inside the 00:00-23:59 all-day rule the fixture seeds, so this
    # would pass a naive "is it within working hours" check — what refuses it is
    # that the engine does not offer 03:00 as a slot boundary for this duration.
    outside = _at(3, 7)

    response = patient_a_client.post(
        "/api/patient/booking",
        json={"start_at": outside.isoformat(), "session_type": _SESSION_TYPE},
    )

    assert response.status_code == 409, (
        f"a time the engine never offered was booked anyway: {response.text}"
    )
    assert response.json()["detail"]["error"]["code"] == "SLOT_TAKEN"


def test_a_blocked_day_cannot_be_booked(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """A hard ``block_day_of_week`` must refuse, not merely fail to offer.

    The clinician has said "not that day". A patient posting a time on it
    directly has to hit the same wall the listing does — this is the rule most
    likely to be tested by someone who read the slots endpoint and then guessed
    a time.
    """
    from app.db import arm_current_user_id, set_tenant_schema
    from app.repositories.postgres.availability_rule import (
        PostgresAvailabilityRuleRepository,
    )
    from app.scheduling_engine.models.availability import (
        AvailabilityRule,
        EnforcementLevel,
        RuleType,
    )
    from sqlalchemy.orm import Session as OrmSession

    _set_policy(
        engine,
        self_book_existing=True,
        self_book_mode="auto",
        min_notice_hours=1,
        max_horizon_days=60,
    )
    _clear_appointments(engine)

    blocked_rule_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    with OrmSession(bind=engine) as s:
        set_tenant_schema(s, _SCHEMA)
        arm_current_user_id(s, _CLINICIAN)
        PostgresAvailabilityRuleRepository(s).create(
            AvailabilityRule(
                id=blocked_rule_id,
                user_id=_CLINICIAN,
                rule_type=RuleType.BLOCK_DAY_OF_WEEK.value,
                enforcement=EnforcementLevel.HARD.value,
                params={"day_of_week": _target_date().weekday()},
                created_at=now,
                updated_at=now,
            )
        )
        s.commit()

    try:
        response = patient_a_client.post(
            "/api/patient/booking",
            json={
                "start_at": _at(11).isoformat(),
                "session_type": _SESSION_TYPE,
            },
        )
        assert response.status_code == 409, (
            f"a day the clinician blocked was booked anyway: {response.text}"
        )
    finally:
        with OrmSession(bind=engine) as s:
            set_tenant_schema(s, _SCHEMA)
            arm_current_user_id(s, _CLINICIAN)
            PostgresAvailabilityRuleRepository(s).delete(blocked_rule_id, _CLINICIAN)
            s.commit()


def test_a_type_nobody_opted_in_is_not_bookable(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """Allow-list, not deny-list: turning the master switch on opens nothing by
    itself."""
    _set_policy(engine, self_book_existing=True, min_notice_hours=1, max_horizon_days=60)
    _clear_appointments(engine)

    response = patient_a_client.post(
        "/api/patient/booking",
        json={
            "start_at": _at(14).isoformat(),
            "session_type": "Internal admin block",
        },
    )

    assert response.status_code == 403, response.text
    assert response.json()["detail"]["error"]["code"] == "TYPE_NOT_BOOKABLE"


def test_a_time_inside_the_notice_window_is_refused(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    _set_policy(engine, self_book_existing=True, min_notice_hours=48, max_horizon_days=60)
    _clear_appointments(engine)

    response = patient_a_client.post(
        "/api/patient/booking",
        json={
            "start_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
            "session_type": _SESSION_TYPE,
        },
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["error"]["code"] == "INSIDE_NOTICE_WINDOW"


def test_a_date_beyond_the_horizon_is_refused(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    _set_policy(engine, self_book_existing=True, min_notice_hours=1, max_horizon_days=7)
    _clear_appointments(engine)

    response = patient_a_client.post(
        "/api/patient/booking",
        json={
            "start_at": (datetime.now(UTC) + timedelta(days=90)).isoformat(),
            "session_type": _SESSION_TYPE,
        },
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["error"]["code"] == "OUTSIDE_HORIZON"


# ---------------------------------------------------------------------------
# The type's booking window: the stricter of the type's and the practice's
# ---------------------------------------------------------------------------


@pytest.fixture
def narrowed_type(engine: Engine, practice: dict[str, Any]) -> Iterator[Any]:
    """Set the session type's window for one test, and put it back after."""

    def narrow(
        *, horizon: int = 60, min_notice_hours: int | None = None, self_bookable: bool = True
    ) -> None:
        with engine.begin() as conn:
            conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
            # Armed, or row-level security lets the UPDATE match nothing.
            conn.execute(
                text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN}
            )
            conn.execute(
                text(
                    "UPDATE appointment_types SET horizon = :h, min_notice_hours = :n, "
                    "self_bookable = :b WHERE id = CAST(:i AS uuid)"
                ),
                {"h": horizon, "n": min_notice_hours, "b": self_bookable, "i": practice["type_id"]},
            )

    yield narrow
    narrow()


def _days_to_target() -> int:
    return (_at(10) - datetime.now(UTC)).days


def _book_at(client: Any, start: datetime) -> Any:
    return client.post(
        "/api/patient/booking",
        json={"start_at": start.isoformat(), "session_type": _SESSION_TYPE},
    )


def test_a_booking_past_the_types_horizon_is_refused(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any, narrowed_type: Any
) -> None:
    """The practice takes 60 days; the type only 10, and the stricter holds."""
    _open_policy(engine)
    _clear_appointments(engine)
    assert _days_to_target() > 10
    narrowed_type(horizon=10)

    response = _book_at(patient_a_client, _at(10))

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["error"]["code"] == "OUTSIDE_HORIZON"


def test_a_booking_inside_the_types_horizon_books(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any, narrowed_type: Any
) -> None:
    _open_policy(engine)
    _clear_appointments(engine)
    narrowed_type(horizon=_days_to_target() + 2)

    assert _book_at(patient_a_client, _at(10)).status_code == 201


def test_a_booking_inside_the_types_notice_is_refused(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any, narrowed_type: Any
) -> None:
    """The practice asks 1 hour; the type more than the time to the target."""
    _open_policy(engine)
    _clear_appointments(engine)
    narrowed_type(min_notice_hours=24 * (_days_to_target() + 2))

    response = _book_at(patient_a_client, _at(10))

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["error"]["code"] == "INSIDE_NOTICE_WINDOW"


def test_a_reschedule_past_the_booked_types_horizon_is_refused(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any, narrowed_type: Any
) -> None:
    """The window narrowed after the booking: the NEW time answers to it."""
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(
        engine, practice["a"], _at(10), appointment_type_id=practice["type_id"]
    )
    narrowed_type(horizon=10)

    response = patient_a_client.post(
        f"/api/patient/booking/{appointment_id}/reschedule",
        json={"start_at": _at(14).isoformat()},
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["error"]["code"] == "OUTSIDE_HORIZON"
    assert _status_of(engine, appointment_id) == "confirmed"


def test_a_reschedule_of_an_untyped_appointment_answers_to_the_practice(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any, narrowed_type: Any
) -> None:
    """No type on the booking (or a deleted one): the practice's window alone."""
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))
    narrowed_type(horizon=10)

    response = patient_a_client.post(
        f"/api/patient/booking/{appointment_id}/reschedule",
        json={"start_at": _at(14).isoformat()},
    )

    assert response.status_code == 200, response.text


def test_slots_for_a_type_stop_at_its_horizon_and_without_one_at_the_practices(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any, narrowed_type: Any
) -> None:
    _open_policy(engine)
    _clear_appointments(engine)
    narrowed_type(horizon=10)

    typed = patient_a_client.get(
        "/api/patient/booking/slots",
        params={"date": _date_param(), "session_type": _SESSION_TYPE},
    )
    untyped = patient_a_client.get("/api/patient/booking/slots", params={"date": _date_param()})

    assert typed.status_code == 200, typed.text
    assert _starts(typed) == set()
    assert typed.json()["max_horizon_days"] == 10
    assert _at(10) in _starts(untyped)
    assert untyped.json()["max_horizon_days"] == 60


def test_reschedule_slots_use_the_appointments_own_type_even_when_not_self_bookable(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any, narrowed_type: Any
) -> None:
    """The listing a reschedule picks from and the reschedule itself apply one window."""
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(
        engine, practice["a"], _at(10), appointment_type_id=practice["type_id"]
    )
    narrowed_type(horizon=10, self_bookable=False)

    listed = patient_a_client.get(
        "/api/patient/booking/slots",
        params={"date": _date_param(), "appointment_id": appointment_id},
    )
    moved = patient_a_client.post(
        f"/api/patient/booking/{appointment_id}/reschedule",
        json={"start_at": _at(14).isoformat()},
    )

    assert listed.status_code == 200, listed.text
    assert _starts(listed) == set()
    assert listed.json()["max_horizon_days"] == 10
    assert moved.status_code == 409, moved.text
    assert moved.json()["detail"]["error"]["code"] == "OUTSIDE_HORIZON"


def test_reschedule_slots_for_a_strangers_appointment_are_404(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    _open_policy(engine)
    _clear_appointments(engine)
    theirs = _seed_appointment(engine, practice["b"], _at(10))

    response = patient_a_client.get(
        "/api/patient/booking/slots", params={"date": _date_param(), "appointment_id": theirs}
    )

    assert response.status_code == 404, response.text
    assert response.json()["detail"]["error"]["code"] == "NOT_FOUND"


def test_slots_for_a_type_and_an_appointment_at_once_are_a_400(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))

    response = patient_a_client.get(
        "/api/patient/booking/slots",
        params={
            "date": _date_param(),
            "appointment_id": appointment_id,
            "session_type": _SESSION_TYPE,
        },
    )

    assert response.status_code == 400, response.text


def test_slots_for_an_unknown_type_are_a_400(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    _open_policy(engine)

    response = patient_a_client.get(
        "/api/patient/booking/slots",
        params={"date": _date_param(), "session_type": "No such type"},
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"]["error"]["code"] == "TYPE_NOT_BOOKABLE"


def test_the_options_document_carries_each_types_effective_window(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any, narrowed_type: Any
) -> None:
    _set_policy(engine, self_book_existing=True, min_notice_hours=36, max_horizon_days=45)
    narrowed_type(horizon=10, min_notice_hours=12)

    [entry] = patient_a_client.get("/api/patient/booking/options").json()["session_types"]

    assert entry == {
        "name": _SESSION_TYPE,
        "duration_minutes": 50,
        "min_notice_hours": 36,
        "max_horizon_days": 10,
    }


# ---------------------------------------------------------------------------
# IDOR
# ---------------------------------------------------------------------------


def test_a_smuggled_patient_id_books_for_the_caller(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """The request model has no ``patient_id`` field, so an extra key is
    ignored rather than honoured — asserted, because "the model does not
    declare it" is a property that a future ``model_config`` change could
    quietly reverse."""
    _set_policy(
        engine,
        self_book_existing=True,
        self_book_mode="auto",
        min_notice_hours=1,
        max_horizon_days=60,
    )
    _clear_appointments(engine)
    start = _at(15)

    response = patient_a_client.post(
        "/api/patient/booking",
        json={
            "start_at": start.isoformat(),
            "session_type": _SESSION_TYPE,
            "patient_id": practice["b"],
        },
    )

    assert response.status_code == 201, response.text
    appointment_id = response.json()["id"]

    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN})
        owner = conn.execute(
            text("SELECT patient_id FROM appointments WHERE id = CAST(:i AS uuid)"),
            {"i": appointment_id},
        ).scalar_one()

    assert str(owner) == practice["a"], "a smuggled patient_id booked for somebody else"


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------


def test_a_booking_is_audited_as_the_patient(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """§164.312(b): the patient acted, so the row must say so — and say it was
    them, not the clinician whose diary it landed in."""
    _set_policy(
        engine,
        self_book_existing=True,
        self_book_mode="auto",
        min_notice_hours=1,
        max_horizon_days=60,
    )
    _clear_appointments(engine)
    start = _at(16)

    response = patient_a_client.post(
        "/api/patient/booking",
        json={"start_at": start.isoformat(), "session_type": _SESSION_TYPE},
    )
    assert response.status_code == 201, response.text

    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        # The audit read policy gates on ``app.current_user_id`` whoever the
        # actor was — ``user_id`` holds the actor, and on this path that is the
        # patient. Arming the patient GUC instead would read nothing, which is
        # exactly what the policy intends for a patient principal at runtime.
        conn.execute(
            text("SELECT set_config('app.current_user_id', :p, true)"),
            {"p": practice["a"]},
        )
        rows = conn.execute(
            text(
                "SELECT actor_type, user_id FROM audit_logs "
                "WHERE resource_id = :r AND actor_type = 'patient'"
            ),
            {"r": response.json()["id"]},
        ).fetchall()

    assert rows, "the booking wrote no patient-actor audit row"
    assert str(rows[0][1]) == practice["a"], "the audit row names somebody other than the patient"


# --- reschedule and cancel -------------------------------------------------
#
# The route these exercise is keyed on the CLINICIAN's user id, because that is
# what SchedulingService takes and the clinician-armed session satisfies it for
# every appointment in the practice. Ownership is therefore checked in the
# route and nowhere else, which makes the cross-patient tests below the load-
# bearing ones rather than a formality.


def _supersede_of(engine: Engine, appointment_id: str) -> str | None:
    """The replacement this appointment was superseded by, if any."""
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN})
        value = conn.execute(
            text("SELECT superseded_by_id FROM appointments WHERE id = CAST(:i AS uuid)"),
            {"i": appointment_id},
        ).scalar_one()
    return str(value) if value else None


def _cancellation_of(engine: Engine, appointment_id: str) -> dict[str, Any]:
    """The cancellation columns, read as the clinician.

    Read from the database rather than trusted from the response: these are
    the columns a fee would be argued from months later, so what matters is
    what persisted, not what one endpoint said at the time.
    """
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN})
        row = conn.execute(
            text(
                "SELECT cancelled_at, cancelled_by, cancelled_by_id, late_cancellation, "
                "late_change_acknowledged FROM appointments WHERE id = CAST(:i AS uuid)"
            ),
            {"i": appointment_id},
        ).one()
    return {
        "cancelled_at": row[0],
        "cancelled_by": row[1],
        "cancelled_by_id": row[2],
        "late_cancellation": row[3],
        "late_change_acknowledged": row[4],
    }


def _status_of(engine: Engine, appointment_id: str) -> str:
    """Read one appointment's status out of band, as the clinician."""
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN})
        return conn.execute(
            text("SELECT status FROM appointments WHERE id = CAST(:i AS uuid)"),
            {"i": appointment_id},
        ).scalar_one()


def _start_of(engine: Engine, appointment_id: str) -> datetime:
    """Read one appointment's start instant out of band, as the clinician."""
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN})
        value = conn.execute(
            text("SELECT start_at FROM appointments WHERE id = CAST(:i AS uuid)"),
            {"i": appointment_id},
        ).scalar_one()
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _open_policy(engine: Engine) -> None:
    """Self-booking on, with cutoffs short enough that the target day clears."""
    _set_policy(
        engine,
        self_book_existing=True,
        self_book_mode="auto",
        min_notice_hours=1,
        max_horizon_days=60,
        cancel_cutoff_hours=24,
        reschedule_cutoff_hours=24,
    )


def test_a_patient_cancels_their_own_appointment(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """The ordinary case, and the control for every refusal below."""
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))

    response = patient_a_client.post(f"/api/patient/booking/{appointment_id}/cancel")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancelled"
    assert _status_of(engine, appointment_id) == "cancelled"


def test_a_cancelled_slot_is_offered_again(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """Cancelling frees the time — the status change IS the release.

    Nothing is deleted, so this is the assertion that proves the row stopped
    holding its slot rather than merely changing a word in a column.
    """
    _open_policy(engine)
    _clear_appointments(engine)
    taken = _at(10)
    appointment_id = _seed_appointment(engine, practice["a"], taken)

    date = _date_param()
    while_held = _starts(patient_a_client.get("/api/patient/booking/slots", params={"date": date}))
    assert taken not in while_held, "fixture wrong: the seeded appointment did not hold its slot"

    patient_a_client.post(f"/api/patient/booking/{appointment_id}/cancel")

    after = _starts(patient_a_client.get("/api/patient/booking/slots", params={"date": date}))
    assert taken in after


def test_a_patient_cannot_cancel_another_patients_appointment(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """The one that matters. The service call underneath would accept this.

    ``cancel_appointment`` is keyed on the clinician, and the session is armed
    as the clinician, so patient B's row is perfectly reachable — an id in the
    path is the whole of the request. Only the route's ownership check stands
    between a patient and a stranger's Tuesday.
    """
    _open_policy(engine)
    _clear_appointments(engine)
    theirs = _seed_appointment(engine, practice["b"], _at(10))

    response = patient_a_client.post(f"/api/patient/booking/{theirs}/cancel")

    assert response.status_code == 404, response.text
    assert _status_of(engine, theirs) == "confirmed", "patient B's appointment was cancelled"


def test_a_stranger_appointment_is_404_not_403(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """Somebody else's row and no row at all answer identically.

    A 403 here would confirm the id exists, turning the route into an oracle
    for which appointment ids are real in this practice.
    """
    _open_policy(engine)
    _clear_appointments(engine)
    theirs = _seed_appointment(engine, practice["b"], _at(10))
    nonexistent = str(uuid.uuid4())

    for target in (theirs, nonexistent):
        response = patient_a_client.post(f"/api/patient/booking/{target}/cancel")
        assert response.status_code == 404, (target, response.text)
        assert response.json()["detail"]["error"]["code"] == "NOT_FOUND"


def test_cancelling_inside_the_cutoff_succeeds_and_is_marked_late(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """The notice period is a fee boundary, not a permission boundary.

    Refusing here would not prevent the cancellation — it would convert it
    into a no-show, and the practice would lose the slot, the warning, and any
    chance of filling it. So the cancellation goes through, and the row
    carries what a fee would have to be argued from.
    """
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))
    # Wide enough to swallow the target day, which sits two weeks out.
    _set_policy(engine, cancel_cutoff_hours=24 * 400)

    response = patient_a_client.post(
        f"/api/patient/booking/{appointment_id}/cancel",
        json={"acknowledge_late_change": True},
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancelled"
    # Told to the person who might be charged for it.
    assert response.json()["late_cancellation"] is True
    assert _status_of(engine, appointment_id) == "cancelled"

    record = _cancellation_of(engine, appointment_id)
    assert record["late_cancellation"] is True
    assert record["cancelled_by"] == "patient"
    assert str(record["cancelled_by_id"]) == str(practice["a"])
    assert record["cancelled_at"] is not None


def test_cancelling_with_notice_is_not_marked_late(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """The control. Without it, "marked late" above proves nothing."""
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))

    response = patient_a_client.post(f"/api/patient/booking/{appointment_id}/cancel")

    assert response.status_code == 200, response.text
    assert response.json()["late_cancellation"] is False
    record = _cancellation_of(engine, appointment_id)
    assert record["late_cancellation"] is False
    assert record["cancelled_by"] == "patient"


def test_a_clinician_cancellation_is_never_the_patients_late_one(
    engine: Engine, practice: dict[str, Any]
) -> None:
    """The distinction the columns exist for.

    A clinician rearranging their own week is late by the clock and chargeable
    to nobody. Before these columns it was the same row as a patient
    cancelling an hour beforehand.
    """
    from app.db import arm_current_user_id, set_tenant_schema
    from app.repositories.postgres.appointment import (
        PostgresAppointmentRepository,
    )
    from app.scheduling_engine.services.scheduling import SchedulingService
    from sqlalchemy.orm import Session as OrmSession

    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))

    with OrmSession(bind=engine) as s:
        set_tenant_schema(s, _SCHEMA)
        arm_current_user_id(s, _CLINICIAN)
        SchedulingService(PostgresAppointmentRepository(s)).cancel_appointment(
            appointment_id, _CLINICIAN
        )
        s.commit()

    record = _cancellation_of(engine, appointment_id)
    assert record["cancelled_by"] == "clinician"
    assert record["late_cancellation"] is None, (
        "a clinician cancellation was marked late, which would make it look "
        "chargeable to the patient"
    )


def test_an_already_cancelled_appointment_cannot_be_cancelled_again(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """A no-op reported as success would tell the patient nothing true."""
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))
    assert patient_a_client.post(f"/api/patient/booking/{appointment_id}/cancel").status_code == 200

    again = patient_a_client.post(f"/api/patient/booking/{appointment_id}/cancel")

    assert again.status_code == 409, again.text
    assert again.json()["detail"]["error"]["code"] == "NOT_CHANGEABLE"


def test_cancelling_needs_the_stronger_factor(
    engine: Engine, practice: dict[str, Any], single_factor_client: Any
) -> None:
    """An invite link that reached the wrong inbox must not empty a diary."""
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))

    response = single_factor_client.post(f"/api/patient/booking/{appointment_id}/cancel")

    assert response.status_code == 403, response.text
    assert response.json()["detail"]["error"]["code"] == "STEP_UP_REQUIRED"
    assert _status_of(engine, appointment_id) == "confirmed"


def test_cancelling_is_audited_as_the_patient(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """§164.312(b): the patient acted, so the row must say it was them."""
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))

    assert patient_a_client.post(f"/api/patient/booking/{appointment_id}/cancel").status_code == 200

    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        # Read as the patient, matching the booking-audit test above:
        # audit_logs is row-scoped, and a patient-actor row is the patient's.
        conn.execute(
            text("SELECT set_config('app.current_user_id', :p, true)"), {"p": practice["a"]}
        )
        rows = conn.execute(
            text(
                "SELECT actor_type, user_id, action FROM audit_logs "
                "WHERE resource_id = :r AND actor_type = 'patient' "
                "AND action = 'appointment_cancelled'"
            ),
            {"r": appointment_id},
        ).fetchall()

    assert rows, "the cancellation wrote no patient-actor audit row"
    assert str(rows[0][1]) == practice["a"], "the audit row names somebody other than the patient"


def _slot_opened_rows(engine: Engine, appointment_id: str) -> list[Any]:
    """The open-slot audit rows for an appointment, read as the clinician."""
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :c, true)"), {"c": _CLINICIAN})
        return list(
            conn.execute(
                text(
                    "SELECT actor_type, user_id, patient_id, changes FROM audit_logs "
                    "WHERE resource_id = :r AND action = 'appointment_slot_opened'"
                ),
                {"r": appointment_id},
            ).fetchall()
        )


def test_a_client_cancellation_raises_the_open_slot_event(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """The slot the client gave back is announced, and recorded, by id alone."""
    from app.scheduling_engine.services.open_slots import OpenSlot, subscribe

    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))

    heard: list[OpenSlot] = []
    unsubscribe = subscribe(heard.append)
    try:
        response = patient_a_client.post(f"/api/patient/booking/{appointment_id}/cancel")
    finally:
        unsubscribe()

    assert response.status_code == 200, response.text
    [slot] = heard
    assert slot.appointment_id == appointment_id
    assert slot.clinician_id == _CLINICIAN
    assert slot.start_at == _at(10)
    assert slot.end_at > slot.start_at
    assert slot.session_type == _SESSION_TYPE
    assert slot.modality == "in_person"

    [row] = _slot_opened_rows(engine, appointment_id)
    actor_type, user_id, patient_id, changes = row
    assert actor_type == "system"
    assert str(user_id) == _CLINICIAN, "the slot is in the clinician's diary"
    assert patient_id is None, "the open-slot record must not name the client"
    assert changes == {"appointment_type_id": slot.appointment_type_id, "modality": "in_person"}


def test_a_clinician_cancellation_raises_no_open_slot_event(
    engine: Engine, practice: dict[str, Any]
) -> None:
    """The clinician's own cancel is theirs to fill; nothing is announced."""
    from app.db import arm_current_user_id, set_tenant_schema
    from app.repositories.postgres.appointment import (
        PostgresAppointmentRepository,
    )
    from app.scheduling_engine.services.open_slots import open_slot_for
    from app.scheduling_engine.services.scheduling import SchedulingService
    from sqlalchemy.orm import Session

    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))

    with Session(bind=engine) as s:
        set_tenant_schema(s, _SCHEMA)
        arm_current_user_id(s, _CLINICIAN)
        cancelled = SchedulingService(PostgresAppointmentRepository(s)).cancel_appointment(
            appointment_id, _CLINICIAN
        )
        s.commit()

    assert open_slot_for(cancelled) is None
    assert _slot_opened_rows(engine, appointment_id) == []


def test_a_client_moving_their_appointment_raises_no_open_slot_event(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """A move gives up one time for another; only an outright cancel opens one."""
    from app.scheduling_engine.services.open_slots import OpenSlot, subscribe

    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))

    heard: list[OpenSlot] = []
    unsubscribe = subscribe(heard.append)
    try:
        response = patient_a_client.post(
            f"/api/patient/booking/{appointment_id}/reschedule",
            json={"start_at": _at(14).isoformat()},
        )
    finally:
        unsubscribe()

    assert response.status_code == 200, response.text
    assert heard == []
    assert _slot_opened_rows(engine, appointment_id) == []


def test_a_reschedule_leaves_the_old_slot_cancelled_and_a_new_appointment(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """A move is one slot given up and another taken, so it leaves two rows.

    The original keeps its own start time — which is the whole point, since
    that abandoned slot is what a late-change fee is charged for — and points
    at the replacement.
    """
    _open_policy(engine)
    _clear_appointments(engine)
    original_id = _seed_appointment(engine, practice["a"], _at(10))

    response = patient_a_client.post(
        f"/api/patient/booking/{original_id}/reschedule",
        json={"start_at": _at(14).isoformat()},
    )

    assert response.status_code == 200, response.text
    new_id = response.json()["id"]
    assert new_id != original_id, "the row was moved in place, losing the old slot"

    # The original: cancelled, still remembering the time it gave up, linked.
    assert _status_of(engine, original_id) == "cancelled"
    assert _start_of(engine, original_id) == _at(10)
    assert _supersede_of(engine, original_id) == new_id

    # The replacement: a real appointment at the new time, superseding nothing.
    assert _status_of(engine, new_id) == "confirmed"
    assert _start_of(engine, new_id) == _at(14)
    assert _supersede_of(engine, new_id) is None


def test_an_outright_cancellation_supersedes_nothing(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """The link is what tells a move from a cancellation.

    Both are cancelled rows. Only one of them still has a patient coming, and
    without this assertion the two would be indistinguishable to billing.
    """
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))

    patient_a_client.post(f"/api/patient/booking/{appointment_id}/cancel")

    assert _status_of(engine, appointment_id) == "cancelled"
    assert _supersede_of(engine, appointment_id) is None


def test_moving_twice_leaves_a_chain_not_one_forgetful_row(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """Every slot given up survives, which is the reason for the second row.

    Moving in place could only ever remember the most recent change, so a
    patient who moved three times would look like a patient who moved once.
    """
    _open_policy(engine)
    _clear_appointments(engine)
    first_id = _seed_appointment(engine, practice["a"], _at(9))

    second_id = patient_a_client.post(
        f"/api/patient/booking/{first_id}/reschedule",
        json={"start_at": _at(11).isoformat()},
    ).json()["id"]
    third_id = patient_a_client.post(
        f"/api/patient/booking/{second_id}/reschedule",
        json={"start_at": _at(15).isoformat()},
    ).json()["id"]

    assert len({first_id, second_id, third_id}) == 3
    assert _supersede_of(engine, first_id) == second_id
    assert _supersede_of(engine, second_id) == third_id
    assert _supersede_of(engine, third_id) is None
    # Each abandoned slot is still readable at the time it was abandoned.
    assert _start_of(engine, first_id) == _at(9)
    assert _start_of(engine, second_id) == _at(11)
    assert _start_of(engine, third_id) == _at(15)


def test_rescheduling_frees_the_old_time_and_takes_the_new_one(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """Both halves, because a move that only did one would still return 200."""
    _open_policy(engine)
    _clear_appointments(engine)
    old, new = _at(10), _at(14)
    appointment_id = _seed_appointment(engine, practice["a"], old)

    patient_a_client.post(
        f"/api/patient/booking/{appointment_id}/reschedule", json={"start_at": new.isoformat()}
    )

    offered = _starts(
        patient_a_client.get("/api/patient/booking/slots", params={"date": _date_param()})
    )
    assert old in offered, "the vacated time was not offered again"
    assert new not in offered, "the new time is still being offered"


def test_a_patient_cannot_reschedule_another_patients_appointment(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """Same hole as cancel, through the other verb."""
    _open_policy(engine)
    _clear_appointments(engine)
    theirs = _seed_appointment(engine, practice["b"], _at(10))

    response = patient_a_client.post(
        f"/api/patient/booking/{theirs}/reschedule", json={"start_at": _at(14).isoformat()}
    )

    assert response.status_code == 404, response.text
    assert _start_of(engine, theirs) == _at(10), "patient B's appointment moved"


def test_rescheduling_onto_a_taken_time_is_refused(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """The new time answers to the diary, not to the caller.

    Patient B holds it, and nothing in the response may say so.
    """
    _open_policy(engine)
    _clear_appointments(engine)
    mine = _seed_appointment(engine, practice["a"], _at(10))
    _seed_appointment(engine, practice["b"], _at(14))

    response = patient_a_client.post(
        f"/api/patient/booking/{mine}/reschedule", json={"start_at": _at(14).isoformat()}
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["error"]["code"] == "SLOT_TAKEN"
    assert _start_of(engine, mine) == _at(10)
    body = response.text
    assert str(practice["b"]) not in body
    assert _CLINICIAN not in body


def test_rescheduling_to_a_time_the_engine_never_offered_is_refused(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """A reschedule is a booking, so it faces the availability check too.

    03:07 is outside the seeded working day and off the slot lattice besides;
    without this guard the only obstacle would be a raw overlap test, which an
    empty small hour passes.
    """
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))

    response = patient_a_client.post(
        f"/api/patient/booking/{appointment_id}/reschedule",
        json={"start_at": _at(3, 7).isoformat()},
    )

    assert response.status_code == 409, response.text
    assert _start_of(engine, appointment_id) == _at(10)


def test_rescheduling_to_the_same_time_is_the_unchanged_appointment(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """SLOT_TAKEN would be true and useless — the holder is this very row."""
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))

    response = patient_a_client.post(
        f"/api/patient/booking/{appointment_id}/reschedule",
        json={"start_at": _at(10).isoformat()},
    )

    assert response.status_code == 200, response.text
    assert response.json()["id"] == appointment_id, "an identical time churned a new row"
    assert _status_of(engine, appointment_id) == "confirmed"
    assert _start_of(engine, appointment_id) == _at(10)


def test_rescheduling_needs_the_stronger_factor(
    engine: Engine, practice: dict[str, Any], single_factor_client: Any
) -> None:
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))

    response = single_factor_client.post(
        f"/api/patient/booking/{appointment_id}/reschedule",
        json={"start_at": _at(14).isoformat()},
    )

    assert response.status_code == 403, response.text
    assert _start_of(engine, appointment_id) == _at(10)


def test_self_booking_off_stops_moving_an_appointment_but_not_cancelling_one(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """The two verbs answer to different permissions, deliberately.

    ``self_book_existing`` governs putting appointments INTO the diary. Taking
    one back out is not that permission: a practice that books its own
    patients still wants to hear that one of them cannot come, and the only
    alternative it leaves the patient is to say nothing and not turn up.
    """
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))
    _set_policy(engine, self_book_existing=False)

    move = patient_a_client.post(
        f"/api/patient/booking/{appointment_id}/reschedule",
        json={"start_at": _at(14).isoformat()},
    )
    assert move.status_code == 403, move.text
    assert move.json()["detail"]["error"]["code"] == "SELF_BOOKING_DISABLED"
    assert _start_of(engine, appointment_id) == _at(10)

    cancel = patient_a_client.post(f"/api/patient/booking/{appointment_id}/cancel")
    assert cancel.status_code == 200, cancel.text
    assert _status_of(engine, appointment_id) == "cancelled"


def test_a_late_reschedule_goes_through_once_acknowledged(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """Moving late is allowed on the same terms as cancelling late.

    The two verbs give up a slot at short notice in exactly the same way, so
    refusing one and permitting the other would only teach patients to cancel
    and rebook to route around it.
    """
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))
    _set_policy(engine, reschedule_cutoff_hours=24 * 400)

    response = patient_a_client.post(
        f"/api/patient/booking/{appointment_id}/reschedule",
        json={"start_at": _at(14).isoformat(), "acknowledge_late_change": True},
    )

    assert response.status_code == 200, response.text
    new_id = response.json()["id"]
    assert _start_of(engine, new_id) == _at(14)

    # The chargeable event is the slot that was given up, so the record lives
    # on the row that gave it up.
    record = _cancellation_of(engine, appointment_id)
    assert record["late_cancellation"] is True
    assert record["cancelled_by"] == "patient"
    assert record["late_change_acknowledged"] is True
    assert _start_of(engine, appointment_id) == _at(10)
    assert _supersede_of(engine, appointment_id) == new_id


def test_an_on_time_reschedule_is_not_marked_late(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """The control, and it needs no acknowledgement to succeed."""
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))

    response = patient_a_client.post(
        f"/api/patient/booking/{appointment_id}/reschedule",
        json={"start_at": _at(14).isoformat()},
    )

    assert response.status_code == 200, response.text
    record = _cancellation_of(engine, appointment_id)
    assert record["late_cancellation"] is False
    assert record["cancelled_by"] == "patient"
    assert record["late_change_acknowledged"] is None, (
        "an on-time change recorded an acknowledgement, which would make the "
        "column meaningless as evidence"
    )


def test_a_late_change_without_acknowledgement_is_refused_and_changes_nothing(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """The gate that makes the boolean worth recording.

    A flag a client may optionally send records what the client claimed. This
    one cannot be reached without the client having been handed the warning to
    show, because the first attempt is refused with it.
    """
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))
    _set_policy(engine, cancel_cutoff_hours=24 * 400, reschedule_cutoff_hours=24 * 400)

    cancel = patient_a_client.post(f"/api/patient/booking/{appointment_id}/cancel")
    move = patient_a_client.post(
        f"/api/patient/booking/{appointment_id}/reschedule",
        json={"start_at": _at(14).isoformat()},
    )

    for response in (cancel, move):
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["error"]["code"] == "LATE_CHANGE_NOT_ACKNOWLEDGED"
        # The message is what the patient is shown, so it has to say why.
        message = response.json()["detail"]["error"]["message"].lower()
        assert "notice period" in message

    # Nothing moved and nothing was cancelled by the refused attempts.
    assert _status_of(engine, appointment_id) == "confirmed"
    assert _start_of(engine, appointment_id) == _at(10)


def test_the_same_request_succeeds_once_it_carries_the_acknowledgement(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """Two calls, not a wall. The refusal above must not be a dead end.

    If the second attempt did not succeed, the notice period would be back to
    withholding permission, and a patient who cannot attend would be left with
    no way to say so.
    """
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_appointment(engine, practice["a"], _at(10))
    _set_policy(engine, cancel_cutoff_hours=24 * 400)

    first = patient_a_client.post(f"/api/patient/booking/{appointment_id}/cancel")
    assert first.status_code == 409, first.text

    second = patient_a_client.post(
        f"/api/patient/booking/{appointment_id}/cancel",
        json={"acknowledge_late_change": True},
    )

    assert second.status_code == 200, second.text
    assert _status_of(engine, appointment_id) == "cancelled"
    assert _cancellation_of(engine, appointment_id)["late_cancellation"] is True


# ---------------------------------------------------------------------------
# What the practice allows, asked rather than inferred
# ---------------------------------------------------------------------------


def test_the_options_document_answers_when_booking_is_off(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """The one route here that does NOT refuse when self-booking is off.

    Every other route answers 403, which is right for a route that would act.
    It is wrong for the one a portal asks before it draws anything: a client
    that had to learn the answer from a refusal would render a booking control
    and then withdraw it.
    """
    _set_policy(engine, self_book_existing=False)

    response = patient_a_client.get("/api/patient/booking/options")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["self_booking"] is False
    # And no list of types nobody may book: machinery the reader did not ask
    # about, on a screen whose answer is "not here".
    assert body["session_types"] == []


def test_the_options_document_lists_only_types_the_practice_opted_in(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """Offered types and bookable types must be the same set.

    Listing a type the booking route would refuse is the same defect as
    offering a slot outside the window: the patient picks something, is told
    no, and has learned nothing they can act on.
    """
    _open_policy(engine)
    closed_type = str(uuid.uuid4())
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN})
        conn.execute(
            text(
                "INSERT INTO appointment_types (id, user_id, name, duration_minutes, "
                "self_bookable, created_at, updated_at) "
                "VALUES (CAST(:i AS uuid), CAST(:u AS uuid), :n, 50, false, now(), now())"
            ),
            {"i": closed_type, "u": _CLINICIAN, "n": "Internal review"},
        )

    try:
        response = patient_a_client.get("/api/patient/booking/options")

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["self_booking"] is True
        names = [entry["name"] for entry in body["session_types"]]
        assert names == [_SESSION_TYPE]
        # The type nobody opted in is absent, and so is its name anywhere else
        # in the answer — a practice's internal bookkeeping is not a patient's.
        assert "Internal review" not in response.text
    finally:
        with engine.begin() as conn:
            conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
            conn.execute(
                text("DELETE FROM appointment_types WHERE id = CAST(:i AS uuid)"),
                {"i": closed_type},
            )


def test_the_options_document_carries_the_practice_windows_and_zone(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """The windows a client renders against, in the frame the diary is kept.

    The timezone in particular is not decoration: the engine computes openings
    in the clinician's zone, so a portal rendering in the browser's would show
    a patient in another timezone an hour their practice never offered.
    """
    _set_policy(
        engine,
        self_book_existing=True,
        min_notice_hours=36,
        max_horizon_days=45,
        cancel_cutoff_hours=12,
        reschedule_cutoff_hours=18,
    )

    body = patient_a_client.get("/api/patient/booking/options").json()

    assert body["min_notice_hours"] == 36
    assert body["max_horizon_days"] == 45
    assert body["cancel_cutoff_hours"] == 12
    assert body["reschedule_cutoff_hours"] == 18
    assert body["practice_timezone"] == _TZ_NAME


def test_the_options_document_names_no_appointment_of_anybody(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """It is about the practice, so it must carry nothing about a person.

    Seeded with the other patient's appointment on the day, because the route
    opens a clinician-armed session — the same session that can see the whole
    diary — and a document that leaked from it would leak from there.
    """
    _open_policy(engine)
    _clear_appointments(engine)
    other = _seed_appointment(engine, practice["b"], _at(10))

    response = patient_a_client.get("/api/patient/booking/options")

    assert response.status_code == 200, response.text
    for secret in (other, practice["b"], practice["a"], _CLINICIAN, "Grace", "Ada"):
        assert secret not in response.text
    assert set(response.json()) == {
        "self_booking",
        "session_types",
        "min_notice_hours",
        "max_horizon_days",
        "cancel_cutoff_hours",
        "reschedule_cutoff_hours",
        "practice_timezone",
        # How long before the start a join link is offered. A number about the
        # practice's own policy, the same for every patient of it.
        "join_window_before_minutes",
        "practice_phone",
    }


def test_a_single_factor_principal_may_read_the_options(
    engine: Engine, practice: dict[str, Any], single_factor_client: Any
) -> None:
    """Same bar as the capability document, and for the same reason.

    Nothing here is about the caller — two patients of this practice get the
    identical answer — so there is no per-patient fact for a second factor to
    protect. The routes that change the diary keep their own step-up bar; this
    document does not soften it.
    """
    _open_policy(engine)

    response = single_factor_client.get("/api/patient/booking/options")

    assert response.status_code == 200, response.text
    assert response.json()["self_booking"] is True


# ---------------------------------------------------------------------------
# Busy time on the clinician's calendar
# ---------------------------------------------------------------------------


def _seed_outside_session(engine: Engine, start: datetime, *, answer: str = "open") -> None:
    """A session on a calendar the clinician follows, through the repository."""
    from app.db import (
        arm_current_user_id,
        set_tenant_schema,
    )
    from app.repositories.external_calendar_event import (
        ExternalCalendarEvent,
    )
    from app.repositories.postgres.external_calendar_event import (
        PostgresExternalCalendarEventRepository,
    )
    from sqlalchemy.orm import (
        Session as OrmSession,
    )

    event_id = str(uuid.uuid4())
    with OrmSession(bind=engine) as s:
        set_tenant_schema(s, _SCHEMA)
        arm_current_user_id(s, _CLINICIAN)
        PostgresExternalCalendarEventRepository(s).save(
            ExternalCalendarEvent(
                id=event_id,
                user_id=_CLINICIAN,
                source="ical",
                source_event_id=event_id,
                start_at=start,
                end_at=start + timedelta(minutes=50),
                answer=answer,
            )
        )
        s.commit()


def _clear_outside_sessions(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN})
        conn.execute(text("DELETE FROM external_calendar_events"))


def test_an_open_outside_session_is_neither_offered_nor_bookable(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """Nobody has said who it is, but the clinician is not free then."""
    _open_policy(engine)
    _clear_appointments(engine)
    _clear_outside_sessions(engine)
    busy, answered = _at(15), _at(16)
    _seed_outside_session(engine, busy)
    _seed_outside_session(engine, answered, answer="not_a_client")
    try:
        offered = _starts(
            patient_a_client.get("/api/patient/booking/slots", params={"date": _date_param()})
        )
        assert busy not in offered
        # Control: an answered one is no longer the engine's to keep free.
        assert answered in offered

        response = patient_a_client.post(
            "/api/patient/booking",
            json={"start_at": busy.isoformat(), "session_type": _SESSION_TYPE},
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["error"]["code"] == "SLOT_TAKEN"
    finally:
        _clear_outside_sessions(engine)


def test_google_busy_time_is_not_offered(
    engine: Engine,
    practice: dict[str, Any],
    patient_a_client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Google stands in at the service boundary; the route builds the rest."""
    from app.calendar_providers.provider import BusyWindow
    from app.services.busy_time import FREE_BUSY_CACHE
    from app.services.google_calendar_service import (
        BusyCalendars,
        GoogleCalendarService,
    )

    _open_policy(engine)
    _clear_appointments(engine)
    _clear_outside_sessions(engine)
    FREE_BUSY_CACHE.clear()
    busy = _at(11)
    asked: list[str] = []

    def _calendars(_self: GoogleCalendarService, user_id: str) -> BusyCalendars:
        asked.append(user_id)
        return BusyCalendars(account="clinician@example.test", calendar_ids=("primary",))

    def _windows(
        _self: GoogleCalendarService, _user_id: str, _ids: Any, _start: Any, _end: Any
    ) -> list[BusyWindow]:
        return [BusyWindow(start=busy + timedelta(minutes=10), end=busy + timedelta(minutes=20))]

    monkeypatch.setattr(GoogleCalendarService, "busy_calendars", _calendars)
    monkeypatch.setattr(GoogleCalendarService, "query_busy_windows", _windows)
    try:
        offered = _starts(
            patient_a_client.get("/api/patient/booking/slots", params={"date": _date_param()})
        )
    finally:
        FREE_BUSY_CACHE.clear()

    # The clinician's calendar is the one asked about, never the patient's.
    assert asked == [_CLINICIAN]
    assert busy not in offered
    assert _at(10) in offered
    assert _at(12) in offered


# ---------------------------------------------------------------------------
# The clinician's calendar
# ---------------------------------------------------------------------------


class _FakeGoogle:
    """Google Calendar at the service boundary: what was pushed and deleted.

    Patched onto ``GoogleCalendarService`` so the route builds its own service
    over its own session, as in production, and only the call to Google is
    stood in for. ``fail`` makes every push raise, as a Google outage does.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, fail: bool = False) -> None:
        from app.services.google_calendar_service import (
            GoogleCalendarService,
        )

        self.pushed: list[tuple[str, str, datetime]] = []
        self.deleted: list[tuple[str, str]] = []
        fake = self

        def _push(_self: GoogleCalendarService, user_id: str, appt: Any) -> str:
            if fail:
                raise RuntimeError("Google is down")
            fake.pushed.append((user_id, appt.id, appt.start_at))
            return f"evt-{appt.id}"

        def _delete(_self: GoogleCalendarService, user_id: str, event_id: str) -> bool:
            fake.deleted.append((user_id, event_id))
            return True

        monkeypatch.setattr(GoogleCalendarService, "push_appointment", _push)
        monkeypatch.setattr(GoogleCalendarService, "delete_event", _delete)


def _sync_of(engine: Engine, appointment_id: str) -> tuple[str | None, str | None]:
    """``(google_event_id, google_sync_status)``, read as the clinician."""
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN})
        row = conn.execute(
            text(
                "SELECT google_event_id, google_sync_status FROM appointments "
                "WHERE id = CAST(:i AS uuid)"
            ),
            {"i": appointment_id},
        ).one()
    return row[0], row[1]


def _seed_synced_appointment(engine: Engine, patient_id: str, start: datetime) -> str:
    """An appointment already on the clinician's calendar, as an in-app save leaves it."""
    appointment_id = _seed_appointment(engine, patient_id, start)
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN})
        conn.execute(
            text(
                "UPDATE appointments SET google_event_id = :e, google_sync_status = 'synced' "
                "WHERE id = CAST(:i AS uuid)"
            ),
            {"e": f"evt-{appointment_id}", "i": appointment_id},
        )
    return appointment_id


def test_a_booking_the_practice_takes_goes_on_the_clinicians_calendar(
    engine: Engine,
    practice: dict[str, Any],
    patient_a_client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    google = _FakeGoogle(monkeypatch)
    _open_policy(engine)
    _clear_appointments(engine)

    response = patient_a_client.post(
        "/api/patient/booking",
        json={"start_at": _at(11).isoformat(), "session_type": _SESSION_TYPE},
    )

    assert response.status_code == 201, response.text
    appointment_id = response.json()["id"]
    # The clinician's calendar, never the patient's.
    assert google.pushed == [(_CLINICIAN, appointment_id, _at(11))]
    assert _sync_of(engine, appointment_id) == (f"evt-{appointment_id}", "synced")


def test_a_booking_request_waits_for_the_clinician_before_the_calendar(
    engine: Engine,
    practice: dict[str, Any],
    patient_a_client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pending request is pushed when the clinician confirms it in-app."""
    google = _FakeGoogle(monkeypatch)
    _set_policy(
        engine,
        self_book_existing=True,
        self_book_mode="request",
        min_notice_hours=1,
        max_horizon_days=60,
    )
    _clear_appointments(engine)

    response = patient_a_client.post(
        "/api/patient/booking",
        json={"start_at": _at(11).isoformat(), "session_type": _SESSION_TYPE},
    )

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "pending"
    assert google.pushed == []
    assert _sync_of(engine, response.json()["id"]) == (None, None)


def test_a_calendar_outage_never_fails_the_booking(
    engine: Engine,
    practice: dict[str, Any],
    patient_a_client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The booking stands, and the row says the calendar push failed."""
    _FakeGoogle(monkeypatch, fail=True)
    _open_policy(engine)
    _clear_appointments(engine)

    response = patient_a_client.post(
        "/api/patient/booking",
        json={"start_at": _at(11).isoformat(), "session_type": _SESSION_TYPE},
    )

    assert response.status_code == 201, response.text
    appointment_id = response.json()["id"]
    assert _status_of(engine, appointment_id) == "confirmed"
    assert _sync_of(engine, appointment_id) == (None, "error")


def test_a_reschedule_moves_the_event_on_the_clinicians_calendar(
    engine: Engine,
    practice: dict[str, Any],
    patient_a_client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The old time's event comes off and the new time goes on, never one alone."""
    google = _FakeGoogle(monkeypatch)
    _open_policy(engine)
    _clear_appointments(engine)
    original_id = _seed_synced_appointment(engine, practice["a"], _at(10))

    response = patient_a_client.post(
        f"/api/patient/booking/{original_id}/reschedule",
        json={"start_at": _at(14).isoformat()},
    )

    assert response.status_code == 200, response.text
    new_id = response.json()["id"]
    assert google.deleted == [(_CLINICIAN, f"evt-{original_id}")]
    assert google.pushed == [(_CLINICIAN, new_id, _at(14))]
    assert _sync_of(engine, new_id) == (f"evt-{new_id}", "synced")


def test_a_calendar_outage_never_fails_a_reschedule(
    engine: Engine,
    practice: dict[str, Any],
    patient_a_client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _FakeGoogle(monkeypatch, fail=True)
    _open_policy(engine)
    _clear_appointments(engine)
    original_id = _seed_appointment(engine, practice["a"], _at(10))

    response = patient_a_client.post(
        f"/api/patient/booking/{original_id}/reschedule",
        json={"start_at": _at(14).isoformat()},
    )

    assert response.status_code == 200, response.text
    new_id = response.json()["id"]
    assert _status_of(engine, new_id) == "confirmed"
    assert _sync_of(engine, new_id) == (None, "error")


def test_a_cancellation_takes_the_event_off_the_clinicians_calendar(
    engine: Engine,
    practice: dict[str, Any],
    patient_a_client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    google = _FakeGoogle(monkeypatch)
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_synced_appointment(engine, practice["a"], _at(10))

    response = patient_a_client.post(f"/api/patient/booking/{appointment_id}/cancel")

    assert response.status_code == 200, response.text
    assert google.deleted == [(_CLINICIAN, f"evt-{appointment_id}")]
    assert google.pushed == []


def test_a_calendar_outage_never_fails_a_cancellation(
    engine: Engine,
    practice: dict[str, Any],
    patient_a_client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.google_calendar_service import (
        GoogleCalendarService,
    )

    def _down(_self: GoogleCalendarService, _user_id: str, _event_id: str) -> bool:
        raise RuntimeError("Google is down")

    monkeypatch.setattr(GoogleCalendarService, "delete_event", _down)
    _open_policy(engine)
    _clear_appointments(engine)
    appointment_id = _seed_synced_appointment(engine, practice["a"], _at(10))

    response = patient_a_client.post(f"/api/patient/booking/{appointment_id}/cancel")

    assert response.status_code == 200, response.text
    assert _status_of(engine, appointment_id) == "cancelled"


def test_a_failure_around_the_push_never_fails_the_booking(
    engine: Engine,
    practice: dict[str, Any],
    patient_a_client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not only Google: anything the push touches after the booking committed.

    The booking is already in the diary by then, so a 5xx would tell the
    client it was not.
    """
    from app.routes import patient_booking

    google = _FakeGoogle(monkeypatch)

    def _broken(_self: Any, _user_id: str) -> None:
        raise RuntimeError("lookup failed")

    monkeypatch.setattr(patient_booking.PostgresUserRepository, "get", _broken)
    _open_policy(engine)
    _clear_appointments(engine)

    response = patient_a_client.post(
        "/api/patient/booking",
        json={"start_at": _at(11).isoformat(), "session_type": _SESSION_TYPE},
    )

    assert response.status_code == 201, response.text
    assert _status_of(engine, response.json()["id"]) == "confirmed"
    assert google.pushed == []


# --- the client's video link follows a move (PABLO-en9h.9) ---


def test_a_move_sends_the_client_the_new_time_with_the_standing_room(
    engine: Engine, practice: dict[str, Any], patient_a_client: Any
) -> None:
    """A pasted room has no vendor handle, so it follows the move, and the client hears once.

    The send runs over the clinician-armed session after the move commits; the
    practice is found from the patient's own schema.
    """
    from app.main import app
    from app.services.client_video_link_notice import (
        ClientVideoLinkNotifier,
        PracticeFacts,
        get_client_video_link_notifier,
    )
    from app.services.email_sender import InMemoryEmailSender

    _open_policy(engine)
    _clear_appointments(engine)
    original_id = _seed_appointment(engine, practice["a"], _at(10))
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN})
        conn.execute(
            text(
                "UPDATE appointments SET video_link = 'https://doxy.me/room', "
                "place_of_service = '02' WHERE id = CAST(:i AS uuid)"
            ),
            {"i": original_id},
        )
        conn.execute(
            text("UPDATE patients SET email = 'ada@example.test' WHERE id = CAST(:p AS uuid)"),
            {"p": practice["a"]},
        )
    sent = InMemoryEmailSender()
    asked: list[str | None] = []

    def facts(practice_id: str | None) -> PracticeFacts:
        asked.append(practice_id)
        return PracticeFacts(sends_link=True, name="Booking Test Practice")

    app.dependency_overrides[get_client_video_link_notifier] = lambda: ClientVideoLinkNotifier(
        sender=sent, practice_facts=facts
    )
    try:
        response = patient_a_client.post(
            f"/api/patient/booking/{original_id}/reschedule",
            json={"start_at": _at(14).isoformat()},
        )
    finally:
        with engine.begin() as conn:
            conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
            conn.execute(
                text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN}
            )
            conn.execute(
                text("UPDATE patients SET email = NULL WHERE id = CAST(:p AS uuid)"),
                {"p": practice["a"]},
            )

    assert response.status_code == 200, response.text
    [message] = sent.sent
    assert message.to == "ada@example.test"
    assert "Join here: https://doxy.me/room" in message.text
    assert "Ada" not in message.text
    assert asked == [_PRACTICE_ID]
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN})
        recorded = conn.execute(
            text("SELECT client_link_notice FROM appointments WHERE id = CAST(:i AS uuid)"),
            {"i": response.json()["id"]},
        ).scalar_one()
    assert recorded is not None, "the send was not recorded, so a re-save would send again"


# --- two video bookings at once leave the lookup pool alone (PABLO-nubg) ---


def _clear_engine_caches() -> None:
    """Drop the cached engines so the next use builds them from current settings."""
    from app import db
    from app.settings import get_settings

    for cached in (db.get_nested_session_factory, db.get_session_factory):
        cached.cache_clear()
    for engine_fn in (db.get_nested_engine, db.get_engine):
        if engine_fn.cache_info().currsize:
            engine_fn().dispose()
        engine_fn.cache_clear()
    get_settings.cache_clear()


@pytest.fixture
def short_pool_timeout(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The app's real engines at default sizes, with a checkout that gives up in 3 s."""
    monkeypatch.delenv("DATABASE_NESTED_POOL_SIZE", raising=False)
    monkeypatch.setenv("DATABASE_POOL_TIMEOUT_SECONDS", "3")
    _clear_engine_caches()
    yield
    monkeypatch.undo()
    _clear_engine_caches()


@pytest.mark.timeout(120)
def test_two_video_moves_at_once_both_send_the_link(
    engine: Engine,
    practice: dict[str, Any],
    patient_a_client: Any,
    monkeypatch: pytest.MonkeyPatch,
    short_pool_timeout: None,
) -> None:
    """Two moves in their calendar push at once hold no lookup-pool connection.

    The owner session stays open across the calendar calls and the send. When
    it came from the small pool kept for lookups made while holding a
    connection, two moves at once held both of that pool's connections across
    the calendar call, so every other request's practice lookup in the process
    waited on Google. Where nothing committed in between (no clinician user
    row), the move's own practice lookup waited too, until the checkout timed
    out and the client lost the link.

    The barrier holds both moves inside their push at once, and the facts
    lookup opens its own session as ``read_practice_facts`` does.
    """
    import threading

    from app.db import create_standalone_session, get_nested_engine
    from app.main import app
    from app.services.client_video_link_notice import (
        ClientVideoLinkNotifier,
        PracticeFacts,
        get_client_video_link_notifier,
    )
    from app.services.email_sender import InMemoryEmailSender
    from app.services.google_calendar_service import (
        GoogleCalendarService,
    )

    _open_policy(engine)
    _clear_appointments(engine)
    originals = [_seed_appointment(engine, practice["a"], _at(hour)) for hour in (10, 11)]
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN})
        for original_id in originals:
            conn.execute(
                text(
                    "UPDATE appointments SET video_link = 'https://doxy.me/room', "
                    "place_of_service = '02' WHERE id = CAST(:i AS uuid)"
                ),
                {"i": original_id},
            )
        conn.execute(
            text("UPDATE patients SET email = 'ada@example.test' WHERE id = CAST(:p AS uuid)"),
            {"p": practice["a"]},
        )

    both_pushing = threading.Barrier(2, timeout=10)
    nested_held: list[int] = []

    def _push(_self: GoogleCalendarService, _user_id: str, appt: Any) -> str:
        both_pushing.wait()
        # Both moves are inside their owner session now, across a network call.
        nested_held.append(get_nested_engine().pool.checkedout())  # type: ignore[attr-defined]
        return f"evt-{appt.id}"

    monkeypatch.setattr(GoogleCalendarService, "push_appointment", _push)

    def facts(practice_id: str | None) -> PracticeFacts:
        with create_standalone_session() as lookup:
            lookup.execute(text("SELECT 1"))
        return PracticeFacts(sends_link=True, name="Booking Test Practice")

    sent = InMemoryEmailSender()
    app.dependency_overrides[get_client_video_link_notifier] = lambda: ClientVideoLinkNotifier(
        sender=sent, practice_facts=facts
    )
    statuses: list[int] = []

    def move(original_id: str, hour: int) -> None:
        response = patient_a_client.post(
            f"/api/patient/booking/{original_id}/reschedule",
            json={"start_at": _at(hour).isoformat()},
        )
        statuses.append(response.status_code)

    try:
        threads = [
            threading.Thread(target=move, args=(original_id, hour))
            for original_id, hour in zip(originals, (14, 15), strict=True)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
    finally:
        with engine.begin() as conn:
            conn.execute(text(f"SET search_path = {_SCHEMA}, platform, public"))
            conn.execute(
                text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _CLINICIAN}
            )
            conn.execute(
                text("UPDATE patients SET email = NULL WHERE id = CAST(:p AS uuid)"),
                {"p": practice["a"]},
            )

    assert statuses == [200, 200]
    assert len(sent.sent) == 2, "a move succeeded but its client never got the link"
    assert nested_held == [0, 0], "an owner session held a lookup-pool connection"
