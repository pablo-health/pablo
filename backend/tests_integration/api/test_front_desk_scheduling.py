# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The front desk books on every clinician's calendar and opens no chart, on the real stack.

The practice of ``test_remove_practice_member`` (owner, an admin, colleagues C,
D and E) and the staff members of ``test_biller_claims_routes`` (a front desk
member, a staff biller), run as the app's NOBYPASSRLS role. Each test makes C
a client of their own; nobody else holds a grant on it.

What each test would catch: a scheduler who cannot book on or read a
colleague's calendar, or whose booking lands on their own; the booking
recorded as the colleague's act rather than the caller's; anyone else who
can (a clinician or a staff member without the role); a booking for a staff
member, someone outside the practice, or a client the colleague doesn't
see; the front desk reading the client's chart; and the front desk refused
the removed clinician's appointments that the owner and admins act on.

Run: ``make test-integration``.
"""

from __future__ import annotations

import itertools
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text

from tests_integration.api import test_biller_claims_routes as billing
from tests_integration.api import test_remove_practice_member as removal
from tests_integration.api import test_removed_appointments as removed_tests
from tests_integration.api.test_coverage import _scoped
from tests_integration.api.test_practice_roles_routes import _as

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

pytestmark = removal.pytestmark

practice = removal.practice
acting = removal.acting
joiners = billing.joiners
leavers = removal.leavers
removed = removed_tests.removed

_OWNER, _C, _D, _E = removal._OWNER, removal._C, removal._D, removal._E
_FRONT_DESK, _STAFF_BILLER = billing._FRONT_DESK, billing._STAFF_BILLER
_SCHEDULERS = pytest.mark.parametrize("who", [_OWNER, _FRONT_DESK], ids=["owner", "front_desk"])
#: Each booking takes its own hour, so no two collide on C's calendar.
_HOURS = itertools.count(1)
#: What a colleague's calendar answers: no notes, codes, session or meeting handles.
_CALENDAR_KEYS = {
    "id",
    "user_id",
    "patient_id",
    "patient_name",
    "title",
    "start_at",
    "end_at",
    "duration_minutes",
    "status",
    "session_type",
    "appointment_type_id",
    "pending_expires_at",
    "skipped",
    "recurring_appointment_id",
    "video_link",
    "video_platform",
    "outside_source",
    "warnings",
}
_NOTE, _DIAGNOSIS = "probe-note-text", "F41.1"
_DAY = (datetime.now(UTC) + timedelta(days=30)).replace(hour=0, minute=0, second=0, microsecond=0)


def _slot() -> dict[str, Any]:
    start = _DAY + timedelta(hours=next(_HOURS))
    return {
        "title": "Session",
        "start_at": start.isoformat(),
        "end_at": (start + timedelta(minutes=50)).isoformat(),
        "duration_minutes": 50,
    }


def _window() -> dict[str, str]:
    return {"start": _DAY.isoformat(), "end": (_DAY + timedelta(days=30)).isoformat()}


def _calendar(api: TestClient, **params: str) -> dict[str, dict[str, Any]]:
    response = api.get("/api/appointments", params=_window() | params)
    assert response.status_code == 200, response.text
    return {a["id"]: a for a in response.json()["data"]}


def _rows(engine: Engine, schema: str, pid: str) -> list[tuple[str, str]]:
    """Every appointment on C's client, as (clinician, status), read as C."""
    with engine.begin() as conn:
        _scoped(conn, schema, _C)
        rows = conn.execute(
            text("SELECT user_id::text, status FROM appointments WHERE patient_id = :p"),
            {"p": pid},
        )
        return [tuple(row) for row in rows]


def _created_by(engine: Engine, schema: str, appointment_id: str) -> list[str]:
    with engine.connect() as conn:
        conn.execute(text("SET LOCAL app.allow_audit_purge = 'on'"))
        rows = conn.execute(
            text(
                f"SELECT user_id FROM {schema}.audit_logs"  # noqa: S608 — schema name
                " WHERE resource_id = :a AND action = 'appointment_created'"
            ),
            {"a": appointment_id},
        )
        return [str(row[0]) for row in rows]


def _chart_the_visit(engine: Engine, schema: str, pid: str, visit: str) -> None:
    """Give C's *visit* a diagnosis, codes and a session, as charting it would."""
    _session_of_c(engine, schema, pid, visit)
    with engine.begin() as conn:
        _scoped(conn, schema, _C)
        conn.execute(
            text(
                "UPDATE appointments SET diagnosis_codes = CAST(:d AS jsonb),"
                " service_code = '90837', unit_count = 1 WHERE id = :a"
            ),
            {"d": f'["{_DIAGNOSIS}"]', "a": visit},
        )


