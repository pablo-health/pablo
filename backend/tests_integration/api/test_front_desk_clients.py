# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The front desk's client directory, new clients, and moving or cancelling a colleague's visit.

The practice and staff members of ``test_front_desk_scheduling``, on the real
stack as the app's NOBYPASSRLS role.

What each test would catch: a directory carrying anything past name, date of
birth, email and phone, out of name order, or open to someone who does not
schedule for the practice; a client made for a colleague who does not hold it, or held by the
front desk too, or given a rate by the front desk; a reschedule or cancel of
a colleague's visit that misses their calendar, zone, calendar connection or
video service, is recorded as theirs, or is open to anyone else; and the
front desk writing a visit's billing code, note or status.

Run: ``make test-integration``.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

import pytest
from app.routes import scheduling as scheduling_routes
from sqlalchemy import text

from tests_integration.api import test_front_desk_scheduling as desk
from tests_integration.api.test_coverage import _scoped
from tests_integration.api.test_practice_roles_routes import _as

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

pytestmark = desk.pytestmark

practice = desk.practice
acting = desk.acting
joiners = desk.joiners
leavers = desk.leavers
client_of_c = desk.client_of_c

_C, _E = desk._C, desk._E
_FRONT_DESK, _STAFF_BILLER = desk._FRONT_DESK, desk._STAFF_BILLER
_OUTSIDERS = pytest.mark.parametrize("who", [_E, _STAFF_BILLER], ids=["clinician", "biller"])
_NEW_CLIENT = {
    "first_name": "Gale",
    "last_name": "Booked",
    "date_of_birth": "1990-04-02",
    "email": "gale@example.com",
    "phone": "(555) 555-0142",
    "address_line1": "1 Main St",
}


def _actors(engine: Engine, schema: str, resource_id: str, action: str) -> list[str]:
    with engine.connect() as conn:
        conn.execute(text("SET LOCAL app.allow_audit_purge = 'on'"))
        rows = conn.execute(
            text(
                f"SELECT user_id FROM {schema}.audit_logs"  # noqa: S608 — schema name
                " WHERE resource_id = :r AND action = :a"
            ),
            {"r": resource_id, "a": action},
        )
        return [str(row[0]) for row in rows]


def _grants(engine: Engine, schema: str, pid: str) -> list[tuple[str, str]]:
    with engine.begin() as conn:
        _scoped(conn, schema, _C)
        rows = conn.execute(
            text("SELECT user_id::text, role FROM patient_clinicians WHERE patient_id = :p"),
            {"p": pid},
        )
        return sorted(tuple(row) for row in rows)


def _visit(engine: Engine, schema: str, appointment_id: str) -> dict[str, Any]:
    with engine.begin() as conn:
        _scoped(conn, schema, _C)
        row = conn.execute(
            text(
                "SELECT user_id::text, status, start_at, service_code, notes, note_type,"
                " patient_id::text, diagnosis_codes, session_id::text, cancelled_by_id::text"
                " FROM appointments"
                " WHERE id = :a"
            ),
            {"a": appointment_id},
        ).one()
        return dict(row._mapping)


