# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The practice calendar and per-clinician summary, on the real stack under row-level security.

One practice: the owner, B (an admin), clinicians A and C, and the outsider,
a member who is neither owner nor admin and holds nothing. The owner
co-treats Y, covers V for C, and held a grant on R that has ended. C also
holds D, a deleted client with a completed visit, and Ina, who is inactive.

What each test would catch: a colleague's client named to an owner with no
grant on them, or a granted one left unnamed; a covering or ended grant
read wrongly; cancelled visits or meetings, or a deleted client's visits,
shown or counted; an inactive client, a deleted note or session, or a claim
paid outside the window counted; a group shown
once per leader or member; a summary count attributed to the wrong
clinician, or a clinician with nothing left out; a client id or name in the
summary; anyone but the owner or an admin let into the summary; a window
past 62 days.

Run: ``make test-integration``.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from tests_integration.api.test_coverage import _scoped
from tests_integration.api.test_patient_clinicians_routes import (  # noqa: F401 — fixtures
    _A,
    _B,
    _C,
    _CLINICIANS,
    _OUTSIDER,
    _OWNER,
    tenant_schema,
)

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Connection, Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_START = datetime(2026, 3, 2, tzinfo=UTC)
_END = _START + timedelta(days=7)
_WINDOW = {"start": _START.isoformat(), "end": _END.isoformat()}
_ADMIN = _B
#: Notes are aged from now, not from the window: their sessions were ten days ago.
_NOTE_AGE = timedelta(days=10)


def _at(day: int, hour: int = 10) -> datetime:
    return _START + timedelta(days=day, hours=hour)


@dataclass
class _World:
    clients: dict[str, str] = field(default_factory=dict)
    visits: dict[str, str] = field(default_factory=dict)
    meeting: str = ""


def _client(
    conn: Connection, schema: str, primary: str, first_name: str, status: str = "active"
) -> str:
    pid = str(uuid.uuid4())
    _scoped(conn, schema, primary)
    conn.execute(
        text(
            "INSERT INTO patients (id, first_name, last_name, first_name_lower, "
            "last_name_lower, status, session_count, created_at, updated_at) "
            "VALUES (CAST(:p AS uuid), :f, 'Client', lower(:f), 'client', :st, 0, "
            "now(), now())"
        ),
        {"p": pid, "f": first_name, "st": status},
    )
    _grant(conn, schema, primary, pid, "primary")
    return pid


def _grant(
    conn: Connection,
    schema: str,
    user_id: str,
    pid: str,
    role: str,
    window: tuple[datetime, datetime] | None = None,
) -> None:
    _scoped(conn, schema, user_id)
    starts, expires = window or (None, None)
    conn.execute(
        text(
            "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role, starts_at, "
            "expires_at) VALUES (CAST(:p AS uuid), :u, :u, :r, :s, :e)"
        ),
        {"p": pid, "u": user_id, "r": role, "s": starts, "e": expires},
    )


def _visit(
    conn: Connection, schema: str, clinician: str, pid: str, start: datetime, status: str
) -> str:
    vid = str(uuid.uuid4())
    _scoped(conn, schema, clinician)
    conn.execute(
        text(
            "INSERT INTO appointments (id, user_id, patient_id, title, start_at, end_at, "
            "duration_minutes, status, session_type, is_exception, reminder_24h_sent, "
            "reminder_1h_sent, created_at) VALUES (CAST(:id AS uuid), CAST(:u AS uuid), "
            "CAST(:p AS uuid), 'Session', :s, :s + interval '50 minutes', 50, :st, "
            "'individual', false, false, false, now())"
        ),
        {"id": vid, "u": clinician, "p": pid, "s": start, "st": status},
    )
    return vid


