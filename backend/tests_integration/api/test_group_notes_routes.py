# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A group session's notes on the real stack under row-level security.

What each test would catch: a member signed without a session row of their own,
or with the room in its transcript; a held-back member signed anyway; a note or
summary naming another member getting signed; "a different person" asked again;
a drafter handed another member's lines; risk content drafted or signed unread;
a note signed or saved elsewhere while a draft was written, then overwritten;
and a note written before the session ended or by someone who does not lead it.
"""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING

import pytest
from app.db import release_db_connection_before_external_call
from app.services.group_note_hooks import (
    MemberDraftRequest,
    MemberLines,
    get_group_note_drafter_registry,
)
from sqlalchemy import text

from tests_integration.api import test_group_session_routes as run
from tests_integration.api import test_groups_routes as groups
from tests_integration.api import test_patient_clinicians_routes as practice
from tests_integration.api.test_coverage import _scoped

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

pytestmark = practice.pytestmark
tenant_schema = practice.tenant_schema
_OWNER, _A, _C = practice._OWNER, practice._A, practice._C
_CLINICIANS = practice._CLINICIANS  # read by the api conftest's acting

_SUMMARY = {"topics": "Sleep and worry", "exercises": "Box breathing", "plan": "Keep a log"}
_SIGNER = {"signer_name": "Avery Ashworth", "signer_credentials": "LCSW"}


@pytest.fixture(autouse=True)
def _no_drafter() -> Iterator[None]:
    get_group_note_drafter_registry().clear()
    yield
    get_group_note_drafter_registry().clear()


def _client(
    engine: Engine, schema: str, first: str, last: str, preferred: str | None = None
) -> str:
    """A new client of A's."""
    pid = str(uuid.uuid4())
    with engine.begin() as conn:
        _scoped(conn, schema, _A)
        conn.execute(
            text(
                "INSERT INTO patients (id, first_name, last_name, preferred_name, "
                "first_name_lower, last_name_lower, status, session_count, created_at, "
                "updated_at) VALUES (CAST(:p AS uuid), :f, :l, :n, lower(:f), lower(:l), "
                "'active', 0, now(), now())"
            ),
            {"p": pid, "f": first, "l": last, "n": preferred},
        )
        conn.execute(
            text(
                "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role) "
                "VALUES (CAST(:p AS uuid), :u, :u, 'primary')"
            ),
            {"p": pid, "u": _A},
        )
    return pid


def _ended(
    api: TestClient, acting: dict[str, str], hour: int, marks: dict[str, str], **group: object
) -> str:
    """A meeting of a group A leads, run with *marks* and ended; its notes path."""
    path = run._meeting(api, acting, hour, list(marks))
    if group:
        assert api.patch(f"/api/groups/{path.split('/')[3]}", json=group).status_code == 200
    return _held(api, path, marks)


def _held(api: TestClient, path: str, marks: dict[str, str]) -> str:
    """Run the meeting at *path* with *marks* and end it; its notes path."""
    api.post(f"{path}/start")
    for pid, status in marks.items():
        assert api.put(f"{path}/attendance/{pid}", json={"status": status}).status_code == 200
    assert api.post(f"{path}/end").status_code == 200
    return f"{path}/notes"


def _led_by_c(
    api: TestClient, acting: dict[str, str], hour: int, members: list[str], weeks: int = 1
) -> list[str]:
    """A group only C leads, whose only access to its members is the group's grant.

    A adds their clients and steps down. Returns the first *weeks* meeting paths, acting as C.
    """
    group = groups._create(
        api,
        acting,
        _A,
        leader_ids=[_A, _C],
        start_time=f"{hour:02}:00",
        starts_on=groups._NEXT_WEEK.isoformat(),
    )
    for pid in members:
        groups._add(api, group["id"], pid)
    assert api.patch(f"/api/groups/{group['id']}", json={"leader_ids": [_C]}).status_code == 200
    acting["id"] = _C
    start = datetime.combine(groups._NEXT_WEEK, time(0), tzinfo=groups._NY)
    end = start + timedelta(weeks=weeks)
    listed = api.get(
        "/api/groups/sessions", params={"start": start.isoformat(), "end": end.isoformat()}
    ).json()["sessions"]
    return [
        f"/api/groups/{group['id']}/sessions/{s['id']}"
        for s in listed
        if s["group_id"] == group["id"]
    ]


def _lines(participation: str, response: str = "Engaged", plan: str = "Next week") -> dict:
    return {"participation": participation, "response": response, "plan": plan}


def _member(view: dict, pid: str) -> dict:
    return next(m for m in view["members"] if m["patient_id"] == pid)