def _session_of_c(engine: Engine, schema: str, pid: str, visit: str | None = None) -> str:
    """A session of C's with the client, linked to *visit* when given."""
    session_id = str(uuid.uuid4())
    with engine.begin() as conn:
        _scoped(conn, schema, _C)
        conn.execute(
            text(
                "INSERT INTO therapy_sessions (id, user_id, patient_id, session_date,"
                " session_number, status, transcript, created_at) VALUES (CAST(:s AS uuid),"
                " CAST(:u AS uuid), CAST(:p AS uuid), now(), 1, 'scheduled',"
                " CAST(:t AS jsonb), now())"
            ),
            {"s": session_id, "u": _C, "p": pid, "t": '{"format": "txt", "content": ""}'},
        )
        if visit is not None:
            conn.execute(
                text("UPDATE appointments SET session_id = :s WHERE id = :a"),
                {"s": session_id, "a": visit},
            )
    return session_id


#: 10am with no offset, and what it is on a calendar kept in Los Angeles.
WALL_CLOCK_TEN = {"start_at": "2027-01-15T10:00:00", "end_at": "2027-01-15T10:50:00"}
TEN_IN_LOS_ANGELES = datetime(2027, 1, 15, 18, tzinfo=UTC)


@contextmanager
def in_los_angeles(engine: Engine, clinician: str) -> Iterator[None]:
    """*clinician*'s calendar kept in Los Angeles, a zone no caller here chose."""
    from app.db.platform_models import PlatformUserPreferencesRow
    from sqlalchemy.orm import Session as OrmSession

    with OrmSession(engine) as session:
        session.merge(
            PlatformUserPreferencesRow(
                user_id=clinician, preferences={"timezone": "America/Los_Angeles"}
            )
        )
        session.commit()
    try:
        yield
    finally:
        with OrmSession(engine) as session:
            session.query(PlatformUserPreferencesRow).filter_by(user_id=clinician).delete()
            session.commit()


@pytest.fixture
def client_of_c(engine: Engine, practice: tuple[str, str], joiners: None) -> str:
    return removal._chart(engine, practice[1], _C, "Fran")