def _booked_by_c(api: TestClient, acting: dict[str, str], client: str) -> dict[str, Any]:
    response = _as(api, acting, _C).post(
        "/api/appointments", json=desk._slot() | {"patient_id": client}
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


class TestTheDirectory:
    def test_the_front_desk_reads_name_birth_date_email_and_phone_only(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        joiners: None,
    ) -> None:
        made = _as(api, acting, _C).post("/api/patients", json=_NEW_CLIENT)
        assert made.status_code == 201, made.text

        response = _as(api, acting, _FRONT_DESK).get("/api/practice/clients")

        assert response.status_code == 200, response.text
        row = next(c for c in response.json()["clients"] if c["id"] == made.json()["id"])
        assert row == {
            "id": made.json()["id"],
            "first_name": "Gale",
            "last_name": "Booked",
            "date_of_birth": "1990-04-02",
            "email": "gale@example.com",
            "phone": "+15555550142",
            "clinician_ids": [_C],
        }
        with engine.connect() as conn:
            conn.execute(text("SET LOCAL app.allow_audit_purge = 'on'"))
            named = conn.execute(
                text(
                    f"SELECT changes -> 'patient_ids' ? :p FROM {practice[1]}.audit_logs"  # noqa: S608 — schema name
                    " WHERE resource_id = 'practice_client_directory' AND user_id = :u"
                ),
                {"p": made.json()["id"], "u": _FRONT_DESK},
            ).scalars()
            assert True in set(named)

    def test_clients_come_by_last_then_first_name(
        self, api: TestClient, acting: dict[str, str], joiners: None
    ) -> None:
        names = [("Ann", "zorn"), ("Bea", "Abbot"), ("abe", "Abbot")]
        made = {}
        for first, last in names:
            body = {"first_name": first, "last_name": last, "date_of_birth": "1990-04-02"}
            response = _as(api, acting, _C).post("/api/patients", json=body)
            assert response.status_code == 201, response.text
            made[response.json()["id"]] = first

        listed = _as(api, acting, _FRONT_DESK).get("/api/practice/clients").json()["clients"]

        assert [made[c["id"]] for c in listed if c["id"] in made] == ["abe", "Bea", "Ann"]

    @_OUTSIDERS
    def test_anyone_who_does_not_schedule_gets_403(
        self, api: TestClient, acting: dict[str, str], joiners: None, who: str
    ) -> None:
        assert _as(api, acting, who).get("/api/practice/clients").status_code == 403


class TestANewClientForAColleague:
    def test_the_colleague_holds_it_and_the_front_desk_does_not(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        joiners: None,
    ) -> None:
        caller = _as(api, acting, _FRONT_DESK)
        response = caller.post("/api/patients", json=_NEW_CLIENT | {"clinician_id": _C})

        assert response.status_code == 201, response.text
        pid = response.json()["id"]
        assert _grants(engine, practice[1], pid) == [(_C, "primary")]
        assert _actors(engine, practice[1], pid, "patient_created") == [_FRONT_DESK]
        assert caller.get(f"/api/patients/{pid}").status_code == 404
        seen = _as(api, acting, _C).get("/api/patients", params={"search": "Booked"})
        assert pid in {p["id"] for p in seen.json()["data"]}

    @pytest.mark.parametrize(
        "rate",
        [{"rate_cents": 0}, {"sliding_scale_note": "half"}, {"pays_without_insurance": True}],
        ids=["rate", "sliding_scale", "self_pay"],
    )
    def test_a_rate_is_the_colleagues_to_set(
        self, api: TestClient, acting: dict[str, str], joiners: None, rate: dict[str, Any]
    ) -> None:
        body = _NEW_CLIENT | {"last_name": "Rated", "clinician_id": _C} | rate

        response = _as(api, acting, _FRONT_DESK).post("/api/patients", json=body)

        assert (response.status_code, response.json()["error"]["code"]) == (403, "NOT_YOUR_RATE")
        seen = _as(api, acting, _C).get("/api/patients", params={"search": "Rated"})
        assert seen.json()["data"] == []

    @pytest.mark.parametrize(
        ("who", "named", "code"),
        [(_FRONT_DESK, None, "NOT_A_CLINICIAN"), (_E, _C, "NOT_PRACTICE_ADMIN")],
        ids=["front_desk_for_self", "clinician_for_a_colleague"],
    )
    def test_anyone_else_is_refused(
        self,
        api: TestClient,
        acting: dict[str, str],
        joiners: None,
        who: str,
        named: str | None,
        code: str,
    ) -> None:
        body = _NEW_CLIENT | {"last_name": "Refused", "clinician_id": named}

        response = _as(api, acting, who).post("/api/patients", json=body)

        assert (response.status_code, response.json()["error"]["code"]) == (403, code)
        seen = _as(api, acting, _C).get("/api/patients", params={"search": "Refused"})
        assert seen.json()["data"] == []


class TestMovingAndCancellingAColleaguesVisit:
    def test_the_front_desk_moves_cs_visit_on_cs_calendar(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        client_of_c: str,
    ) -> None:
        booked = _booked_by_c(api, acting, client_of_c)
        moved = desk._slot()

        response = _as(api, acting, _FRONT_DESK).patch(
            f"/api/appointments/{booked['id']}",
            params={"clinician_id": _C},
            json={k: moved[k] for k in ("start_at", "end_at")},
        )

        assert response.status_code == 200, response.text
        row = _visit(engine, practice[1], booked["id"])
        assert (row["user_id"], row["start_at"]) == (_C, datetime.fromisoformat(moved["start_at"]))
        assert response.json()["patient_name"] == "Fran Client"
        assert _actors(engine, practice[1], booked["id"], "appointment_updated") == [_FRONT_DESK]
        assert booked["id"] in desk._calendar(_as(api, acting, _C))

    @pytest.mark.parametrize(
        "field",
        [
            {"note_type": "soap"},
            {"notes": "desk wrote this"},
            {"note_inputs": {}},
            {"status": "completed"},
        ],
        ids=["note_type", "notes", "note_inputs", "status"],
    )
    def test_the_note_and_status_are_the_colleagues_to_set(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        client_of_c: str,
        field: dict[str, Any],
    ) -> None:
        body = desk._slot() | {"patient_id": client_of_c, "notes": desk._NOTE, "note_type": "dap"}
        booked = _as(api, acting, _C).post("/api/appointments", json=body)
        assert booked.status_code == 201, booked.text
        before = _visit(engine, practice[1], booked.json()["id"])
        moved = {k: desk._slot()[k] for k in ("start_at", "end_at")}

        response = _as(api, acting, _FRONT_DESK).patch(
            f"/api/appointments/{booked.json()['id']}",
            params={"clinician_id": _C},
            json=moved | field,
        )

        assert (response.status_code, response.json()["error"]["code"]) == (
            403,
            "NOT_YOUR_VISIT_FIELD",
        )
        assert _visit(engine, practice[1], booked.json()["id"]) == before
        assert (before["notes"], before["note_type"]) == (desk._NOTE, "dap")

    def test_the_visits_client_is_the_colleagues_to_set(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        client_of_c: str,
    ) -> None:
        booked = _booked_by_c(api, acting, client_of_c)
        desk._chart_the_visit(engine, practice[1], client_of_c, booked["id"])
        other_client = desk.removal._chart(engine, practice[1], _C, "Gus")
        before = _visit(engine, practice[1], booked["id"])
        path, mine = f"/api/appointments/{booked['id']}", {"clinician_id": _C}
        caller = _as(api, acting, _FRONT_DESK)

        moved = caller.patch(path, params=mine, json={"patient_id": other_client})
        resent = caller.patch(path, params=mine, json={"patient_id": client_of_c})

        assert (moved.status_code, moved.json()["error"]["code"]) == (
            403,
            "NOT_YOUR_VISIT_FIELD",
        )
        assert resent.status_code == 200, resent.text
        assert _visit(engine, practice[1], booked["id"]) == before
        assert (before["patient_id"], before["service_code"]) == (client_of_c, "90837")
        assert (before["diagnosis_codes"], before["session_id"] is not None) == (
            [desk._DIAGNOSIS],
            True,
        )

    def test_an_edit_reads_a_time_in_the_colleagues_zone(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        client_of_c: str,
    ) -> None:
        booked = _booked_by_c(api, acting, client_of_c)

        with desk.in_los_angeles(engine, _C):
            response = _as(api, acting, _FRONT_DESK).patch(
                f"/api/appointments/{booked['id']}",
                params={"clinician_id": _C},
                json=desk.WALL_CLOCK_TEN,
            )

        assert response.status_code == 200, response.text
        start = _visit(engine, practice[1], booked["id"])["start_at"]
        assert start == desk.TEN_IN_LOS_ANGELES

    def test_the_calendar_connection_and_video_service_are_the_colleagues(
        self,
        api: TestClient,
        acting: dict[str, str],
        client_of_c: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ran_as: list[tuple[str, str]] = []

        def sync(_service: Any, _gcal: Any, user: Any, appt: Any, **_: Any) -> Any:
            ran_as.append(("google sync", user.id))
            return appt

        def recorder(name: str) -> Any:
            return lambda _handle, user, _appt: ran_as.append((name, user.id))

        monkeypatch.setattr(scheduling_routes, "_sync_appointment_to_google", sync)
        monkeypatch.setattr(scheduling_routes, "_release_meeting", recorder("meeting release"))
        monkeypatch.setattr(
            scheduling_routes, "_push_cancellation_to_google", recorder("google delete")
        )
        booked = _booked_by_c(api, acting, client_of_c)
        ran_as.clear()
        path, mine = f"/api/appointments/{booked['id']}", {"clinician_id": _C}
        caller = _as(api, acting, _FRONT_DESK)

        moved = caller.patch(path, params=mine, json={"title": "Moved"})
        cancelled = caller.delete(path, params=mine)

        assert [moved.status_code, cancelled.status_code] == [200, 200], moved.text
        assert ran_as == [("google sync", _C), ("meeting release", _C), ("google delete", _C)]

    def test_the_front_desk_writes_no_billing_code(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        client_of_c: str,
    ) -> None:
        booked = _booked_by_c(api, acting, client_of_c)

        response = _as(api, acting, _FRONT_DESK).patch(
            f"/api/appointments/{booked['id']}",
            params={"clinician_id": _C},
            json={"service_code": "90837"},
        )

        assert response.status_code in {403, 404}, response.text
        assert _visit(engine, practice[1], booked["id"])["service_code"] != "90837"

    def test_the_front_desk_cancels_cs_visit(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        client_of_c: str,
    ) -> None:
        booked = _booked_by_c(api, acting, client_of_c)

        response = _as(api, acting, _FRONT_DESK).delete(
            f"/api/appointments/{booked['id']}", params={"clinician_id": _C}
        )

        assert response.status_code == 200, response.text
        row = _visit(engine, practice[1], booked["id"])
        assert (row["status"], row["cancelled_by_id"]) == ("cancelled", _FRONT_DESK)
        assert _actors(engine, practice[1], booked["id"], "appointment_cancelled") == [_FRONT_DESK]

    def test_moving_and_cancelling_answer_without_the_chart(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        client_of_c: str,
    ) -> None:
        body = desk._slot() | {"patient_id": client_of_c, "notes": desk._NOTE}
        booked = _as(api, acting, _C).post("/api/appointments", json=body).json()
        desk._chart_the_visit(engine, practice[1], client_of_c, booked["id"])
        path, mine = f"/api/appointments/{booked['id']}", {"clinician_id": _C}
        caller = _as(api, acting, _FRONT_DESK)

        moved = caller.patch(path, params=mine, json={"title": "Moved"})
        cancelled = caller.delete(path, params=mine)

        assert [moved.status_code, cancelled.status_code] == [200, 200], moved.text
        assert [set(moved.json()), set(cancelled.json())] == [desk._CALENDAR_KEYS] * 2
        leaked = [v for v in (desk._NOTE, desk._DIAGNOSIS) if v in moved.text + cancelled.text]
        assert leaked == []

    @_OUTSIDERS
    def test_anyone_else_gets_403_and_the_visit_stays(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        client_of_c: str,
        who: str,
    ) -> None:
        booked = _booked_by_c(api, acting, client_of_c)
        path, mine = f"/api/appointments/{booked['id']}", {"clinician_id": _C}
        caller = _as(api, acting, who)

        answers = [
            caller.patch(path, params=mine, json={"title": "Moved"}).status_code,
            caller.delete(path, params=mine).status_code,
        ]

        assert answers == [403, 403]
        row = _visit(engine, practice[1], booked["id"])
        assert row["status"] == "confirmed"
