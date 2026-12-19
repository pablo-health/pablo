# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A group as one member sees it, on their chart and in the portal, under row-level security.

What each test would catch: the chart card missing a mark, showing another
member, or open to a clinician who does not treat the client; a group note
missing from the client's Notes list; a portal response carrying another
member's name or id, or the group's size; "I can't make it" accepted after the
start, over the practice's own mark, in someone else's group, on a time the
group does not meet, or from a single-factor sign-in; and an excuse the
leader's session screen does not show. Then the portal's own filters: a member
who left, an ended group or a cancelled meeting still listed, a meeting past its
start excusable, and an excuse that pins a meeting the leader moved or ended.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from tests_integration.api import test_group_notes_routes as notes
from tests_integration.api import test_groups_routes as groups
from tests_integration.api import test_patient_clinicians_routes as practice
from tests_integration.api.test_coverage import _scoped

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

pytestmark = practice.pytestmark
tenant_schema = practice.tenant_schema
_OWNER, _CLINICIANS = practice._OWNER, practice._CLINICIANS
_A, _B = practice._A, practice._B

_TODAY = datetime.now(groups._NY).date()
# Meets the weekday before today, so two meetings have ended and the next is in six days.
_FIRST = _TODAY - timedelta(days=8)
_PORTAL = "/api/patient/group-sessions"


def _group(api: TestClient, acting: dict[str, str], hour: int, members: list[str]) -> str:
    """A group A leads at *hour*, first meeting eight days ago; its id."""
    group = groups._create(
        api,
        acting,
        _A,
        name=f"Group {hour}",
        weekday=_FIRST.weekday(),
        start_time=f"{hour:02}:00",
        starts_on=_FIRST.isoformat(),
        capacity=9,
    )
    for pid in members:
        groups._add(api, group["id"], pid)
    return group["id"]


def _meetings(api: TestClient, gid: str, start: date, days: int) -> dict[str, str]:
    """The group's meetings from *start* for *days*, as the leader lists them: start to id."""
    begin = datetime.combine(start, time(0), tzinfo=groups._NY)
    params = {"start": begin.isoformat(), "end": (begin + timedelta(days=days)).isoformat()}
    response = api.get("/api/groups/sessions", params=params)
    assert response.status_code == 200, response.text
    return {s["start_at"]: s["id"] for s in response.json()["sessions"] if s["group_id"] == gid}


def _run(api: TestClient, gid: str, sid: str, marks: dict[str, str]) -> None:
    path = f"/api/groups/{gid}/sessions/{sid}"
    assert api.post(f"{path}/start").status_code == 200
    for pid, status in marks.items():
        assert api.put(f"{path}/attendance/{pid}", json={"status": status}).status_code == 200
    assert api.post(f"{path}/end").status_code == 200


def _ran_twice(
    api: TestClient, acting: dict[str, str], engine: Engine, schema: str, hour: int
) -> tuple[str, str, str]:
    """(group, member, other member): two meetings run, member present then excused."""
    member, other = groups._clients(engine, schema, 2)
    gid = _group(api, acting, hour, [member, other])
    first, second = _meetings(api, gid, _FIRST, 8).values()
    _run(api, gid, first, {member: "present", other: "absent"})
    _run(api, gid, second, {member: "excused", other: "present"})
    return gid, member, other


@pytest.fixture
def as_client(fastapi_app: FastAPI, tenant_schema: str) -> Iterator[dict[str, object]]:
    """A portal client: set ``["id"]``, ``["stepped_up"]`` False for one factor."""
    from app.auth.patient_context import AuthStrength, get_patient_context

    from tests_integration.api._patient_client import armed_patient_context, fresh_context_client

    who: dict[str, object] = {"id": None, "stepped_up": True}

    def _context() -> object:
        strength = AuthStrength.STEPPED_UP if who["stepped_up"] else AuthStrength.SINGLE_FACTOR
        return armed_patient_context(tenant_schema, str(who["id"]), strength)

    fastapi_app.dependency_overrides[get_patient_context] = _context
    who["client"] = fresh_context_client(fastapi_app)
    yield who
    fastapi_app.dependency_overrides.pop(get_patient_context, None)


def _portal(as_client: dict[str, object], pid: str) -> dict:
    as_client["id"] = pid
    response = as_client["client"].get(_PORTAL)  # type: ignore[attr-defined]
    assert response.status_code == 200, response.text
    return response.json()


