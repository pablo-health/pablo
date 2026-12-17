# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The groups API on the real stack under row-level security.

The practice of ``test_patient_clinicians_routes``: an owner who treats nobody,
clinicians A, B and C. Clients are A's. What each test would catch: wrong
defaults; a full group overfilled or its waitlist skipped; meetings written
twice or at the wrong local hour; a leader double-booked either way round; a
leader left without access to a member, or a group ending a grant it did not
give; and a clinician outside the group reading its roster.
"""

from __future__ import annotations

import uuid
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from sqlalchemy import text

from tests_integration.api import test_patient_clinicians_routes as practice
from tests_integration.api.test_coverage import _scoped

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

pytestmark = practice.pytestmark
tenant_schema = practice.tenant_schema
_OWNER, _A, _B, _C = practice._OWNER, practice._A, practice._B, practice._C
_CLINICIANS = practice._CLINICIANS  # read by the api conftest's acting

_NY = ZoneInfo("America/New_York")
_NEXT_WEEK = datetime.now(_NY).date() + timedelta(days=7)


def _clients(engine: Engine, schema: str, count: int) -> list[str]:
    """*count* new clients whose primary clinician is A."""
    ids = [str(uuid.uuid4()) for _ in range(count)]
    with engine.begin() as conn:
        _scoped(conn, schema, _A)
        for n, pid in enumerate(ids):
            conn.execute(
                text(
                    "INSERT INTO patients (id, first_name, last_name, first_name_lower, "
                    "last_name_lower, status, session_count, created_at, updated_at) VALUES "
                    "(CAST(:p AS uuid), :f, 'Member', lower(:f), 'member', 'active', 0, now(), "
                    "now())"
                ),
                {"p": pid, "f": f"Member{n}"},
            )
            conn.execute(
                text(
                    "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role) "
                    "VALUES (CAST(:p AS uuid), :u, :u, 'primary')"
                ),
                {"p": pid, "u": _A},
            )
    return ids


def _create(api: TestClient, acting: dict[str, str], who: str, **fields: object) -> dict:
    acting["id"] = who
    body = {"name": "Tuesday group", "weekday": _NEXT_WEEK.weekday(), "start_time": "18:00"}
    response = api.post("/api/groups", json=body | fields)
    assert response.status_code == 201, response.text
    return response.json()


def _add(api: TestClient, gid: str, pid: str) -> dict:
    response = api.post(f"/api/groups/{gid}/members", json={"patient_id": pid})
    assert response.status_code == 200, response.text
    return response.json()


def _three_weeks(api: TestClient, gid: str) -> list[str]:
    """The group's meeting starts listed for the three weeks from next week."""
    start = datetime.combine(_NEXT_WEEK, time(0), tzinfo=_NY)
    params = {"start": start.isoformat(), "end": (start + timedelta(days=21)).isoformat()}
    response = api.get("/api/groups/sessions", params=params)
    assert response.status_code == 200, response.text
    return [s["start_at"] for s in response.json()["sessions"] if s["group_id"] == gid]


def _co_treated_by_b(api: TestClient, acting: dict[str, str], engine: Engine, schema: str) -> str:
    """A new client of A's whom B co-treats."""
    (pid,) = _clients(engine, schema, 1)
    acting["id"] = _A
    shared = api.put(f"/api/patients/{pid}/clinicians/{_B}", json={"role": "co_treating"})
    assert shared.status_code == 200, shared.text
    return pid


def _ids(people: list[dict]) -> list[str]:
    return [p["patient_id"] for p in people]


def _grant(engine: Engine, schema: str, who: str, pid: str) -> tuple[str, str] | None:
    """*who*'s grant in force on the client, as (role, granted_by)."""
    with engine.begin() as conn:
        _scoped(conn, schema, who)
        row = conn.execute(
            text(
                "SELECT role, granted_by FROM patient_clinicians "
                "WHERE patient_id = CAST(:p AS uuid) AND user_id = CAST(:u AS uuid) "
                "AND (expires_at IS NULL OR expires_at > now())"
            ),
            {"p": pid, "u": who},
        ).first()
    return (row[0], str(row[1])) if row else None


