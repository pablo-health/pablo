# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A removed clinician's upcoming appointments, on the real stack under row-level security.

The practice and its people are ``test_remove_practice_member``'s. Each test
books the leaver an upcoming appointment with one client, a past one and a
cancelled one, then removes them, handing the client to C.

What each test would catch: removal moving or cancelling an appointment; the
list missing one, or showing a past, cancelled or current clinician's one;
anyone but the owner or an admin reaching the list or acting on it; a reassign
to a clinician who doesn't see the client or whose calendar is taken; an action
that leaves the original live or records nobody; and a second action on the
same appointment succeeding.
"""

from __future__ import annotations

import itertools
import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text

from tests_integration.api.test_coverage import _scoped
from tests_integration.api.test_remove_practice_member import (
    _ADMIN,
    _C,
    _D,
    _E,
    _OWNER,
    _chart,
    _Leaver,
    _remove,
    acting,  # noqa: F401 — a fixture, used by name
    leavers,  # noqa: F401 — a fixture, used by name
    practice,  # noqa: F401 — a fixture, used by name
)

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_LIST = "/api/practice/members/removed-appointments"
_NOW = datetime.now(UTC).replace(microsecond=0)
#: Each test's leaver books its own day, so calendars a test reassigns into stay free.
_DAYS = itertools.count(3, 4)


def _book(
    engine: Engine,
    schema: str,
    user_id: str,
    pid: str,
    start: datetime,
    status: str = "confirmed",
) -> str:
    appointment_id = str(uuid.uuid4())
    with engine.begin() as conn:
        _scoped(conn, schema, user_id)
        conn.execute(
            text(
                "INSERT INTO appointments (id, user_id, patient_id, title, start_at, end_at, "
                "duration_minutes, status, session_type, is_exception, reminder_24h_sent, "
                "reminder_1h_sent, created_at) VALUES (CAST(:i AS uuid), CAST(:u AS uuid), "
                "CAST(:p AS uuid), 'Session', :s, :e, 50, :st, 'individual', false, "
                "false, false, now())"
            ),
            {
                "i": appointment_id,
                "u": user_id,
                "p": pid,
                "s": start,
                "e": start + timedelta(minutes=50),
                "st": status,
            },
        )
    return appointment_id


def _row(engine: Engine, schema: str, reader: str, appointment_id: str) -> dict:
    with engine.begin() as conn:
        _scoped(conn, schema, reader)
        row = conn.execute(
            text(
                "SELECT user_id, patient_id, start_at, status, superseded_by_id, cancelled_by_id"
                " FROM appointments WHERE id = CAST(:i AS uuid)"
            ),
            {"i": appointment_id},
        ).one()
    return {k: None if v is None else str(v) for k, v in row._mapping.items()} | {
        "start_at": row.start_at
    }


@pytest.fixture
def removed(
    api: TestClient,
    acting: dict[str, str],  # noqa: F811 — the imported fixture
    engine: Engine,
    practice: tuple[str, str],  # noqa: F811 — the imported fixture
    leavers: dict[str, _Leaver],  # noqa: F811 — the imported fixture
) -> dict[str, Any]:
    """The leaver removed with x handed to C; ids of their upcoming, past and cancelled bookings."""
    _, schema = practice
    b = leavers["clinician"]
    x = b.clients[0]
    soon = _NOW + timedelta(days=next(_DAYS))
    booked = {
        "upcoming": _book(engine, schema, b.id, x, soon),
        "past": _book(engine, schema, b.id, x, _NOW - timedelta(days=next(_DAYS))),
        "cancelled": _book(engine, schema, b.id, x, soon + timedelta(days=1), "cancelled"),
    }
    acting["id"] = _OWNER
    plan = api.get(f"/api/practice/members/{b.id}/clients")
    assert plan.status_code == 200, plan.text
    assert plan.json()["upcoming_appointments"] == 1
    gone = _remove(api, acting, _OWNER, b.id, {"default_receiver_id": _C})
    assert gone.status_code == 200, gone.text
    return {**booked, "leaver": b.id, "client": x, "schema": schema, "soon": soon}


def _listed(
    api: TestClient,
    acting: dict[str, str],  # noqa: F811 — the imported fixture's value
    who: str,
    removed: dict[str, Any],
) -> list[dict]:
    """This test's leaver's listed appointments; the practice outlives each test's leaver."""
    acting["id"] = who
    response = api.get(_LIST)
    assert response.status_code == 200, response.text
    return [a for a in response.json()["appointments"] if a["clinician_id"] == removed["leaver"]]