def _excuse(as_client: dict[str, object], pid: str, gid: str, start_at: str) -> object:
    as_client["id"] = pid
    return as_client["client"].post(  # type: ignore[attr-defined]
        f"{_PORTAL}/{gid}/excuse", json={"start_at": start_at}
    )


def _keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


def _excuse_audit(engine: Engine, schema: str, pid: str) -> list[dict]:
    """The portal excuses *pid* made, read as them."""
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {schema}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :p, true)"), {"p": pid})
        rows = conn.execute(
            text(
                "SELECT changes FROM audit_logs WHERE action = 'group_attendance_marked' "
                "AND patient_id = CAST(:p AS uuid) AND user_id = :p"
            ),
            {"p": pid},
        )
        return [row[0] for row in rows]


class TestTheChart:
    def test_the_card_shows_the_group_and_the_clients_marks_only(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        gid, member, other = _ran_twice(api, acting, engine, tenant_schema, 7)
        response = api.get(f"/api/groups/clients/{member}")
        assert response.status_code == 200, response.text
        (card,) = response.json()["groups"]
        assert (card["group_id"], card["name"], card["membership"]) == (gid, "Group 7", "active")
        assert [m["status"] for m in card["recent"]] == ["present", "excused"]
        assert other not in response.text
        assert "Member1" not in response.text
        viewed = practice._audit(engine, tenant_schema, _A, "group_viewed", member)
        assert [r["changes"] for r in viewed] == [{"patient_ids": [member]}]

    def test_a_clinician_who_does_not_treat_the_client_gets_not_found(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        _, member, _ = _ran_twice(api, acting, engine, tenant_schema, 8)
        acting["id"] = _B
        answers = [
            api.get(f"/api/groups/clients/{pid}").json() for pid in (member, str(uuid.uuid4()))
        ]
        assert answers[0]["error"]["code"] == "PATIENT_NOT_FOUND"
        assert answers[0] == answers[1]
        assert practice._audit(engine, tenant_schema, _A, "group_viewed", member) == []

    def test_a_signed_group_note_is_in_the_clients_notes_list(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pid = notes._client(engine, tenant_schema, "Ola", "Ng")
        path = notes._ended(api, acting, 11, {pid: "present"})
        api.put(f"{path}/summary", json=notes._SUMMARY)
        note = notes._save(api, path, pid, notes._lines("Shared a worry log"))
        assert notes._sign(api, path, pid).status_code == 200
        listed = api.get(f"/api/patients/{pid}/notes")
        assert listed.status_code == 200, listed.text
        assert note["note_id"] in [n["id"] for n in listed.json()["data"]]


def _attendance(engine: Engine, schema: str, pid: str) -> int:
    with engine.begin() as conn:
        _scoped(conn, schema, _A)
        return conn.execute(
            text("SELECT count(*) FROM group_attendance WHERE patient_id = CAST(:p AS uuid)"),
            {"p": pid},
        ).scalar_one()


class TestThePortal:
    def test_lists_next_meetings_leaders_and_own_marks_and_nobody_else(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        as_client: dict[str, object],
    ) -> None:
        gid, member, other = _ran_twice(api, acting, engine, tenant_schema, 9)
        view = _portal(as_client, member)
        (group,) = view["groups"]
        assert group["leaders"] == [practice._CLINICIANS[_A][1]]
        assert [m["status"] for m in group["attendance"]] == ["present", "excused"]
        assert [(m["excused"], m["can_excuse"]) for m in group["upcoming"]] == [(False, True)] * 4
        ahead = _meetings(api, gid, _TODAY, 28)
        assert [m["start_at"] for m in group["upcoming"]] == list(ahead)

        assert _keys(view) == {
            "groups",
            "group_id",
            "name",
            "place",
            "room",
            "video_link",
            "leaders",
            "upcoming",
            "attendance",
            "start_at",
            "end_at",
            "excused",
            "can_excuse",
            "status",
        }
        text_of = json.dumps(view)
        for leak in (other, "Member1", "Member0"):
            assert leak not in text_of
        assert _portal(as_client, str(uuid.uuid4())) == {"groups": []}

    def test_i_cant_make_it_marks_excused_and_the_leader_sees_it(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        as_client: dict[str, object],
    ) -> None:
        gid, member, other = _ran_twice(api, acting, engine, tenant_schema, 12)
        upcoming = _portal(as_client, member)["groups"][0]["upcoming"]
        first, second, third = (m["start_at"] for m in upcoming[:3])

        as_client["stepped_up"] = False
        refused = _excuse(as_client, member, gid, first)
        assert (refused.status_code, refused.json()["error"]["code"]) == (403, "STEP_UP_REQUIRED")
        as_client["stepped_up"] = True

        done = _excuse(as_client, member, gid, first)
        assert done.status_code == 204, done.text
        assert _excuse(as_client, member, gid, first).status_code == 204
        after = _portal(as_client, member)["groups"][0]
        assert (after["upcoming"][0]["excused"], after["upcoming"][0]["can_excuse"]) == (
            True,
            False,
        )
        # An excuse for a meeting still to come is not yet attendance.
        assert [m["status"] for m in after["attendance"]] == ["present", "excused"]

        acting["id"] = _A
        sid = _meetings(api, gid, _TODAY, 28)[first]
        roll = api.get(f"/api/groups/{gid}/sessions/{sid}").json()["members"]
        mine = next(m for m in roll if m["patient_id"] == member)
        assert (mine["status"], mine["excused_source"]) == ("excused", "portal")
        assert next(m for m in roll if m["patient_id"] == other)["status"] is None
        assert _excuse_audit(engine, tenant_schema, member) == [
            {"group_session_id": sid, "status": "excused", "source": "portal"}
        ]

        # Started by the leader: the button is gone and the excuse refused.
        second_id = _meetings(api, gid, _TODAY, 28)[second]
        assert api.post(f"/api/groups/{gid}/sessions/{second_id}/start").status_code == 200
        assert not _portal(as_client, member)["groups"][0]["upcoming"][1]["can_excuse"]
        started = _excuse(as_client, member, gid, second)
        assert (started.status_code, started.json()["error"]["code"]) == (409, "SESSION_STARTED")

        # Marked by the practice before the start: theirs stands.
        third_id = _meetings(api, gid, _TODAY, 28)[third]
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            conn.execute(
                text(
                    "INSERT INTO group_attendance (group_session_id, patient_id, status, "
                    "excused_source, marked_by, marked_at) VALUES (CAST(:s AS uuid), "
                    "CAST(:p AS uuid), 'excused', 'clinician', CAST(:a AS uuid), now())"
                ),
                {"s": third_id, "p": member, "a": _A},
            )
        assert _excuse(as_client, member, gid, third).status_code == 204
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            conn.execute(
                text(
                    "UPDATE group_attendance SET status = 'absent', excused_source = NULL "
                    "WHERE group_session_id = CAST(:s AS uuid)"
                ),
                {"s": third_id},
            )
        marked = _excuse(as_client, member, gid, third)
        assert (marked.status_code, marked.json()["error"]["code"]) == (409, "ALREADY_MARKED")
        assert len(_excuse_audit(engine, tenant_schema, member)) == 1

    def test_refuses_a_past_meeting_a_made_up_time_and_another_group(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        as_client: dict[str, object],
    ) -> None:
        gid, member, other = _ran_twice(api, acting, engine, tenant_schema, 13)
        past = next(iter(_meetings(api, gid, _FIRST, 8)))
        ended = _excuse(as_client, member, gid, past)
        assert (ended.status_code, ended.json()["error"]["code"]) == (409, "SESSION_STARTED")

        upcoming = _portal(as_client, member)["groups"][0]["upcoming"][0]["start_at"]
        off = datetime.fromisoformat(upcoming) + timedelta(minutes=5)
        made_up = _excuse(as_client, member, gid, off.isoformat())
        assert (made_up.status_code, made_up.json()["error"]["code"]) == (
            404,
            "GROUP_SESSION_NOT_FOUND",
        )

        elsewhere = _group(api, acting, 14, [other])
        theirs = _excuse(as_client, member, elsewhere, upcoming)
        assert (theirs.status_code, theirs.json()["error"]["code"]) == (404, "GROUP_NOT_FOUND")
        for response in (ended, made_up, theirs):
            assert other not in response.text
            assert "Member1" not in response.text
        assert _excuse_audit(engine, tenant_schema, member) == []

    def test_a_member_who_left_sees_nothing_and_cannot_excuse(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        as_client: dict[str, object],
    ) -> None:
        gid, member, _ = _ran_twice(api, acting, engine, tenant_schema, 19)
        upcoming = _portal(as_client, member)["groups"][0]["upcoming"][0]["start_at"]
        acting["id"] = _A
        assert api.delete(f"/api/groups/{gid}/members/{member}").status_code == 200

        assert _portal(as_client, member) == {"groups": []}
        refused = _excuse(as_client, member, gid, upcoming)
        assert (refused.status_code, refused.json()["error"]["code"]) == (404, "GROUP_NOT_FOUND")
        # A, the client's own clinician, still reads the chart: the card is gone, not hidden.
        card = api.get(f"/api/groups/clients/{member}")
        assert card.status_code == 200, card.text
        assert card.json()["groups"] == []

    def test_an_ended_group_is_not_listed_and_cannot_be_excused(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        as_client: dict[str, object],
    ) -> None:
        gid, member, _ = _ran_twice(api, acting, engine, tenant_schema, 20)
        upcoming = _portal(as_client, member)["groups"][0]["upcoming"][0]["start_at"]
        acting["id"] = _A
        assert api.post(f"/api/groups/{gid}/end").status_code == 200

        assert _portal(as_client, member) == {"groups": []}
        refused = _excuse(as_client, member, gid, upcoming)
        assert (refused.status_code, refused.json()["error"]["code"]) == (404, "GROUP_NOT_FOUND")

    def test_a_cancelled_meeting_is_not_listed_and_cannot_be_excused(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        as_client: dict[str, object],
    ) -> None:
        gid, member, _ = _ran_twice(api, acting, engine, tenant_schema, 10)
        first, *rest = (m["start_at"] for m in _portal(as_client, member)["groups"][0]["upcoming"])
        acting["id"] = _A
        sid = _meetings(api, gid, _TODAY, 28)[first]
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            conn.execute(
                text("UPDATE group_sessions SET status = 'cancelled' WHERE id = CAST(:s AS uuid)"),
                {"s": sid},
            )

        listed = _portal(as_client, member)["groups"][0]["upcoming"]
        assert [m["start_at"] for m in listed] == rest
        refused = _excuse(as_client, member, gid, first)
        assert (refused.status_code, refused.json()["error"]["code"]) == (
            404,
            "GROUP_SESSION_NOT_FOUND",
        )
        assert _attendance(engine, tenant_schema, member) == 2

    def test_a_meeting_past_its_start_is_refused_though_nobody_started_it(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        as_client: dict[str, object],
    ) -> None:
        (member,) = groups._clients(engine, tenant_schema, 1)
        gid = _group(api, acting, 6, [member])
        _, yesterday = _meetings(api, gid, _FIRST, 8)
        refused = _excuse(as_client, member, gid, yesterday)
        assert (refused.status_code, refused.json()["error"]["code"]) == (409, "SESSION_STARTED")
        assert _attendance(engine, tenant_schema, member) == 0

    def test_an_excuse_goes_with_a_meeting_the_leader_moves(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        as_client: dict[str, object],
    ) -> None:
        (member,) = groups._clients(engine, tenant_schema, 1)
        gid = _group(api, acting, 15, [member])
        first = _portal(as_client, member)["groups"][0]["upcoming"][0]["start_at"]
        assert _excuse(as_client, member, gid, first).status_code == 204

        acting["id"] = _A
        moved = api.patch(f"/api/groups/{gid}", json={"start_time": "17:00"})
        assert moved.status_code == 200, moved.text

        ahead = _meetings(api, gid, _TODAY, 28)
        assert len(ahead) == 4
        assert {datetime.fromisoformat(s).astimezone(groups._NY).hour for s in ahead} == {17}
        upcoming = _portal(as_client, member)["groups"][0]["upcoming"]
        assert [m["start_at"] for m in upcoming] == list(ahead)
        assert [(m["excused"], m["can_excuse"]) for m in upcoming] == [(False, True)] * 4
        assert _attendance(engine, tenant_schema, member) == 0

    def test_an_excuse_goes_with_the_meetings_of_an_ended_group(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        as_client: dict[str, object],
    ) -> None:
        (member,) = groups._clients(engine, tenant_schema, 1)
        gid = _group(api, acting, 18, [member])
        first = _portal(as_client, member)["groups"][0]["upcoming"][0]["start_at"]
        assert _excuse(as_client, member, gid, first).status_code == 204
        assert _attendance(engine, tenant_schema, member) == 1

        acting["id"] = _A
        assert api.post(f"/api/groups/{gid}/end").status_code == 200
        assert _attendance(engine, tenant_schema, member) == 0