def _note(
    conn: Connection,
    schema: str,
    clinician: str,
    pid: str,
    status: str,
    *,
    finalized: bool,
    deleted: str = "",
) -> None:
    """An aged session with one note; ``deleted`` is "note" or "session" to soft-delete it."""
    sid = str(uuid.uuid4())
    now = datetime.now(UTC)
    _scoped(conn, schema, clinician)
    conn.execute(
        text(
            "INSERT INTO therapy_sessions (id, user_id, patient_id, session_date, "
            "session_number, status, transcript, deleted_at, created_at) VALUES "
            "(CAST(:s AS uuid), CAST(:u AS uuid), CAST(:p AS uuid), :d, 1, :st, '{}', :del, "
            "now())"
        ),
        {
            "s": sid,
            "u": clinician,
            "p": pid,
            "d": now - _NOTE_AGE,
            "st": status,
            "del": now if deleted == "session" else None,
        },
    )
    conn.execute(
        text(
            "INSERT INTO notes (id, patient_id, session_id, note_type, content, status, "
            "author_user_id, restricted, finalized_at, deleted_at, created_at, updated_at) "
            "VALUES (gen_random_uuid(), CAST(:p AS uuid), CAST(:s AS uuid), 'soap', '{}', "
            "'complete', CAST(:u AS uuid), false, :f, :del, now(), now())"
        ),
        {
            "p": pid,
            "s": sid,
            "u": clinician,
            "f": now if finalized else None,
            "del": now if deleted == "note" else None,
        },
    )


def _claim(
    conn: Connection,
    schema: str,
    clinician: str,
    pid: str,
    visit: str,
    state: str,
    paid_cents: int = 0,
    adjudicated_at: datetime | None = None,
) -> str:
    """A one-line claim for ``visit``; adjudicated mid-window when anything was paid."""
    adjudicated = adjudicated_at or (_at(3) if paid_cents else None)
    payer, coverage, claim = (str(uuid.uuid4()) for _ in range(3))
    _scoped(conn, schema, clinician)
    conn.execute(
        text(
            "INSERT INTO payers (id, name, payer_id, created_at, updated_at) "
            "VALUES (CAST(:p AS uuid), 'Acme Health', :code, now(), now())"
        ),
        {"p": payer, "code": payer[:8]},
    )
    conn.execute(
        text(
            "INSERT INTO patient_coverage (id, patient_id, payer_id, member_id, "
            "subscriber_relationship, active, created_at, updated_at) VALUES "
            "(CAST(:c AS uuid), CAST(:p AS uuid), CAST(:payer AS uuid), 'M1', 'self', true, "
            "now(), now())"
        ),
        {"c": coverage, "p": pid, "payer": payer},
    )
    conn.execute(
        text(
            "INSERT INTO claims (id, control_number, patient_id, coverage_id, payer_id, state, "
            "frequency_code, total_charge_cents, total_paid_cents, diagnosis_codes, "
            "billing_snapshot, subscriber_snapshot, adjudicated_at, created_at, updated_at) "
            "VALUES (CAST(:k AS uuid), :n, CAST(:p AS uuid), CAST(:c AS uuid), "
            "CAST(:payer AS uuid), :st, '1', 15000, :paid, '[]', '{}', '{}', :adj, now(), now())"
        ),
        {
            "k": claim,
            "n": claim[:17],
            "p": pid,
            "c": coverage,
            "payer": payer,
            "st": state,
            "paid": paid_cents,
            "adj": adjudicated,
        },
    )
    conn.execute(
        text(
            "INSERT INTO claim_lines (id, claim_id, patient_id, appointment_id, line_number, "
            "line_control_number, service_date, cpt, modifiers, charge_cents, dx_pointers, "
            "paid_cents, created_at) VALUES (gen_random_uuid(), CAST(:k AS uuid), "
            "CAST(:p AS uuid), CAST(:v AS uuid), 1, 'L1', '2026-03-03', '90837', '[]', 15000, "
            "'[]', :paid, now())"
        ),
        {"k": claim, "p": pid, "v": visit, "paid": paid_cents},
    )
    return claim


_PART_REFUNDED = {"status": "part_refunded", "refunded": 1500}