class TestSetUp:
    def test_create_fills_the_defaults(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        group = _create(api, acting, _A)
        assert {k: group[k] for k in ("kind", "capacity", "duration_minutes", "place")} == {
            "kind": "therapy",
            "capacity": 8,
            "duration_minutes": 90,
            "place": "in_person",
        }
        assert group["note_shape"] == "summary_and_member_note"
        assert group["fee_cents"] == 0
        assert group["status"] == "active"
        assert [(lead["user_id"], lead["role"]) for lead in group["leaders"]] == [(_A, "lead")]
        assert group["roster"] == group["waitlist"] == []

        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            conn.execute(
                text(
                    "INSERT INTO appointment_types (id, user_id, name, default_fee_cents, cpt) "
                    "VALUES (gen_random_uuid(), CAST(:u AS uuid), 'Group', 4500, '90853')"
                ),
                {"u": _A},
            )
        education = _create(api, acting, _A, kind="education")
        assert education["fee_cents"] == 4500
        assert education["note_shape"] == "summary_and_attendance"

    def test_ending_a_group_stops_new_members(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        group = _create(api, acting, _A)
        ended = api.post(f"/api/groups/{group['id']}/end")
        assert ended.status_code == 200, ended.text
        assert ended.json()["status"] == "ended"
        (pid,) = _clients(engine, tenant_schema, 1)
        refused = api.post(f"/api/groups/{group['id']}/members", json={"patient_id": pid})
        assert refused.status_code == 409


class TestMembers:
    def test_a_full_group_waitlists_and_a_leaver_lets_the_first_in(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        one, two, three = _clients(engine, tenant_schema, 3)
        gid = _create(api, acting, _A, capacity=1)["id"]
        assert _ids(_add(api, gid, one)["roster"]) == [one]
        assert _ids(_add(api, gid, two)["waitlist"]) == [two]
        after = _add(api, gid, three)
        assert [(w["patient_id"], w["position"]) for w in after["waitlist"]] == [
            (two, 1),
            (three, 2),
        ]

        left = api.delete(f"/api/groups/{gid}/members/{one}")
        assert left.status_code == 200, left.text
        assert _ids(left.json()["roster"]) == [two]
        assert _ids(left.json()["waitlist"]) == [three]

    def test_raising_the_size_moves_the_waitlist_up_in_order(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        one, two, three = _clients(engine, tenant_schema, 3)
        gid = _create(api, acting, _A, capacity=1)["id"]
        for pid in (one, two, three):
            _add(api, gid, pid)
        raised = api.patch(f"/api/groups/{gid}", json={"capacity": 2})
        assert raised.status_code == 200, raised.text
        assert _ids(raised.json()["roster"]) == [one, two]
        assert _ids(raised.json()["waitlist"]) == [three]


class TestMeetings:
    def test_meetings_are_written_once_at_the_same_local_hour_across_dst(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        # Tuesdays 6pm New York (the default zone); DST ends Sunday 2026-11-01.
        group = _create(api, acting, _A, weekday=1, starts_on="2026-10-20", ends_on="2026-11-10")
        params = {"start": "2026-10-19T00:00:00Z", "end": "2026-11-16T00:00:00Z"}
        first = api.get("/api/groups/sessions", params=params)
        assert first.status_code == 200, first.text
        mine = [s for s in first.json()["sessions"] if s["group_id"] == group["id"]]
        assert [s["start_at"][:16] for s in mine] == [
            "2026-10-20T22:00",
            "2026-10-27T22:00",
            "2026-11-03T23:00",
            "2026-11-10T23:00",
        ]
        again = api.get("/api/groups/sessions", params=params).json()["sessions"]
        assert [s["id"] for s in again if s["group_id"] == group["id"]] == [s["id"] for s in mine]
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            count = conn.execute(
                text("SELECT count(*) FROM group_sessions WHERE group_id = CAST(:g AS uuid)"),
                {"g": group["id"]},
            ).scalar_one()
        assert count == 4

    def test_today_lists_the_meeting_and_the_group_names_its_zone(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        group = _create(api, acting, _A, starts_on=_NEXT_WEEK.isoformat())
        assert group["time_zone"] == "America/New_York"
        day = datetime.combine(_NEXT_WEEK, time(0), tzinfo=_NY)
        params = {
            "today_start": day.isoformat(),
            "today_end": (day + timedelta(days=1)).isoformat(),
            "week_start": (day + timedelta(days=1)).isoformat(),
            "week_end": (day + timedelta(days=7)).isoformat(),
        }
        summary = api.get("/api/dashboard/summary", params=params)
        assert summary.status_code == 200, summary.text
        rows = [s for s in summary.json()["today_group_sessions"] if s["group_id"] == group["id"]]
        six_pm = datetime.combine(_NEXT_WEEK, time(18), tzinfo=_NY).astimezone(ZoneInfo("UTC"))
        assert [(r["group_name"], r["start_at"][:16]) for r in rows] == [
            ("Tuesday group", six_pm.isoformat()[:16])
        ]
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            shown = conn.execute(
                text(
                    "SELECT changes FROM audit_logs WHERE action = 'group_viewed' "
                    "AND user_id = :u ORDER BY timestamp DESC LIMIT 1"
                ),
                {"u": _A},
            ).scalar_one()
        assert group["id"] in shown["group_ids"]
        acting["id"] = _B
        other = api.get("/api/dashboard/summary", params=params).json()["today_group_sessions"]
        assert group["id"] not in {s["group_id"] for s in other}

    def test_a_today_range_wider_than_two_days_lists_and_writes_no_meetings(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        # 5am, an hour no other test's group meets at.
        group = _create(api, acting, _A, starts_on=_NEXT_WEEK.isoformat(), start_time="05:00")
        day = datetime.combine(_NEXT_WEEK, time(0), tzinfo=_NY)
        params = {
            "today_start": day.isoformat(),
            "today_end": (day + timedelta(days=3650)).isoformat(),
            "week_start": day.isoformat(),
            "week_end": (day + timedelta(days=7)).isoformat(),
        }
        summary = api.get("/api/dashboard/summary", params=params)
        assert summary.status_code == 200, summary.text
        assert summary.json()["today_group_sessions"] == []
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            count = conn.execute(
                text("SELECT count(*) FROM group_sessions WHERE group_id = CAST(:g AS uuid)"),
                {"g": group["id"]},
            ).scalar_one()
        assert count == 0
        params["today_end"] = (day + timedelta(days=1)).isoformat()
        one_day = api.get("/api/dashboard/summary", params=params).json()["today_group_sessions"]
        assert group["id"] in {s["group_id"] for s in one_day}

    def test_an_appointment_over_a_meeting_the_clinician_leads_is_refused(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        (pid,) = _clients(engine, tenant_schema, 1)
        # 7am, an hour no other test's group meets at.
        group = _create(api, acting, _A, starts_on=_NEXT_WEEK.isoformat(), start_time="07:00")
        start = datetime.combine(_NEXT_WEEK, time(7, 30)).isoformat()
        end = datetime.combine(_NEXT_WEEK, time(8, 20)).isoformat()
        acting["id"] = _A
        booked = api.post(
            "/api/appointments",
            json={
                "patient_id": pid,
                "title": "Session",
                "start_at": start,
                "end_at": end,
                "duration_minutes": 50,
            },
        )
        assert booked.status_code == 409, booked.text
        assert "group session" in booked.text
        assert api.post(f"/api/groups/{group['id']}/end").status_code == 200
        after_end = api.post(
            "/api/appointments",
            json={
                "patient_id": pid,
                "title": "Session",
                "start_at": start,
                "end_at": end,
                "duration_minutes": 50,
            },
        )
        assert after_end.status_code == 201, after_end.text

    def test_a_meeting_counts_present_and_late_as_there(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        clients = _clients(engine, tenant_schema, 3)
        # 4am, an hour no other test's group meets at.
        gid = _create(api, acting, _A, starts_on=_NEXT_WEEK.isoformat(), start_time="04:00")["id"]
        for pid in clients:
            _add(api, gid, pid)
        assert _three_weeks(api, gid)
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            for pid, status in zip(clients, ("present", "late", "absent"), strict=True):
                conn.execute(
                    text(
                        "INSERT INTO group_attendance (group_session_id, patient_id, status, "
                        "marked_at) SELECT id, CAST(:p AS uuid), :s, now() "
                        "FROM group_sessions WHERE group_id = CAST(:g AS uuid) "
                        "ORDER BY start_at LIMIT 1"
                    ),
                    {"p": pid, "s": status, "g": gid},
                )
        start = datetime.combine(_NEXT_WEEK, time(0), tzinfo=_NY)
        params = {"start": start.isoformat(), "end": (start + timedelta(days=21)).isoformat()}
        listed = api.get("/api/groups/sessions", params=params).json()["sessions"]
        first = min((s for s in listed if s["group_id"] == gid), key=lambda s: s["start_at"])
        assert (first["present_count"], first["active_count"]) == (2, 3)

    def test_ending_a_group_clears_its_unstarted_unmarked_meetings(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        (pid,) = _clients(engine, tenant_schema, 1)
        # 9am, an hour no other test's group meets at.
        gid = _create(api, acting, _A, starts_on=_NEXT_WEEK.isoformat(), start_time="09:00")["id"]
        _add(api, gid, pid)
        assert len(_three_weeks(api, gid)) == 3
        # The last meeting holds the leader's mark and stays; the first holds only an
        # excuse, which goes with it.
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            for status, nth in (("absent", 2), ("excused", 0)):
                conn.execute(
                    text(
                        "INSERT INTO group_attendance (group_session_id, patient_id, status, "
                        "marked_at) SELECT id, CAST(:p AS uuid), :s, now() "
                        "FROM group_sessions WHERE group_id = CAST(:g AS uuid) "
                        "ORDER BY start_at LIMIT 1 OFFSET :n"
                    ),
                    {"p": pid, "g": gid, "s": status, "n": nth},
                )

        assert api.post(f"/api/groups/{gid}/end").status_code == 200
        assert _three_weeks(api, gid) == []
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            kept = conn.execute(
                text(
                    "SELECT a.status FROM group_sessions s JOIN group_attendance a "
                    "ON a.group_session_id = s.id WHERE s.group_id = CAST(:g AS uuid)"
                ),
                {"g": gid},
            ).all()
            left = conn.execute(
                text("SELECT count(*) FROM group_sessions WHERE group_id = CAST(:g AS uuid)"),
                {"g": gid},
            ).scalar_one()
        assert (kept, left) == ([("absent",)], 1)

        second_week = _NEXT_WEEK + timedelta(days=7)
        booked = api.post(
            "/api/appointments",
            json={
                "patient_id": pid,
                "title": "Session",
                "start_at": datetime.combine(second_week, time(9, 30)).isoformat(),
                "end_at": datetime.combine(second_week, time(10, 20)).isoformat(),
                "duration_minutes": 50,
            },
        )
        assert booked.status_code == 201, booked.text

    def test_moving_the_day_leaves_one_meeting_a_week(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        # 3pm, an hour no other test's group meets at.
        gid = _create(api, acting, _A, starts_on=_NEXT_WEEK.isoformat(), start_time="15:00")["id"]
        before = _three_weeks(api, gid)
        assert len(before) == 3
        moved = api.patch(f"/api/groups/{gid}", json={"weekday": (_NEXT_WEEK.weekday() + 1) % 7})
        assert moved.status_code == 200, moved.text
        after = _three_weeks(api, gid)
        assert len(after) == 3
        assert not set(after) & set(before)

    def test_a_group_over_a_leaders_appointment_is_refused_with_the_date(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        (pid,) = _clients(engine, tenant_schema, 1)
        day = _NEXT_WEEK + timedelta(days=14)
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            conn.execute(
                text(
                    "INSERT INTO appointments (id, user_id, patient_id, title, start_at, end_at, "
                    "duration_minutes, status, session_type, is_exception, reminder_24h_sent, "
                    "reminder_1h_sent, created_at) VALUES (gen_random_uuid(), CAST(:u AS uuid), "
                    "CAST(:p AS uuid), 'Session', :s, :e, 50, 'confirmed', 'individual', false, "
                    "false, false, now())"
                ),
                {
                    "u": _A,
                    "p": pid,
                    "s": datetime.combine(day, time(13, 0), tzinfo=_NY),
                    "e": datetime.combine(day, time(13, 50), tzinfo=_NY),
                },
            )
        # Noon, an hour no other test uses. The owner sets it up for A without seeing A's calendar.
        acting["id"] = _OWNER
        refused = api.post(
            "/api/groups",
            json={
                "name": "Clash",
                "weekday": day.weekday(),
                "start_time": "12:00",
                "leader_ids": [_A],
            },
        )
        assert refused.status_code == 409, refused.text
        assert f"on {day:%A} {day.day} {day:%B %Y} at 12:00 PM" in refused.text


class TestLeadersAccess:
    def test_a_member_gives_each_leader_access_and_leaving_ends_only_the_groups(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pid, shared = _clients(engine, tenant_schema, 2)
        acting["id"] = _A
        # C already co-treats *shared*; that grant is C's own and must survive.
        assert (
            api.put(
                f"/api/patients/{shared}/clinicians/{_C}", json={"role": "co_treating"}
            ).status_code
            == 200
        )
        gid = _create(api, acting, _A, leader_ids=[_A, _B, _C])["id"]
        _add(api, gid, pid)
        _add(api, gid, shared)

        assert _grant(engine, tenant_schema, _A, pid) == ("primary", _A)
        assert _grant(engine, tenant_schema, _B, pid) == ("co_treating", gid)
        assert _grant(engine, tenant_schema, _C, pid) == ("co_treating", gid)
        assert _grant(engine, tenant_schema, _C, shared) == ("co_treating", _A)
        granted = practice._audit(engine, tenant_schema, _A, "group_access_granted", pid)
        assert sorted(r["changes"]["user_id"] for r in granted) == sorted([_B, _C])
        assert all(r["changes"]["group_id"] == gid for r in granted)

        for client in (pid, shared):
            left = api.delete(f"/api/groups/{gid}/members/{client}")
            assert left.status_code == 200, left.text
        assert _grant(engine, tenant_schema, _A, pid) == ("primary", _A)
        assert _grant(engine, tenant_schema, _B, pid) is None
        assert _grant(engine, tenant_schema, _C, pid) is None
        assert _grant(engine, tenant_schema, _C, shared) == ("co_treating", _A)
        ended = practice._audit(engine, tenant_schema, _A, "group_access_ended", pid)
        assert sorted(r["changes"]["user_id"] for r in ended) == sorted([_B, _C])
        ended_shared = practice._audit(engine, tenant_schema, _A, "group_access_ended", shared)
        assert [r["changes"]["user_id"] for r in ended_shared] == [_B]
        assert len(practice._audit(engine, tenant_schema, _A, "group_member_added", pid)) == 1
        assert len(practice._audit(engine, tenant_schema, _A, "group_member_removed", pid)) == 1


class TestWhoMayGiveAccess:
    def test_a_co_treating_leader_cannot_give_a_colleague_access(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pid = _co_treated_by_b(api, acting, engine, tenant_schema)
        both = _create(api, acting, _B, leader_ids=[_B, _C])["id"]
        refused = api.post(f"/api/groups/{both}/members", json={"patient_id": pid})
        assert refused.status_code == 403, refused.text
        assert refused.json()["error"]["code"] == "GROUP_ACCESS_NOT_ALLOWED"
        assert _ids(api.get(f"/api/groups/{both}").json()["roster"]) == []

        # Nobody needs new access here, so B may add the client; then not a co-leader.
        solo = _create(api, acting, _B)["id"]
        _add(api, solo, pid)
        refused = api.patch(f"/api/groups/{solo}", json={"leader_ids": [_B, _C]})
        assert refused.status_code == 403, refused.text
        assert refused.json()["error"]["code"] == "GROUP_ACCESS_NOT_ALLOWED"
        leaders = api.get(f"/api/groups/{solo}").json()["leaders"]
        assert [lead["user_id"] for lead in leaders] == [_B]
        assert _grant(engine, tenant_schema, _C, pid) is None

    def test_the_primary_and_an_admin_can(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pid = _co_treated_by_b(api, acting, engine, tenant_schema)
        both = _create(api, acting, _A, leader_ids=[_A, _C])["id"]
        _add(api, both, pid)
        assert _grant(engine, tenant_schema, _C, pid) == ("co_treating", both)

        pid = _co_treated_by_b(api, acting, engine, tenant_schema)
        solo = _create(api, acting, _A)["id"]
        _add(api, solo, pid)
        assert api.patch(f"/api/groups/{solo}", json={"leader_ids": [_A, _C]}).status_code == 200
        assert _grant(engine, tenant_schema, _C, pid) == ("co_treating", solo)

        # The owner treats nobody, so cannot add the client, but may make C a co-leader.
        pid = _co_treated_by_b(api, acting, engine, tenant_schema)
        b_group = _create(api, acting, _B)["id"]
        _add(api, b_group, pid)
        acting["id"] = _OWNER
        made = api.patch(f"/api/groups/{b_group}", json={"leader_ids": [_B, _C]})
        assert made.status_code == 200, made.text
        assert _grant(engine, tenant_schema, _C, pid) == ("co_treating", b_group)


class TestWhoMay:
    def test_only_leaders_and_admins_read_or_change_a_group(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        (pid,) = _clients(engine, tenant_schema, 1)
        gid = _create(api, acting, _A, leader_ids=[_A, _B])["id"]
        _add(api, gid, pid)

        acting["id"] = _C
        for group in (gid, str(uuid.uuid4())):
            attempts = (
                api.get(f"/api/groups/{group}"),
                api.patch(f"/api/groups/{group}", json={"leader_ids": [_A, _B, _C]}),
                api.post(f"/api/groups/{group}/members", json={"patient_id": pid}),
                api.delete(f"/api/groups/{group}/members/{pid}"),
                api.post(f"/api/groups/{group}/end"),
            )
            assert [r.status_code for r in attempts] == [404] * 5
            assert {r.json()["error"]["code"] for r in attempts} == {"GROUP_NOT_FOUND"}
        assert gid not in {g["id"] for g in api.get("/api/groups").json()["groups"]}

        # The owner treats nobody, yet reads the whole roster through the leaders.
        acting["id"] = _OWNER
        detail = api.get(f"/api/groups/{gid}")
        assert detail.status_code == 200, detail.text
        assert _ids(detail.json()["roster"]) == [pid]
        assert detail.json()["status"] == "active"
        assert [lead["user_id"] for lead in detail.json()["leaders"]] == [_A, _B]
        acting["id"] = _B
        assert _ids(api.get(f"/api/groups/{gid}").json()["roster"]) == [pid]