class TestList:
    def test_removal_leaves_them_and_the_owner_and_an_admin_see_them(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811 — the imported fixture
        engine: Engine,
        removed: dict[str, Any],
    ) -> None:
        kept = _row(engine, removed["schema"], _C, removed["upcoming"])
        assert kept["user_id"] == removed["leaver"]
        assert kept["status"] == "confirmed"
        assert kept["start_at"] == removed["soon"]
        schema = removed["schema"]
        own = _book(engine, schema, _C, _chart(engine, schema, _C, "Own"), removed["soon"])
        acting["id"] = _OWNER
        assert own not in {a["id"] for a in api.get(_LIST).json()["appointments"]}
        for who in (_OWNER, _ADMIN):
            listed = _listed(api, acting, who, removed)
            assert [a["id"] for a in listed] == [removed["upcoming"]]
            (entry,) = listed
            assert entry["client_name"] == "Xan Client"
            assert entry["clinician_name"] == "Blair Bose"
            assert entry["primary_clinician_id"] == _C
            assert entry["clinician_options"] == [_C]
            assert {c["user_id"] for c in api.get(_LIST).json()["clinicians"]} >= {_C, _D}

    def test_a_clinician_who_is_not_an_admin_gets_403_everywhere(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811 — the imported fixture
        removed: dict[str, Any],
    ) -> None:
        acting["id"] = _E
        target = f"{_LIST}/{removed['upcoming']}"
        responses = [
            api.get(_LIST),
            api.post(f"{target}/reassign", json={"clinician_id": _C}),
            api.patch(
                target, json={"start_at": (removed["soon"] + timedelta(hours=2)).isoformat()}
            ),
            api.post(f"{target}/cancel"),
        ]
        assert [r.status_code for r in responses] == [403] * 4
        assert len(_listed(api, acting, _OWNER, removed)) == 1

    def test_a_client_nobody_sees_lists_without_a_name_and_can_only_be_cancelled(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811 — the imported fixture
        engine: Engine,
        removed: dict[str, Any],
    ) -> None:
        with engine.begin() as conn:
            _scoped(conn, removed["schema"], _C)
            conn.execute(
                text(
                    "UPDATE patient_clinicians SET expires_at = now()"
                    " WHERE patient_id = CAST(:p AS uuid) AND user_id = CAST(:u AS uuid)"
                ),
                {"p": removed["client"], "u": _C},
            )
        (entry,) = _listed(api, acting, _OWNER, removed)
        assert entry["client_name"] is None
        assert entry["clinician_options"] == []
        target = f"{_LIST}/{removed['upcoming']}"
        refused = api.post(f"{target}/reassign", json={"clinician_id": _C})
        assert refused.status_code == 422, refused.text
        assert api.post(f"{target}/cancel").status_code == 200