def _charge(conn: Connection, schema: str, clinician: str, pid: str, **row: object) -> None:
    values = {
        "visit": None,
        "claim": None,
        "status": "succeeded",
        "method": "card",
        "reason": None,
        "refunded": 0,
        "at": _at(3),
        **row,
    }
    _scoped(conn, schema, clinician)
    conn.execute(
        text(
            "INSERT INTO patient_charges (id, patient_id, appointment_id, claim_id, amount_cents, "
            "status, kind, method, write_off_reason, refunded_cents, created_by_user_id, "
            "created_at) VALUES (CAST(gen_random_uuid() AS text), CAST(:p AS uuid), "
            "CAST(:visit AS uuid), CAST(:claim AS uuid), :cents, :status, :kind, :method, "
            ":reason, :refunded, :u, :at)"
        ),
        {"p": pid, "u": clinician, **values},
    )


def _group(conn: Connection, schema: str, lead: str, co_lead: str) -> str:
    """A group led by ``lead`` with ``co_lead``: one meeting in the window, one cancelled."""
    gid, meeting = str(uuid.uuid4()), str(uuid.uuid4())
    _scoped(conn, schema, lead)
    conn.execute(
        text(
            "INSERT INTO groups (id, name, kind, capacity, place, weekday, start_time, "
            "duration_minutes, starts_on, note_shape, created_by, created_at, updated_at) "
            "VALUES (:g, 'Tuesday group', 'therapy', 8, 'in_person', 1, '18:00', 90, "
            "'2026-03-01', 'summary_and_member_note', :u, now(), now())"
        ),
        {"g": gid, "u": lead},
    )
    conn.execute(
        text(
            "INSERT INTO group_leaders (group_id, user_id, role) "
            "VALUES (:g, :l, 'lead'), (:g, :c, 'co_lead')"
        ),
        {"g": gid, "l": lead, "c": co_lead},
    )
    for sid, day, status in ((meeting, 1, "scheduled"), (str(uuid.uuid4()), 2, "cancelled")):
        conn.execute(
            text(
                "INSERT INTO group_sessions (id, group_id, start_at, end_at, status) "
                "VALUES (:s, :g, :start, :start + interval '90 minutes', :st)"
            ),
            {"s": sid, "g": gid, "start": _at(day, 18), "st": status},
        )
    return meeting


@pytest.fixture(scope="module")
def schema(request: pytest.FixtureRequest) -> str:
    """The practice from ``test_patient_clinicians_routes``: owner, A, B, C and the outsider."""
    return request.getfixturevalue("tenant_schema")


@pytest.fixture
def signed_in(request: pytest.FixtureRequest) -> dict[str, str]:
    """Who the real route stack is signed in as (``acting`` from the same module)."""
    return request.getfixturevalue("acting")