def _save(api: TestClient, notes: str, pid: str, body: dict) -> dict:
    response = api.put(f"{notes}/members/{pid}", json=body)
    assert response.status_code == 200, response.text
    return _member(response.json(), pid)


def _sign(api: TestClient, notes: str, *pids: str) -> object:
    return api.post(f"{notes}/sign", json={"patient_ids": list(pids), **_SIGNER})


def _sessions(engine: Engine, schema: str, notes: str) -> dict[str, tuple]:
    """Each member's session row for this meeting: (type, transcript, note signed)."""
    with engine.begin() as conn:
        _scoped(conn, schema, _A)
        rows = conn.execute(
            text(
                "SELECT s.patient_id, s.session_type, s.transcript, n.content, "
                "n.finalized_at IS NOT NULL FROM therapy_sessions s "
                "JOIN notes n ON n.session_id = s.id WHERE s.group_session_id = CAST(:g AS uuid)"
            ),
            {"g": notes.split("/")[5]},
        )
        return {str(r[0]): tuple(r[1:]) for r in rows}


def _stored(engine: Engine, schema: str, pid: str) -> str:
    """Every row of *pid*'s group notes and their signatures, as text."""
    with engine.begin() as conn:
        _scoped(conn, schema, _A)
        rows = conn.execute(
            text(
                "SELECT n::text FROM notes n WHERE n.patient_id = CAST(:p AS uuid) "
                "UNION ALL SELECT s::text FROM note_signatures s "
                "WHERE s.patient_id = CAST(:p AS uuid)"
            ),
            {"p": pid},
        ).scalars()
        return "\n".join(rows)


def _error(response: object) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]  # type: ignore[attr-defined]