class TestActions:
    def test_reassign_books_the_new_clinician_and_cancels_the_original(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811 — the imported fixture
        engine: Engine,
        removed: dict[str, Any],
    ) -> None:
        schema, original = removed["schema"], removed["upcoming"]
        acting["id"] = _ADMIN
        moved = api.post(f"{_LIST}/{original}/reassign", json={"clinician_id": _C})
        assert moved.status_code == 200, moved.text
        new_id = moved.json()["appointment_id"]
        new = _row(engine, schema, _C, new_id)
        assert (new["user_id"], new["patient_id"], new["status"]) == (
            _C,
            removed["client"],
            "confirmed",
        )
        assert new["start_at"] == removed["soon"]
        old = _row(engine, schema, _C, original)
        assert (old["status"], old["superseded_by_id"], old["cancelled_by_id"]) == (
            "cancelled",
            new_id,
            _ADMIN,
        )
        assert _listed(api, acting, _OWNER, removed) == []
        again = api.post(f"{_LIST}/{original}/reassign", json={"clinician_id": _C})
        assert again.status_code == 404, again.text

    def test_reassign_refuses_who_cannot_take_it_and_a_taken_calendar(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811 — the imported fixture
        engine: Engine,
        removed: dict[str, Any],
    ) -> None:
        schema, target = removed["schema"], f"{_LIST}/{removed['upcoming']}/reassign"
        acting["id"] = _OWNER
        for who in (_D, removed["leaver"], str(uuid.uuid4())):
            refused = api.post(target, json={"clinician_id": who})
            assert refused.status_code == 422, refused.text
        own = _chart(engine, schema, _C, "Busy")
        _book(engine, schema, _C, own, removed["soon"] + timedelta(minutes=20))
        clash = api.post(target, json={"clinician_id": _C})
        assert clash.status_code == 409, clash.text
        assert _row(engine, schema, _C, removed["upcoming"])["status"] == "confirmed"
        assert len(_listed(api, acting, _OWNER, removed)) == 1

    def test_reschedule_moves_it_and_it_stays_listed(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811 — the imported fixture
        engine: Engine,
        removed: dict[str, Any],
    ) -> None:
        schema, original = removed["schema"], removed["upcoming"]
        later = removed["soon"] + timedelta(days=2)
        acting["id"] = _OWNER
        moved = api.patch(f"{_LIST}/{original}", json={"start_at": later.isoformat()})
        assert moved.status_code == 200, moved.text
        new_id = moved.json()["appointment_id"]
        new = _row(engine, schema, _C, new_id)
        assert (new["user_id"], new["start_at"]) == (removed["leaver"], later)
        old = _row(engine, schema, _C, original)
        assert (old["status"], old["superseded_by_id"], old["cancelled_by_id"]) == (
            "cancelled",
            new_id,
            _OWNER,
        )
        assert [a["id"] for a in _listed(api, acting, _ADMIN, removed)] == [new_id]

    def test_cancel_records_who_and_a_second_cancel_is_404(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811 — the imported fixture
        engine: Engine,
        removed: dict[str, Any],
    ) -> None:
        target = f"{_LIST}/{removed['upcoming']}/cancel"
        acting["id"] = _ADMIN
        assert api.post(target).status_code == 200
        old = _row(engine, removed["schema"], _C, removed["upcoming"])
        assert (old["status"], old["cancelled_by_id"]) == ("cancelled", _ADMIN)
        assert api.post(target).status_code == 404
        assert _listed(api, acting, _OWNER, removed) == []

    def test_anything_but_a_removed_clinicians_upcoming_appointment_is_404(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811 — the imported fixture
        engine: Engine,
        removed: dict[str, Any],
    ) -> None:
        schema = removed["schema"]
        own = _book(engine, schema, _C, _chart(engine, schema, _C, "Own"), removed["soon"])
        acting["id"] = _OWNER
        later = (removed["soon"] + timedelta(hours=3)).isoformat()
        for appointment_id in (own, removed["past"], removed["cancelled"], str(uuid.uuid4())):
            target = f"{_LIST}/{appointment_id}"
            for response in (
                api.post(f"{target}/reassign", json={"clinician_id": _C}),
                api.patch(target, json={"start_at": later}),
                api.post(f"{target}/cancel"),
            ):
                assert response.status_code == 404, (appointment_id, response.text)
        assert _row(engine, schema, _C, own)["status"] == "confirmed"