@pytest.fixture(scope="module")
def world(engine: Engine, schema: str) -> _World:
    s, w = schema, _World()
    now = datetime.now(UTC)
    with engine.begin() as conn:
        _scoped(conn, s, _OWNER)
        conn.execute(
            text(
                "INSERT INTO practice_admins (user_id, granted_by, granted_at) "
                "VALUES (CAST(:a AS uuid), CAST(:o AS uuid), now())"
            ),
            {"a": _ADMIN, "o": _OWNER},
        )
        c = w.clients
        for name, primary in (("Xan", _A), ("Yara", _A), ("Rory", _A), ("Wren", _C), ("Vik", _C)):
            c[name] = _client(conn, s, primary, name)
        c["Dee"] = _client(conn, s, _C, "Dee")
        c["Ina"] = _client(conn, s, _C, "Ina", status="inactive")
        _grant(conn, s, _OWNER, c["Yara"], "co_treating")
        _grant(
            conn,
            s,
            _OWNER,
            c["Vik"],
            "covering",
            (now - timedelta(days=1), now + timedelta(days=1)),
        )
        _grant(
            conn,
            s,
            _OWNER,
            c["Rory"],
            "co_treating",
            (now - timedelta(days=9), now - timedelta(days=1)),
        )

        v = w.visits
        for key, clinician, client, day, status in (
            ("x", _A, "Xan", 0, "confirmed"),
            ("y", _A, "Yara", 1, "completed"),
            ("x_cancelled", _A, "Xan", 2, "cancelled"),
            ("x_outside", _A, "Xan", 9, "confirmed"),
            ("r", _A, "Rory", 3, "confirmed"),
            ("r_pending", _A, "Rory", 4, "pending"),
            ("w_no_show", _C, "Wren", 1, "no_show"),
            ("v", _C, "Vik", 2, "confirmed"),
            ("d_deleted", _C, "Dee", 5, "completed"),
        ):
            v[key] = _visit(conn, s, clinician, c[client], _at(day), status)
        # Deleting a client soft-deletes their sessions and notes, not their visits.
        _scoped(conn, s, _C)
        deleted = conn.execute(
            text("UPDATE patients SET deleted_at = now() WHERE id = CAST(:p AS uuid)"),
            {"p": c["Dee"]},
        )
        assert deleted.rowcount == 1

        _note(conn, s, _A, c["Xan"], "pending_review", finalized=False)
        _note(conn, s, _A, c["Xan"], "pending_review", finalized=True)
        _note(conn, s, _A, c["Yara"], "imported", finalized=False)
        _note(conn, s, _C, c["Wren"], "pending_review", finalized=False, deleted="note")
        _note(conn, s, _C, c["Wren"], "pending_review", finalized=False, deleted="session")

        _claim(conn, s, _A, c["Xan"], v["x"], "submitted")
        _claim(conn, s, _A, c["Yara"], v["y"], "denied")
        paid = _claim(conn, s, _C, c["Vik"], v["v"], "paid", paid_cents=8000)
        _claim(
            conn, s, _C, c["Wren"], v["w_no_show"], "paid", paid_cents=3000, adjudicated_at=_at(-20)
        )

        _charge(conn, s, _A, c["Yara"], visit=v["y"], cents=15000, kind="session")
        _charge(conn, s, _A, c["Yara"], visit=v["y"], cents=7000, kind="session", at=_at(-30))
        _charge(conn, s, _A, c["Xan"], visit=v["x"], cents=9000, kind="session", status="failed")
        _charge(
            conn,
            s,
            _A,
            c["Xan"],
            visit=v["x"],
            cents=1000,
            kind="write_off",
            method=None,
            reason="courtesy",
        )
        _charge(conn, s, _C, c["Vik"], claim=paid, cents=5000, kind="payment")
        _charge(conn, s, _C, c["Vik"], claim=paid, cents=4000, kind="payment", **_PART_REFUNDED)
        _charge(conn, s, _A, c["Xan"], cents=2000, kind="payment")

        w.meeting = _group(conn, s, _C, _A)
    return w


def _get(api: TestClient, signed_in: dict[str, str], who: str, path: str, **params: str) -> dict:
    signed_in["id"] = who
    response = api.get(path, params={**_WINDOW, **params})
    assert response.status_code == 200, response.text
    return response.json()


def _blocks(api: TestClient, signed_in: dict[str, str], who: str) -> dict[str, dict]:
    return {b["id"]: b for b in _get(api, signed_in, who, "/api/practice/calendar")["blocks"]}