class TestSigning:
    def test_signs_the_chosen_members_each_into_their_own_session(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        now, later, away = (_client(engine, tenant_schema, n, "Ng") for n in ("Ira", "Jo", "Kai"))
        notes = _ended(api, acting, 9, {now: "present", later: "late", away: "absent"})
        assert api.put(f"{notes}/summary", json=_SUMMARY).status_code == 200
        first = _save(api, notes, now, _lines("Shared a worry log"))
        # With no drafter the note is the leader's lines, word for word.
        assert {k: first[k] for k in ("participation", "response", "plan")} == _lines(
            "Shared a worry log"
        )
        draft = _save(api, notes, later, _lines("Listened, joined late"))
        # The draft is signed from its session, where the name check guards it.
        alone = api.post(f"/api/notes/{draft['note_id']}/sign", json=_SIGNER)
        assert _error(alone) == (409, "SIGN_FROM_GROUP_SESSION")
        refused = _sign(api, notes, away)
        assert _error(refused) == (422, "NOT_ATTENDING")

        signed = _sign(api, notes, now)
        assert signed.status_code == 200, signed.text
        view = signed.json()
        assert view["summary"]["status"] == "signed"
        assert (_member(view, now)["signed"], _member(view, later)["signed"]) == (True, False)
        rows = _sessions(engine, tenant_schema, notes)
        assert list(rows) == [now]
        session_type, transcript, content, finalized = rows[now]
        assert (session_type, transcript["content"], finalized) == ("group", "", True)
        assert content["group"]["group_summary"] == (
            "Topics: Sleep and worry\nExercises: Box breathing\nPlan: Keep a log"
        )
        assert content["member"]["participation"] == "Shared a worry log"
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            count = conn.execute(
                text("SELECT session_count FROM patients WHERE id = CAST(:p AS uuid)"), {"p": now}
            ).scalar_one()
        assert count == 1

        locked = api.put(f"{notes}/summary", json=_SUMMARY | {"plan": "Changed"})
        assert _error(locked) == (409, "SUMMARY_SIGNED")
        assert _error(_sign(api, notes, now)) == (422, "NOTE_ALREADY_SIGNED")

        assert _sign(api, notes, later).status_code == 200
        assert set(_sessions(engine, tenant_schema, notes)) == {now, later}
        signed_audit = practice._audit(engine, tenant_schema, _A, "note_signed", later)
        assert [r["changes"]["group_session_id"] for r in signed_audit] == [notes.split("/")[5]]

    def test_an_education_member_with_no_lines_gets_the_attendance_line(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pid = _client(engine, tenant_schema, "Lou", "Ng")
        notes = _ended(api, acting, 10, {pid: "late"}, kind="education")
        assert _error(_sign(api, notes, pid)) == (422, "SUMMARY_EMPTY")
        api.put(f"{notes}/summary", json=_SUMMARY)
        assert _sign(api, notes, pid).status_code == 200
        content = _sessions(engine, tenant_schema, notes)[pid][2]
        assert content["member"] == {"participation": "Arrived late.", "response": "", "plan": ""}

    def test_a_therapy_member_needs_lines(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pid = _client(engine, tenant_schema, "Mo", "Ng")
        notes = _ended(api, acting, 11, {pid: "present"})
        api.put(f"{notes}/summary", json=_SUMMARY)
        refused = _sign(api, notes, pid)
        assert _error(refused) == (422, "MEMBER_NOTE_MISSING")
        assert _sessions(engine, tenant_schema, notes) == {}

    def test_a_signed_note_is_not_saved_again_and_a_draft_is_not_finalized_alone(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pid = _client(engine, tenant_schema, "Tam", "Ng")
        notes = _ended(api, acting, 17, {pid: "present"})
        api.put(f"{notes}/summary", json=_SUMMARY)
        draft = _save(api, notes, pid, _lines("First words"))
        alone = api.post(f"/api/notes/{draft['note_id']}/finalize", json={})
        assert _error(alone) == (409, "SIGN_FROM_GROUP_SESSION")
        assert _sign(api, notes, pid).status_code == 200

        again = api.put(f"{notes}/members/{pid}", json=_lines("Rewritten"))
        assert _error(again) == (409, "NOTE_ALREADY_SIGNED")
        assert _sessions(engine, tenant_schema, notes)[pid][2]["member"]["participation"] == (
            "First words"
        )


class TestNameCheck:
    def test_names_block_signing_until_replaced_or_said_to_be_someone_else(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        ann = _client(engine, tenant_schema, "Ann", "Lee", "Annie")
        bo = _client(engine, tenant_schema, "Bo", "Park")
        away = _client(engine, tenant_schema, "Cyd", "Diaz")
        notes = _ended(api, acting, 12, {ann: "present", bo: "present", away: "excused"})

        named = api.put(f"{notes}/summary", json=_SUMMARY | {"topics": "PARK's question; cyd"})
        assert named.json()["summary"]["names_found"] == ["Park", "Cyd"]
        mine = _save(api, notes, ann, _lines("Annie spoke of Bo and of diaz", plan="See LEE"))
        # Her own names are hers to use; every other member's, absent or not, is flagged.
        assert mine["names_found"] == ["Bo", "Diaz"]
        theirs = _save(api, notes, bo, _lines("Agreed with Lee"))
        assert theirs["names_found"] == ["Lee"]

        summary_refused = _sign(api, notes, ann)
        assert _error(summary_refused) == (422, "SUMMARY_NAMES_MEMBER")
        api.put(f"{notes}/summary", json=_SUMMARY)
        refused = _sign(api, notes, bo, ann)
        assert _error(refused) == (422, "NOTE_NAMES_MEMBER")
        assert refused.json()["error"]["details"]["patient_id"] == bo
        assert _sessions(engine, tenant_schema, notes) == {}

        other = api.post(
            f"{notes}/members/{ann}/names", json={"name": "bo", "resolution": "different_person"}
        )
        assert other.status_code == 200, other.text
        assert _member(other.json(), ann)["different_person"] == ["Bo"]
        # Saved again, the confirmed name is not asked about again.
        again = _save(api, notes, ann, _lines("Annie spoke of Bo and of diaz", plan="See LEE"))
        assert (again["names_found"], again["different_person"]) == (["Diaz"], ["Bo"])
        replaced = api.post(
            f"{notes}/members/{ann}/names", json={"name": "Diaz", "resolution": "replace"}
        )
        fixed = _member(replaced.json(), ann)
        assert fixed["participation"] == "Annie spoke of Bo and of a group member"
        assert fixed["names_found"] == []
        unflagged = api.post(
            f"{notes}/members/{ann}/names", json={"name": "Park", "resolution": "replace"}
        )
        assert _error(unflagged) == (404, "NAME_NOT_FLAGGED")
        api.post(f"{notes}/members/{bo}/names", json={"name": "Lee", "resolution": "replace"})

        assert _sign(api, notes, ann, bo).status_code == 200
        assert set(_sessions(engine, tenant_schema, notes)) == {ann, bo}
        # No stored field of the signed note keeps the name the leader replaced.
        assert "diaz" not in _stored(engine, tenant_schema, ann).casefold()
        saved = practice._audit(engine, tenant_schema, _A, "group_note_saved", ann)
        resolutions = [r["changes"].get("name_resolution") or "" for r in saved]
        assert sorted(resolutions) == ["", "", "different_person", "replace"]

    def test_a_member_who_left_keeps_the_name_check_until_the_meeting_is_signed(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        xavier = _client(engine, tenant_schema, "Xavier", "Quill")
        yan = _client(engine, tenant_schema, "Yan", "Ng")
        (meeting,) = _led_by_c(api, acting, 6, [xavier, yan])
        notes = _held(api, meeting, {xavier: "present", yan: "present"})
        gid = notes.split("/")[3]
        acting["id"] = _OWNER
        assert api.post(f"/api/groups/{gid}/end").status_code == 200
        removed = api.delete(f"/api/groups/{gid}/members/{xavier}")
        assert removed.status_code == 200, removed.text
        assert removed.json()["notes_to_sign"] == [
            {"patient_id": xavier, "name": "Xavier Quill", "meetings": 1}
        ]
        assert groups._grant(engine, tenant_schema, _C, xavier) == ("co_treating", gid)

        acting["id"] = _C
        named = api.put(f"{notes}/summary", json=_SUMMARY | {"topics": "Xavier Quill left early"})
        assert named.json()["summary"]["names_found"] == ["Xavier", "Quill"]
        api.put(f"{notes}/summary", json=_SUMMARY)
        assert _save(api, notes, yan, _lines("Argued with Xavier"))["names_found"] == ["Xavier"]
        _save(api, notes, xavier, _lines("Said goodbye"))
        assert _sign(api, notes, xavier).status_code == 200
        # Yan's note is not signed yet, so Xavier's name is still checked in it.
        assert groups._grant(engine, tenant_schema, _C, xavier) == ("co_treating", gid)
        assert _error(_sign(api, notes, yan)) == (422, "NOTE_NAMES_MEMBER")

        _save(api, notes, yan, _lines("Argued with a peer"))
        signed = _sign(api, notes, yan)
        assert signed.status_code == 200, signed.text
        assert _member(signed.json(), xavier)["signed"] is True
        assert groups._grant(engine, tenant_schema, _C, xavier) is None
        assert api.get(f"/api/patients/{xavier}").status_code == 404
        ended = practice._audit(engine, tenant_schema, _C, "group_access_ended", xavier)
        assert [r["changes"] for r in ended] == [{"group_id": gid, "user_id": _C}]
        acting["id"] = _OWNER
        assert api.get(f"/api/groups/{gid}").json()["notes_to_sign"] == []

    def test_a_leaver_is_held_until_every_meeting_they_came_to_is_signed(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        zed = _client(engine, tenant_schema, "Zed", "Orr")
        first, second = _led_by_c(api, acting, 7, [zed], weeks=2)
        notes = [_held(api, path, {zed: "present"}) for path in (first, second)]
        gid = first.split("/")[3]
        acting["id"] = _OWNER
        removed = api.delete(f"/api/groups/{gid}/members/{zed}")
        assert removed.status_code == 200, removed.text

        acting["id"] = _C
        api.put(f"{notes[0]}/summary", json=_SUMMARY)
        _save(api, notes[0], zed, _lines("Quiet"))
        assert _sign(api, notes[0], zed).status_code == 200
        assert groups._grant(engine, tenant_schema, _C, zed) == ("co_treating", gid)
        acting["id"] = _OWNER
        detail = api.get(f"/api/groups/{gid}").json()
        assert detail["notes_to_sign"] == [{"patient_id": zed, "name": "Zed Orr", "meetings": 1}]

        # Back in the group, signing the last meeting keeps the grant the group gave.
        acting["id"] = _C
        groups._add(api, gid, zed)
        api.put(f"{notes[1]}/summary", json=_SUMMARY)
        _save(api, notes[1], zed, _lines("Spoke up"))
        assert _sign(api, notes[1], zed).status_code == 200
        assert groups._grant(engine, tenant_schema, _C, zed) == ("co_treating", gid)
        # Leaving with every meeting signed ends it at once.
        acting["id"] = _OWNER
        left = api.delete(f"/api/groups/{gid}/members/{zed}")
        assert left.json()["notes_to_sign"] == []
        assert groups._grant(engine, tenant_schema, _C, zed) is None

    def test_a_leaver_marked_absent_is_not_held(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        uma = _client(engine, tenant_schema, "Uma", "Reyes")
        vic = _client(engine, tenant_schema, "Vic", "Lowe")
        (meeting,) = _led_by_c(api, acting, 8, [uma, vic])
        notes = _held(api, meeting, {uma: "absent", vic: "present"})
        gid = notes.split("/")[3]
        acting["id"] = _OWNER
        left = api.delete(f"/api/groups/{gid}/members/{uma}")
        assert left.status_code == 200, left.text
        assert left.json()["notes_to_sign"] == []
        assert groups._grant(engine, tenant_schema, _C, uma) is None
        assert groups._grant(engine, tenant_schema, _C, vic) == ("co_treating", gid)

    def test_a_leader_who_steps_down_loses_the_grant_on_a_held_leaver(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pia = _client(engine, tenant_schema, "Pia", "Hart")
        quin = _client(engine, tenant_schema, "Quin", "Moss")
        notes = _ended(api, acting, 9, {pia: "present", quin: "present"}, leader_ids=[_A, _C])
        gid = notes.split("/")[3]
        removed = api.delete(f"/api/groups/{gid}/members/{pia}")
        assert removed.json()["notes_to_sign"] == [
            {"patient_id": pia, "name": "Pia Hart", "meetings": 1}
        ]
        assert groups._grant(engine, tenant_schema, _C, pia) == ("co_treating", gid)

        stepped = api.patch(f"/api/groups/{gid}", json={"leader_ids": [_A]})
        assert stepped.status_code == 200, stepped.text
        assert groups._grant(engine, tenant_schema, _C, pia) is None
        assert groups._grant(engine, tenant_schema, _C, quin) is None
        acting["id"] = _C
        assert api.get(f"/api/patients/{pia}").status_code == 404
        ended = practice._audit(engine, tenant_schema, _A, "group_access_ended", pia)
        assert [r["changes"] for r in ended] == [{"group_id": gid, "user_id": _C}]

    def test_a_leaver_held_in_one_group_keeps_the_grant_when_leaving_another(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pat = _client(engine, tenant_schema, "Pat", "Shaw")
        first = groups._create(
            api,
            acting,
            _A,
            leader_ids=[_A, _C],
            start_time="03:00",
            starts_on=groups._NEXT_WEEK.isoformat(),
        )
        groups._add(api, first["id"], pat)
        (meeting,) = _led_by_c(api, acting, 4, [pat])
        notes = _held(api, meeting, {pat: "present"})
        gid = notes.split("/")[3]
        # C already held a grant when Pat joined, so it stays the first group's.
        assert groups._grant(engine, tenant_schema, _C, pat) == ("co_treating", first["id"])
        acting["id"] = _OWNER
        # Ended, the group still holds Pat for the unsigned note, and still takes the grant.
        assert api.post(f"/api/groups/{gid}/end").status_code == 200
        removed = api.delete(f"/api/groups/{gid}/members/{pat}")
        assert removed.json()["notes_to_sign"] == [
            {"patient_id": pat, "name": "Pat Shaw", "meetings": 1}
        ]
        left = api.delete(f"/api/groups/{first['id']}/members/{pat}")
        assert left.status_code == 200, left.text
        assert groups._grant(engine, tenant_schema, _C, pat) == ("co_treating", gid)

        acting["id"] = _C
        assert api.get(f"/api/patients/{pat}").status_code == 200
        assert api.get(f"/api/groups/{gid}").json()["notes_to_sign"] == [
            {"patient_id": pat, "name": "Pat Shaw", "meetings": 1}
        ]
        assert pat in {m["patient_id"] for m in api.get(notes).json()["members"]}
        api.put(f"{notes}/summary", json=_SUMMARY)
        _save(api, notes, pat, _lines("Said goodbye"))
        assert _sign(api, notes, pat).status_code == 200
        assert groups._grant(engine, tenant_schema, _C, pat) is None
        assert api.get(f"/api/patients/{pat}").status_code == 404
        ended = practice._audit(engine, tenant_schema, _C, "group_access_ended", pat)
        assert [r["changes"] for r in ended] == [{"group_id": gid, "user_id": _C}]

    def test_a_group_with_every_note_signed_does_not_take_the_grant(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        rae = _client(engine, tenant_schema, "Rae", "Kemp")
        first = groups._create(
            api,
            acting,
            _A,
            leader_ids=[_A, _C],
            start_time="01:00",
            starts_on=groups._NEXT_WEEK.isoformat(),
        )
        groups._add(api, first["id"], rae)
        (meeting,) = _led_by_c(api, acting, 2, [rae])
        notes = _held(api, meeting, {rae: "present"})
        api.put(f"{notes}/summary", json=_SUMMARY)
        _save(api, notes, rae, _lines("Quiet"))
        assert _sign(api, notes, rae).status_code == 200
        acting["id"] = _OWNER
        removed = api.delete(f"/api/groups/{notes.split('/')[3]}/members/{rae}")
        assert removed.status_code == 200, removed.text
        assert groups._grant(engine, tenant_schema, _C, rae) == ("co_treating", first["id"])

        left = api.delete(f"/api/groups/{first['id']}/members/{rae}")
        assert left.status_code == 200, left.text
        assert groups._grant(engine, tenant_schema, _C, rae) is None

    def test_a_group_the_leader_does_not_lead_never_takes_the_grant(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        # Row security shows the owner every meeting, so only the led-by filter keeps this out.
        kai = _client(engine, tenant_schema, "Kai", "Lund")
        first = groups._create(
            api,
            acting,
            _A,
            leader_ids=[_A, _OWNER],
            start_time="05:00",
            starts_on=groups._NEXT_WEEK.isoformat(),
        )
        groups._add(api, first["id"], kai)
        assert groups._grant(engine, tenant_schema, _OWNER, kai) == ("co_treating", first["id"])
        notes = _ended(api, acting, 16, {kai: "present"})
        removed = api.delete(f"/api/groups/{notes.split('/')[3]}/members/{kai}")
        assert removed.json()["notes_to_sign"] == [
            {"patient_id": kai, "name": "Kai Lund", "meetings": 1}
        ]

        left = api.delete(f"/api/groups/{first['id']}/members/{kai}")
        assert left.status_code == 200, left.text
        assert groups._grant(engine, tenant_schema, _OWNER, kai) is None


class _Recorder:
    def __init__(self, answer: MemberLines | None) -> None:
        self.answer = answer
        self.requests: list[MemberDraftRequest] = []

    def __call__(self, request: MemberDraftRequest) -> MemberLines | None:
        self.requests.append(request)
        return self.answer


class TestDrafting:
    def test_a_drafter_sees_one_members_lines_and_nothing_of_the_others(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        ida = _client(engine, tenant_schema, "Ida", "Fox")
        uma = _client(engine, tenant_schema, "Uma", "Roy")
        notes = _ended(api, acting, 13, {ida: "present", uma: "present"})
        api.put(f"{notes}/summary", json=_SUMMARY)
        drafted = MemberLines("Took part fully", "Calmer by the end", "Practise daily")
        drafter = _Recorder(drafted)
        get_group_note_drafter_registry().register(drafter)

        _save(api, notes, ida, _lines("ida-only line", "ida response", "ida plan"))
        note = _save(api, notes, uma, _lines("uma-only line", "uma response", "uma plan"))
        assert {k: note[k] for k in ("participation", "response", "plan")} == vars(drafted)

        first, second = drafter.requests
        assert first.lines == MemberLines("ida-only line", "ida response", "ida plan")
        assert second.lines == MemberLines("uma-only line", "uma response", "uma plan")
        assert second.summary.topics == "Sleep and worry"
        assert second.leader_name == "Avery Ashworth"
        assert second.practice_schema == tenant_schema
        for request, other in ((first, "uma"), (second, "ida")):
            seen = repr(request)
            assert other not in seen.lower()
            assert ida not in seen
            assert uma not in seen
            assert set(vars(request)) == {"practice_schema", "summary", "lines", "leader_name"}

    def test_a_drafter_that_declines_or_fails_keeps_the_lines(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pid = _client(engine, tenant_schema, "Gil", "Fox")
        notes = _ended(api, acting, 14, {pid: "present"})
        get_group_note_drafter_registry().register(_Recorder(None))
        assert _save(api, notes, pid, _lines("As said"))["participation"] == "As said"

        def _broken(_request: MemberDraftRequest) -> MemberLines | None:
            raise RuntimeError

        get_group_note_drafter_registry().register(_broken)
        assert _save(api, notes, pid, _lines("Still as said"))["participation"] == "Still as said"

    def test_risk_lines_are_not_drafted_and_wait_for_the_leaders_own_words(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        risk = _client(engine, tenant_schema, "Pat", "Fox")
        calm = _client(engine, tenant_schema, "Rae", "Fox")
        notes = _ended(api, acting, 15, {risk: "present", calm: "present"})
        api.put(f"{notes}/summary", json=_SUMMARY)
        drafter = _Recorder(MemberLines("Drafted", "Drafted", "Drafted"))
        get_group_note_drafter_registry().register(drafter)

        held = _save(api, notes, risk, _lines("Spoke of wanting to hurt themselves"))
        assert (held["left_for_leader"], held["participation"]) == (
            True,
            "Spoke of wanting to hurt themselves",
        )
        _save(api, notes, calm, _lines("Quiet"))
        assert [r.lines.participation for r in drafter.requests] == ["Quiet"]

        refused = _sign(api, notes, calm, risk)
        assert _error(refused) == (422, "NOTE_LEFT_FOR_LEADER")
        assert refused.json()["error"]["details"]["patient_id"] == risk
        assert _sign(api, notes, calm).status_code == 200

        own = "Disclosed thoughts of self-harm; safety plan reviewed with the leader"
        written = _save(api, notes, risk, _lines(own) | {"as_written": True})
        assert (written["left_for_leader"], written["participation"]) == (False, own)
        assert len(drafter.requests) == 1
        assert _sign(api, notes, risk).status_code == 200


class _Gateway:
    """A drafter that commits the request on entry, as the model gateway does, then *meanwhile*."""

    def __init__(self, meanwhile: Callable[[], None]) -> None:
        self.meanwhile = meanwhile

    def __call__(self, request: MemberDraftRequest) -> MemberLines | None:
        release_db_connection_before_external_call("test")
        self.meanwhile()
        return MemberLines("Drafted", "Drafted", "Drafted")


class TestWhileDrafting:
    def test_a_note_signed_while_its_draft_is_written_is_not_overwritten(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pid = _client(engine, tenant_schema, "Lev", "Ray")
        notes = _ended(api, acting, 19, {pid: "present"})
        api.put(f"{notes}/summary", json=_SUMMARY)
        _save(api, notes, pid, {**_lines("Signed words"), "as_written": True})
        signed = []
        get_group_note_drafter_registry().register(
            _Gateway(lambda: signed.append(_sign(api, notes, pid).status_code))
        )

        refused = api.put(f"{notes}/members/{pid}", json=_lines("Second tab"))
        assert signed == [200]
        assert _error(refused) == (409, "NOTE_ALREADY_SIGNED")
        (_type, _transcript, content, finalized) = _sessions(engine, tenant_schema, notes)[pid]
        assert finalized
        assert content["member"]["participation"] == "Signed words"
        assert "Drafted" not in _stored(engine, tenant_schema, pid)

    def test_a_note_saved_elsewhere_while_a_draft_is_written_is_not_overwritten(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pid = _client(engine, tenant_schema, "Ada", "Ray")
        notes = _ended(api, acting, 20, {pid: "present"})
        _save(api, notes, pid, {**_lines("First"), "as_written": True})

        def other_tab() -> None:
            body = {**_lines("Other tab"), "as_written": True}
            assert api.put(f"{notes}/members/{pid}", json=body).status_code == 200

        get_group_note_drafter_registry().register(_Gateway(other_tab))
        refused = api.put(f"{notes}/members/{pid}", json=_lines("This tab"))
        assert _error(refused) == (409, "NOTE_CHANGED")
        get_group_note_drafter_registry().clear()
        assert _member(api.get(notes).json(), pid)["participation"] == "Other tab"

    def test_the_save_answers_with_a_summary_saved_meanwhile(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pid = _client(engine, tenant_schema, "Oz", "Ray")
        notes = _ended(api, acting, 23, {pid: "present"})
        api.put(f"{notes}/summary", json=_SUMMARY)
        later = {**_SUMMARY, "plan": "Plan saved meanwhile"}
        get_group_note_drafter_registry().register(
            _Gateway(lambda: api.put(f"{notes}/summary", json=later))
        )
        saved = api.put(f"{notes}/members/{pid}", json=_lines("Lines"))
        assert saved.status_code == 200, saved.text
        assert saved.json()["summary"]["plan"] == "Plan saved meanwhile"

    def test_two_first_saves_at_once_leave_one_note(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pid = _client(engine, tenant_schema, "Eli", "Ray")
        notes = _ended(api, acting, 21, {pid: "present"})
        both_drafting = threading.Barrier(2, timeout=20)
        get_group_note_drafter_registry().register(_Gateway(both_drafting.wait))

        def first_save(words: str) -> object:
            return api.put(f"{notes}/members/{pid}", json=_lines(words))

        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(first_save, ["Tab one", "Tab two"]))
        assert sorted(r.status_code for r in responses) == [200, 409]  # type: ignore[attr-defined]
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            count = conn.execute(
                text("SELECT count(*) FROM notes WHERE patient_id = CAST(:p AS uuid)"), {"p": pid}
            ).scalar_one()
        assert count == 1

    def test_a_signed_note_still_takes_an_addendum_and_unlocks_for_edits(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pid = _client(engine, tenant_schema, "Ivy", "Ray")
        notes = _ended(api, acting, 22, {pid: "present"})
        api.put(f"{notes}/summary", json=_SUMMARY)
        note_id = _save(api, notes, pid, _lines("Before"))["note_id"]
        assert _sign(api, notes, pid).status_code == 200

        addendum = api.post(f"/api/notes/{note_id}/addenda", json={"text": "Later", **_SIGNER})
        assert addendum.status_code == 201, addendum.text
        unlocked = api.post(f"/api/notes/{note_id}/unlock", json={"reason": "Wrong plan"})
        assert unlocked.status_code == 200, unlocked.text
        get_group_note_drafter_registry().register(_Gateway(lambda: None))
        assert _save(api, notes, pid, _lines("After"))["participation"] == "Drafted"
        edited = api.patch(f"/api/notes/{note_id}", json={"content_edited": {"member": {}}})
        assert edited.status_code == 200, edited.text


class TestWhoMayWrite:
    def test_only_a_leader_writes_and_only_after_the_session_ends(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pid = _client(engine, tenant_schema, "Sol", "Fox")
        path = run._meeting(api, acting, 16, [pid])
        early = api.put(f"{path}/notes/members/{pid}", json=_lines("Too soon"))
        assert _error(early) == (409, "SESSION_NOT_ENDED")
        api.post(f"{path}/start")
        api.put(f"{path}/attendance/{pid}", json={"status": "present"})
        api.post(f"{path}/end")

        acting["id"] = _OWNER
        assert _error(api.get(f"{path}/notes")) == (403, "CALLER_NOT_LEADER")
        gid = path.split("/")[3]
        for target in (path, f"/api/groups/{gid}/sessions/{uuid.uuid4()}"):
            acting["id"] = _C
            notes = f"{target}/notes"
            attempts = (
                api.get(notes),
                api.put(f"{notes}/summary", json=_SUMMARY),
                api.put(f"{notes}/members/{pid}", json=_lines("Not theirs")),
                api.post(
                    f"{notes}/members/{pid}/names", json={"name": "Sol", "resolution": "replace"}
                ),
                _sign(api, notes, pid),
            )
            assert [r.status_code for r in attempts] == [404] * 5
        acting["id"] = _A
        assert api.get(f"{path}/notes").json()["members"][0]["note_id"] is None


def _reads(engine: Engine, schema: str, notes: str, pid: str) -> int:
    """Note reads on *pid*'s record from this meeting's notes."""
    rows = practice._audit(engine, schema, _A, "session_viewed", pid)
    return sum(r["changes"] == {"group_session_id": notes.split("/")[5]} for r in rows)


class TestRecordActivity:
    def test_opening_the_notes_is_on_each_record_whose_note_it_shows(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        pids = [_client(engine, tenant_schema, n, "Ode") for n in ("Abe", "Bea", "Cy", "Di")]
        written, blank = pids[:3], pids[3]
        notes = _ended(api, acting, 1, dict.fromkeys(pids, "present"))
        for pid in written:
            _save(api, notes, pid, _lines("Shared"))
        before = {pid: _reads(engine, tenant_schema, notes, pid) for pid in pids}

        assert api.get(notes).status_code == 200
        after = {pid: _reads(engine, tenant_schema, notes, pid) for pid in pids}
        assert {pid: after[pid] - before[pid] for pid in pids} == {
            **dict.fromkeys(written, 1),
            blank: 0,
        }
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            group_rows = (
                conn.execute(
                    text(
                        "SELECT changes FROM audit_logs WHERE action = 'group_viewed' "
                        "AND resource_id = :g"
                    ),
                    {"g": notes.split("/")[3]},
                )
                .scalars()
                .all()
            )
        assert [sorted(c["patient_ids"]) for c in group_rows] == [sorted(pids)]

    def test_saving_one_note_is_a_read_of_the_others_shown(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        first, second = (_client(engine, tenant_schema, n, "Pax") for n in ("Eli", "Fay"))
        notes = _ended(api, acting, 3, {first: "present", second: "present"})
        _save(api, notes, first, _lines("First"))
        assert _reads(engine, tenant_schema, notes, first) == 0  # the save row records it

        assert _save(api, notes, second, _lines("Sat by Eli"))["names_found"] == ["Eli"]
        assert _reads(engine, tenant_schema, notes, first) == 1
        assert _reads(engine, tenant_schema, notes, second) == 0
        assert api.put(f"{notes}/summary", json=_SUMMARY).status_code == 200
        assert [_reads(engine, tenant_schema, notes, p) for p in (first, second)] == [2, 1]
        resolve = {"name": "Eli", "resolution": "replace"}
        assert api.post(f"{notes}/members/{second}/names", json=resolve).status_code == 200
        assert [_reads(engine, tenant_schema, notes, p) for p in (first, second)] == [3, 1]

        assert _sign(api, notes, first).status_code == 200
        assert [_reads(engine, tenant_schema, notes, p) for p in (first, second)] == [3, 2]
