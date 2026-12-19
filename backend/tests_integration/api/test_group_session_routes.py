# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Running one group meeting on the real stack under row-level security.

What each test would catch: Everyone is here overwriting a mark already made
(an Absent, or a client's own excuse from the portal); a session ended with a
member unmarked; a late arrival with no time; an owner who treats nobody unable
to take the roll; an ended meeting reopened, or showing who joined after it; an
unaudited view, start or end; and a clinician outside the group reaching a meeting.
"""

from __future__ import annotations

import uuid
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import text

from tests_integration.api import test_groups_routes as groups
from tests_integration.api import test_patient_clinicians_routes as practice
from tests_integration.api.test_coverage import _scoped

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

pytestmark = practice.pytestmark
tenant_schema = practice.tenant_schema
_OWNER, _A, _B, _C = practice._OWNER, practice._A, practice._B, practice._C
_CLINICIANS = practice._CLINICIANS  # read by the api conftest's acting


def _meeting(api: TestClient, acting: dict[str, str], hour: int, members: list[str]) -> str:
    """A group A leads at *hour* with *members*; its first meeting's path."""
    group = groups._create(
        api, acting, _A, start_time=f"{hour:02}:00", starts_on=groups._NEXT_WEEK.isoformat()
    )
    for pid in members:
        groups._add(api, group["id"], pid)
    start = datetime.combine(groups._NEXT_WEEK, time(0), tzinfo=groups._NY)
    params = {"start": start.isoformat(), "end": (start + timedelta(days=1)).isoformat()}
    listed = api.get("/api/groups/sessions", params=params).json()["sessions"]
    (sid,) = [s["id"] for s in listed if s["group_id"] == group["id"]]
    return f"/api/groups/{group['id']}/sessions/{sid}"


def _marks(api: TestClient, path: str) -> dict[str, str | None]:
    response = api.get(path)
    assert response.status_code == 200, response.text
    return {m["patient_id"]: m["status"] for m in response.json()["members"]}


def _group_audit(engine: Engine, schema: str, action: str, path: str) -> list[dict]:
    """The *action* rows A can read about the group of the meeting at *path*."""
    with engine.begin() as conn:
        _scoped(conn, schema, _A)
        rows = conn.execute(
            text(
                "SELECT changes FROM audit_logs WHERE action = :a AND resource_id = :g "
                "ORDER BY timestamp"
            ),
            {"a": action, "g": path.split("/")[3]},
        )
        return [row[0] for row in rows]


def _excused_in_portal(engine: Engine, schema: str, path: str, pid: str) -> None:
    with engine.begin() as conn:
        _scoped(conn, schema, _A)
        conn.execute(
            text(
                "INSERT INTO group_attendance (group_session_id, patient_id, status, "
                "excused_source, marked_at) VALUES (CAST(:s AS uuid), CAST(:p AS uuid), "
                "'excused', 'portal', now())"
            ),
            {"s": path.rsplit("/", 1)[1], "p": pid},
        )


class TestTakingTheRoll:
    def test_everyone_here_fills_only_the_unmarked(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        came, stayed_away, excused = groups._clients(engine, tenant_schema, 3)
        path = _meeting(api, acting, 10, [came, stayed_away, excused])
        _excused_in_portal(engine, tenant_schema, path, excused)

        before = api.get(path).json()
        assert before["status"] == "scheduled"
        portal = next(m for m in before["members"] if m["patient_id"] == excused)
        assert (portal["status"], portal["excused_source"]) == ("excused", "portal")

        assert api.post(f"{path}/start").json()["status"] == "in_progress"
        absent = api.put(f"{path}/attendance/{stayed_away}", json={"status": "absent"})
        assert absent.status_code == 200, absent.text

        # The owner treats none of them, yet takes the roll through the group's leader.
        acting["id"] = _OWNER
        here = api.post(f"{path}/everyone-here")
        assert here.status_code == 200, here.text
        assert {m["patient_id"]: m["status"] for m in here.json()["members"]} == {
            came: "present",
            stayed_away: "absent",
            excused: "excused",
        }
        portal = next(m for m in here.json()["members"] if m["patient_id"] == excused)
        assert portal["excused_source"] == "portal"
        marked = practice._audit(engine, tenant_schema, _OWNER, "group_attendance_marked", came)
        assert [(str(r["user_id"]), r["changes"]["status"]) for r in marked] == [
            (_OWNER, "present")
        ]
        absent_audit = practice._audit(
            engine, tenant_schema, _A, "group_attendance_marked", stayed_away
        )
        assert [(str(r["user_id"]), r["changes"]) for r in absent_audit] == [
            (_A, {"group_session_id": path.rsplit("/", 1)[1], "status": "absent"})
        ]

        ended = api.post(f"{path}/end")
        assert ended.status_code == 200, ended.text
        assert ended.json()["status"] == "ended"
        late = api.put(f"{path}/attendance/{came}", json={"status": "late"})
        assert late.status_code == 409
        assert late.json()["error"]["code"] == "SESSION_CLOSED"

    def test_end_is_refused_while_anyone_is_unmarked_naming_them(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        late, unmarked = groups._clients(engine, tenant_schema, 2)
        path = _meeting(api, acting, 11, [late, unmarked])
        early = api.post(f"{path}/end")
        assert early.status_code == 409
        assert early.json()["error"]["code"] == "SESSION_NOT_STARTED"

        api.post(f"{path}/start")
        marked = api.put(f"{path}/attendance/{late}", json={"status": "late"}).json()
        arrived = next(m for m in marked["members"] if m["patient_id"] == late)["arrived_at"]
        assert arrived is not None
        again = api.put(f"{path}/attendance/{late}", json={"status": "late"}).json()
        assert next(m for m in again["members"] if m["patient_id"] == late)["arrived_at"] == (
            arrived
        )

        refused = api.post(f"{path}/end")
        assert refused.status_code == 409, refused.text
        error = refused.json()["error"]
        assert error["code"] == "ATTENDANCE_INCOMPLETE"
        assert error["details"]["unmarked"] == [{"patient_id": unmarked, "name": "Member1 Member"}]
        assert "Member1 Member" in error["message"]
        assert api.get(path).json()["status"] == "in_progress"

        present = api.put(f"{path}/attendance/{late}", json={"status": "present"}).json()
        assert next(m for m in present["members"] if m["patient_id"] == late)["arrived_at"] is None
        excused = api.put(f"{path}/attendance/{unmarked}", json={"status": "excused"}).json()
        by_leader = next(m for m in excused["members"] if m["patient_id"] == unmarked)
        assert by_leader["excused_source"] == "clinician"
        assert _marks(api, path) == {late: "present", unmarked: "excused"}
        assert api.post(f"{path}/end").json()["status"] == "ended"

    def test_only_a_member_can_be_marked(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        member, outsider = groups._clients(engine, tenant_schema, 2)
        path = _meeting(api, acting, 13, [member])
        refused = api.put(f"{path}/attendance/{outsider}", json={"status": "present"})
        assert refused.status_code == 404
        assert refused.json()["error"]["code"] == "NOT_A_MEMBER"
        assert api.put(f"{path}/attendance/{member}", json={"status": "gone"}).status_code == 422
        assert _marks(api, path) == {member: None}


class TestAfterTheMeeting:
    def test_the_roll_keeps_who_left_and_an_ended_one_stays_as_it_was(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        stays, leaves, joins_later = groups._clients(engine, tenant_schema, 3)
        path = _meeting(api, acting, 15, [stays, leaves])
        gid = path.split("/")[3]
        api.post(f"{path}/start")
        api.put(f"{path}/attendance/{leaves}", json={"status": "absent"})
        assert api.delete(f"/api/groups/{gid}/members/{leaves}").status_code == 200
        assert _marks(api, path) == {stays: None, leaves: "absent"}

        api.post(f"{path}/everyone-here")
        assert api.post(f"{path}/end").json()["status"] == "ended"
        groups._add(api, gid, joins_later)
        assert _marks(api, path) == {stays: "present", leaves: "absent"}

        closed = api.post(f"{path}/everyone-here")
        assert (closed.status_code, closed.json()["error"]["code"]) == (409, "SESSION_CLOSED")
        reopened = api.post(f"{path}/start")
        assert (reopened.status_code, reopened.json()["error"]["code"]) == (
            409,
            "SESSION_NOT_SCHEDULED",
        )
        assert api.get(path).json()["status"] == "ended"
        assert _marks(api, path) == {stays: "present", leaves: "absent"}

    def test_viewing_is_audited_and_start_and_end_once_each(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        (pid,) = groups._clients(engine, tenant_schema, 1)
        path = _meeting(api, acting, 16, [pid])
        sid = path.rsplit("/", 1)[1]
        api.get(path)
        for _ in range(2):
            assert api.post(f"{path}/start").status_code == 200
        api.put(f"{path}/attendance/{pid}", json={"status": "present"})
        for _ in range(2):
            assert api.post(f"{path}/end").status_code == 200

        viewed = _group_audit(engine, tenant_schema, "group_viewed", path)
        assert {"group_session_id": sid, "patient_ids": [pid]} in viewed
        updated = _group_audit(engine, tenant_schema, "group_updated", path)
        assert [c["status"] for c in updated if c.get("group_session_id") == sid] == [
            "in_progress",
            "ended",
        ]


class TestWhoMay:
    def test_a_clinician_outside_the_group_reaches_none_of_it(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        (pid,) = groups._clients(engine, tenant_schema, 1)
        path = _meeting(api, acting, 14, [pid])
        gid = path.split("/")[3]
        made_up = f"/api/groups/{gid}/sessions/{uuid.uuid4()}"

        acting["id"] = _C
        for target in (path, made_up):
            attempts = (
                api.get(target),
                api.post(f"{target}/start"),
                api.put(f"{target}/attendance/{pid}", json={"status": "absent"}),
                api.post(f"{target}/everyone-here"),
                api.post(f"{target}/end"),
            )
            assert [r.status_code for r in attempts] == [404] * 5
        acting["id"] = _A
        assert api.get(path).json()["status"] == "scheduled"
        assert _marks(api, path) == {pid: None}