class TestCalendar:
    def test_the_owner_sees_every_visit_and_names_only_granted_clients(
        self, api: TestClient, signed_in: dict[str, str], world: _World
    ) -> None:
        v, c = world.visits, world.clients
        blocks = _blocks(api, signed_in, _OWNER)

        assert set(blocks) == {
            v["x"],
            v["y"],
            v["r"],
            v["r_pending"],
            v["w_no_show"],
            v["v"],
            world.meeting,
        }
        named = {
            i: (b["patient_id"], b["first_name"]) for i, b in blocks.items() if b["patient_id"]
        }
        # D's visit is gone with D. Y is named by co-treating, V by covering; R's grant
        # has ended, so neither of R's blocks.
        assert named == {v["y"]: (c["Yara"], "Yara"), v["v"]: (c["Vik"], "Vik")}
        assert blocks[v["x"]]["clinician_ids"] == [_A]
        assert blocks[v["x"]]["first_name"] is None
        assert blocks[v["x"]]["last_name"] is None
        assert blocks[v["w_no_show"]]["status"] == "no_show"

    def test_a_group_meets_as_one_block_with_its_leaders(
        self, api: TestClient, signed_in: dict[str, str], world: _World
    ) -> None:
        groups = [b for b in _blocks(api, signed_in, _OWNER).values() if b["kind"] == "group"]
        assert [(b["id"], b["clinician_ids"], b["group_name"]) for b in groups] == [
            (world.meeting, [_C, _A], "Tuesday group")
        ]
        assert groups[0]["patient_id"] is None

    def test_an_admin_with_no_grants_sees_every_block_and_no_name(
        self, api: TestClient, signed_in: dict[str, str], world: _World
    ) -> None:
        blocks = _blocks(api, signed_in, _ADMIN)
        assert len(blocks) == 7
        assert all(b["patient_id"] is None and b["first_name"] is None for b in blocks.values())

    def test_the_view_is_audited_with_the_clients_it_named(
        self,
        api: TestClient,
        signed_in: dict[str, str],
        engine: Engine,
        schema: str,
        world: _World,
    ) -> None:
        _blocks(api, signed_in, _OWNER)
        with engine.begin() as conn:
            _scoped(conn, schema, _OWNER)
            changes, via = conn.execute(
                text(
                    "SELECT changes, via FROM audit_logs WHERE action = 'practice_overview_viewed' "
                    "AND resource_id LIKE 'calendar:%' AND user_id = :u "
                    "ORDER BY timestamp DESC LIMIT 1"
                ),
                {"u": _OWNER},
            ).one()
        assert via == "calendar"
        assert changes["named_patient_ids"] == sorted([world.clients["Yara"], world.clients["Vik"]])


class TestSummary:
    def test_counts_per_clinician_with_a_row_for_everyone(
        self, api: TestClient, signed_in: dict[str, str], world: _World
    ) -> None:
        body = _get(api, signed_in, _OWNER, "/api/practice/summary")
        rows = {r["clinician_id"]: r for r in body["clinicians"]}
        zeros = {
            "active_clients": 0,
            "sessions": 0,
            "group_sessions": 0,
            "unfinalized_notes": 0,
            "open_claims": 0,
            "denied_claims": 0,
            "collected_cents": 0,
            "insurance_paid_cents": 0,
        }

        def counts(user_id: str) -> dict[str, int]:
            return {k: rows[user_id][k] for k in zeros}

        assert set(rows) == set(_CLINICIANS)
        assert counts(_A) == {
            **zeros,
            "active_clients": 3,
            "sessions": 3,
            "group_sessions": 1,
            "unfinalized_notes": 1,
            "open_claims": 1,
            "denied_claims": 1,
            "collected_cents": 15000,
        }
        # D is deleted and Ina inactive; D's completed visit is not a session; the
        # deleted note and session and the claim paid before the window add nothing.
        # The part-refunded payment collects 4000 less its 1500 refund.
        assert counts(_C) == {
            **zeros,
            "active_clients": 2,
            "sessions": 1,
            "group_sessions": 1,
            "collected_cents": 7500,
            "insurance_paid_cents": 8000,
        }
        # The owner co-treats Y; covering V and the ended grant on R are not caseload.
        assert counts(_OWNER) == {**zeros, "active_clients": 1}
        assert counts(_ADMIN) == zeros
        assert counts(_OUTSIDER) == zeros
        assert rows[_A]["name"] == _CLINICIANS[_A][1]
        assert body["unattributed_collected_cents"] == 2000

    def test_no_client_identifier_in_the_response(
        self, api: TestClient, signed_in: dict[str, str], world: _World
    ) -> None:
        body = _get(api, signed_in, _OWNER, "/api/practice/summary")
        assert set(body) == {"clinicians", "unattributed_collected_cents"}
        assert {k for r in body["clinicians"] for k in r} == {
            "clinician_id",
            "name",
            "active_clients",
            "sessions",
            "group_sessions",
            "unfinalized_notes",
            "open_claims",
            "denied_claims",
            "collected_cents",
            "insurance_paid_cents",
        }
        raw = json.dumps(body)
        for name, pid in world.clients.items():
            assert pid not in raw
            assert name not in raw

    def test_a_note_counts_only_once_it_is_older_than_note_days(
        self, api: TestClient, signed_in: dict[str, str], world: _World
    ) -> None:
        def unfinalized(note_days: int) -> int:
            body = _get(api, signed_in, _OWNER, "/api/practice/summary", note_days=str(note_days))
            return next(r for r in body["clinicians"] if r["clinician_id"] == _A)[
                "unfinalized_notes"
            ]

        assert unfinalized(_NOTE_AGE.days - 1) == 1
        assert unfinalized(_NOTE_AGE.days + 1) == 0