class TestBookingForAColleague:
    @_SCHEDULERS
    def test_a_scheduler_books_on_cs_calendar_and_c_sees_it(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        client_of_c: str,
        who: str,
    ) -> None:
        body = _slot() | {"patient_id": client_of_c, "clinician_id": _C}
        response = _as(api, acting, who).post("/api/appointments", json=body)

        assert response.status_code == 201, response.text
        booked = response.json()
        assert (booked["user_id"], booked["patient_name"]) == (_C, "Fran Client")
        assert _rows(engine, practice[1], client_of_c) == [(_C, "confirmed")]
        assert _created_by(engine, practice[1], booked["id"]) == [who]
        assert booked["id"] in _calendar(_as(api, acting, _C))
        assert booked["id"] not in _calendar(_as(api, acting, who))

    @_SCHEDULERS
    def test_a_scheduler_reads_cs_calendar_without_session_status(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        client_of_c: str,
        who: str,
    ) -> None:
        body = _slot() | {"patient_id": client_of_c}
        booked = _as(api, acting, _C).post("/api/appointments", json=body).json()
        _session_of_c(engine, practice[1], client_of_c, booked["id"])
        assert _calendar(_as(api, acting, _C))[booked["id"]]["session_status"] == "scheduled"

        listed = _calendar(_as(api, acting, who), clinician_id=_C)

        assert listed[booked["id"]]["patient_name"] == "Fran Client"
        assert "session_status" not in listed[booked["id"]]

    @_SCHEDULERS
    def test_a_colleagues_calendar_answers_without_the_chart(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        client_of_c: str,
        who: str,
    ) -> None:
        body = _slot() | {"patient_id": client_of_c, "clinician_id": _C, "notes": _NOTE}
        booking = _as(api, acting, who).post("/api/appointments", json=body)
        assert booking.status_code == 201, booking.text
        visit = booking.json()["id"]
        _chart_the_visit(engine, practice[1], client_of_c, visit)
        own = _calendar(_as(api, acting, _C))[visit]
        assert (own["notes"], own["diagnosis_codes"]) == (_NOTE, [_DIAGNOSIS])

        listing = _as(api, acting, who).get(
            "/api/appointments", params=_window() | {"clinician_id": _C}
        )

        assert set(booking.json()) == _CALENDAR_KEYS
        assert {frozenset(a) for a in listing.json()["data"]} == {frozenset(_CALENDAR_KEYS)}
        assert visit in {a["id"] for a in listing.json()["data"]}
        leaked = [v for v in (_NOTE, _DIAGNOSIS) if v in booking.text + listing.text]
        assert leaked == []

    @pytest.mark.parametrize("who", [_E, _STAFF_BILLER], ids=["clinician_no_role", "biller"])
    def test_anyone_else_gets_403_and_nothing_is_written(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        client_of_c: str,
        who: str,
    ) -> None:
        caller = _as(api, acting, who)
        body = _slot() | {"patient_id": client_of_c, "clinician_id": _C}

        booking = caller.post("/api/appointments", json=body)
        listing = _as(api, acting, who).get(
            "/api/appointments", params=_window() | {"clinician_id": _C}
        )

        assert [booking.status_code, listing.status_code] == [403, 403]
        assert _rows(engine, practice[1], client_of_c) == []

    def test_a_staff_member_books_only_for_a_clinician_of_the_practice(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        client_of_c: str,
    ) -> None:
        caller = _as(api, acting, _FRONT_DESK)
        body = _slot() | {"patient_id": client_of_c}
        named = {"named self": _FRONT_DESK, "staff": _STAFF_BILLER, "stranger": str(uuid.uuid4())}
        answers = {"own calendar": caller.post("/api/appointments", json=body)} | {
            case: caller.post("/api/appointments", json=body | {"clinician_id": clinician})
            for case, clinician in named.items()
        }

        codes = {k: (r.status_code, r.json()["error"]["code"]) for k, r in answers.items()}
        assert codes == {
            "own calendar": (403, "NOT_A_CLINICIAN"),
            "named self": (403, "NOT_A_CLINICIAN"),
            "staff": (404, "NO_CLINICIAN"),
            "stranger": (404, "NO_CLINICIAN"),
        }
        assert _rows(engine, practice[1], client_of_c) == []

    def test_a_client_the_colleague_does_not_see_is_404(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        client_of_c: str,
    ) -> None:
        body = _slot() | {"patient_id": client_of_c, "clinician_id": _D}

        response = _as(api, acting, _FRONT_DESK).post("/api/appointments", json=body)

        assert response.status_code == 404, response.text
        assert _rows(engine, practice[1], client_of_c) == []

    def test_a_time_without_an_offset_is_the_colleagues_wall_clock(
        self, api: TestClient, acting: dict[str, str], engine: Engine, practice: tuple[str, str]
    ) -> None:
        client_of_d = removal._chart(engine, practice[1], _D, "Dana")
        with in_los_angeles(engine, _D):
            body = _slot() | {"patient_id": client_of_d, "clinician_id": _D} | WALL_CLOCK_TEN
            response = _as(api, acting, _FRONT_DESK).post("/api/appointments", json=body)

        assert response.status_code == 201, response.text
        assert datetime.fromisoformat(response.json()["start_at"]) == TEN_IN_LOS_ANGELES


def test_the_front_desk_opens_none_of_the_chart(
    api: TestClient,
    acting: dict[str, str],
    engine: Engine,
    practice: tuple[str, str],
    client_of_c: str,
) -> None:
    session_id = _session_of_c(engine, practice[1], client_of_c)
    chart = (
        f"/api/patients/{client_of_c}",
        f"/api/patients/{client_of_c}/notes",
        f"/api/sessions/{session_id}",
        f"/api/patients/{client_of_c}/documents",
        f"/api/patients/{client_of_c}/problems",
        f"/api/patients/{client_of_c}/intake-submissions",
        f"/api/patients/{client_of_c}/intake-assignments",
    )
    assert _as(api, acting, _C).get(chart[2]).status_code == 200

    caller = _as(api, acting, _FRONT_DESK)
    refused = {path: caller.get(path).status_code for path in chart}

    assert {path: code in {403, 404} for path, code in refused.items()} == dict.fromkeys(
        chart, True
    )


def test_the_front_desk_acts_on_a_removed_clinicians_appointments(
    api: TestClient,
    acting: dict[str, str],
    engine: Engine,
    joiners: None,
    removed: dict[str, Any],
) -> None:
    listed = removed_tests._listed(api, acting, _FRONT_DESK, removed)
    assert [a["id"] for a in listed] == [removed["upcoming"]]

    path = f"/api/practice/members/removed-appointments/{removed['upcoming']}/reassign"
    response = _as(api, acting, _FRONT_DESK).post(path, json={"clinician_id": _C})

    assert response.status_code == 200, response.text
    original = removed_tests._row(engine, removed["schema"], _C, removed["upcoming"])
    assert (original["status"], original["cancelled_by_id"]) == ("cancelled", _FRONT_DESK)