class TestWhoMaySee:
    def test_a_clinician_who_is_neither_owner_nor_admin_is_refused_the_summary(
        self, api: TestClient, signed_in: dict[str, str], world: _World
    ) -> None:
        # Their calendar view is test_calendar_visibility_routes's.
        for who in (_A, _OUTSIDER):
            signed_in["id"] = who
            response = api.get("/api/practice/summary", params=_WINDOW)
            assert response.status_code == 403, response.text
            assert response.json()["error"]["code"] == "NOT_PRACTICE_ADMIN"

    def test_an_admin_removed_from_the_practice_is_refused(
        self,
        api: TestClient,
        signed_in: dict[str, str],
        engine: Engine,
        schema: str,
        world: _World,
    ) -> None:
        from app.db.platform_models import EmailTenantMappingRow, PlatformAllowedEmailRow
        from sqlalchemy.orm import Session as OrmSession

        with engine.begin() as conn:
            practice_id = conn.execute(
                text("SELECT id FROM platform.practices WHERE schema_name = :s"), {"s": schema}
            ).scalar_one()
        email = _CLINICIANS[_ADMIN][0]
        with OrmSession(engine) as session:
            # A sign-in the practice manages, as an invited member's is.
            session.add(
                PlatformAllowedEmailRow(
                    email=email, practice_id=practice_id, added_by=_OWNER, added_at=_START
                )
            )
            session.commit()
        try:
            signed_in["id"] = _OWNER
            removed = api.post(
                f"/api/practice/members/{_ADMIN}/remove", json={"default_receiver_id": _A}
            )
            assert removed.status_code == 200, removed.text
            for path in ("/api/practice/calendar", "/api/practice/summary"):
                signed_in["id"] = _ADMIN
                assert api.get(path, params=_WINDOW).status_code == 403
        finally:
            # Put B back as the module's practice had them, for its teardown.
            with OrmSession(engine) as session:
                session.query(PlatformAllowedEmailRow).filter_by(email=email).delete()
                session.merge(
                    EmailTenantMappingRow(
                        email=email,
                        tenant_id=practice_id,
                        practice_id=practice_id,
                        created_at=datetime.now(UTC),
                    )
                )
                session.commit()

    @pytest.mark.parametrize(
        ("start", "end"),
        [
            (_START, _START + timedelta(days=63)),
            (_START, _START),
            (_START.replace(tzinfo=None), _END.replace(tzinfo=None)),
        ],
        ids=["longer_than_62_days", "empty", "no_offset"],
    )
    def test_a_window_it_will_not_read_is_refused(
        self,
        api: TestClient,
        signed_in: dict[str, str],
        world: _World,
        start: datetime,
        end: datetime,
    ) -> None:
        signed_in["id"] = _OWNER
        for path in ("/api/practice/calendar", "/api/practice/summary"):
            response = api.get(path, params={"start": start.isoformat(), "end": end.isoformat()})
            assert response.status_code == 422, response.text
