# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A covering clinician's calendar and sessions, on the real stack under row-level security.

The practice of ``test_coverage``: the away clinician, the colleague asked to
cover and a third. The away clinician holds two clients as primary (both
covered once the colleague accepts) and co-treats the third's client (never
covered). The cover is arranged through the real routes.

What each test would catch: a covered client left busy, or an uncovered one
named; a session that cannot be started from a covered visit, or that links
by rewriting the visit's codes; a covering clinician setting codes; the
calendar or the visit still open once the cover has ended, or before it has
begun; in the database itself, a covering write that changes anything but
an unlinked visit's ``session_id``, or that reaches a row without the link armed;
a client merge refused because the covering clinician's pass ran first; and a
second start of the same visit answered without the session that won.

Run: ``make test-integration``.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from app.away.coverage import link_covered_visit
from app.db.rls_inference.covering_link import ARM
from app.patients import merge
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session as OrmSession

from tests_integration.api.test_coverage import (
    _AWAY,
    _COVER,
    _THIRD,
    _answer,
    _away_now,
    _scoped,
    _set_away,
    _today,
)
from tests_integration.api.test_coverage import as_clinician as _as_clinician
from tests_integration.api.test_coverage import clean as _clean
from tests_integration.api.test_coverage import client as _client
from tests_integration.api.test_coverage import seed as _seed
from tests_integration.api.test_coverage import tenant_schema as _tenant_schema

# The practice and signed-in client of test_coverage, as fixtures of this module.
tenant_schema = _tenant_schema
seed = _seed
clean = _clean
as_clinician = _as_clinician
client = _client

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

    from tests_integration.api.test_coverage import _Seed

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

#: A code the bundled catalog knows, so the owner's start would pre-fill it.
_PROBLEM_CODE = "F41.1"


class _Visits:
    def __init__(self, covered: str, later: str, uncovered: str) -> None:
        self.covered, self.later, self.uncovered = covered, later, uncovered


def _visit(engine: Engine, schema: str, pid: str, hours: int) -> str:
    vid = str(uuid.uuid4())
    with engine.begin() as conn:
        _scoped(conn, schema, _AWAY)
        conn.execute(
            text(
                "INSERT INTO appointments (id, user_id, patient_id, title, start_at, end_at, "
                "duration_minutes, status, session_type, is_exception, reminder_24h_sent, "
                "reminder_1h_sent, created_at) VALUES (CAST(:id AS uuid), CAST(:u AS uuid), "
                "CAST(:p AS uuid), 'Session', now() + make_interval(hours => :h), "
                "now() + make_interval(hours => :h) + interval '50 minutes', 50, 'confirmed', "
                "'individual', false, false, false, now())"
            ),
            {"id": vid, "u": _AWAY, "p": pid, "h": hours},
        )
    return vid


@pytest.fixture
def visits(engine: Engine, tenant_schema: str, seed: _Seed, clean: None) -> _Visits:
    covered = seed.away[0]
    with engine.begin() as conn:
        _scoped(conn, tenant_schema, _AWAY)
        conn.execute(text("DELETE FROM appointments"))
        conn.execute(text("DELETE FROM patient_problems"))
        conn.execute(
            text(
                "INSERT INTO patient_problems (id, patient_id, label, icd10_code, status, "
                "position, added_at, updated_at) VALUES (gen_random_uuid(), CAST(:p AS uuid), "
                "'Anxiety', :c, 'active', 0, now(), now())"
            ),
            {"p": covered, "c": _PROBLEM_CODE},
        )
        conn.execute(
            text(
                "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role) "
                "VALUES (CAST(:p AS uuid), :u, :u, 'co_treating') ON CONFLICT DO NOTHING"
            ),
            {"p": seed.thirds, "u": _AWAY},
        )
    return _Visits(
        covered=_visit(engine, tenant_schema, covered, 2),
        later=_visit(engine, tenant_schema, covered, 26),
        uncovered=_visit(engine, tenant_schema, seed.thirds, 4),
    )


def _blocks(api: TestClient, acting: dict[str, str]) -> list[dict]:
    acting["id"] = _COVER
    now = datetime.now(UTC)
    response = api.get(
        "/api/practice/calendar",
        params={
            "start": (now - timedelta(days=1)).isoformat(),
            "end": (now + timedelta(days=6)).isoformat(),
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["blocks"]


def _start(api: TestClient, acting: dict[str, str], visit: str) -> tuple[int, dict]:
    acting["id"] = _COVER
    response = api.post(f"/api/appointments/{visit}/start-session", json={"recording": False})
    return response.status_code, response.json()


def _row(engine: Engine, schema: str, visit: str) -> tuple[str | None, list | None]:
    with engine.begin() as conn:
        _scoped(conn, schema, _AWAY)
        session_id, codes = conn.execute(
            text(
                "SELECT CAST(session_id AS text), diagnosis_codes FROM appointments "
                "WHERE id = CAST(:v AS uuid)"
            ),
            {"v": visit},
        ).one()
    return session_id, codes


def _accept_now(api: TestClient, acting: dict[str, str]) -> dict:
    period = _away_now(api, acting)
    _answer(api, acting, period["id"], "accept")
    return period


class TestWhileCovering:
    def test_covered_clients_are_named_and_the_rest_is_busy(
        self, client: TestClient, as_clinician: dict[str, str], visits: _Visits, seed: _Seed
    ) -> None:
        _accept_now(client, as_clinician)
        blocks = _blocks(client, as_clinician)
        named = {b["id"]: b["first_name"] for b in blocks if b["kind"] == "appointment"}
        assert named == {visits.covered: "Covered0", visits.later: "Covered0"}
        assert all(b["covered"] for b in blocks if b["kind"] == "appointment")
        busy = [b for b in blocks if b["kind"] == "busy"]
        assert len(busy) == 1
        assert busy[0]["clinician_ids"] == [_AWAY]
        assert busy[0]["id"] is None

    def test_the_session_starts_from_a_covered_visit_and_links_only_itself(
        self,
        client: TestClient,
        as_clinician: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        visits: _Visits,
    ) -> None:
        _accept_now(client, as_clinician)
        status, body = _start(client, as_clinician, visits.covered)
        assert status == 201, body
        session_id, codes = _row(engine, tenant_schema, visits.covered)
        assert session_id == body["id"]
        # The away clinician's own start would have pre-filled the active problem.
        assert codes is None
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _COVER)
            owner = conn.execute(
                text("SELECT CAST(user_id AS text) FROM therapy_sessions WHERE id = :s"),
                {"s": body["id"]},
            ).scalar_one()
        assert owner == _COVER
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _COVER)
            updates = conn.execute(
                text(
                    "SELECT count(*) FROM audit_logs WHERE action = 'appointment_updated' "
                    "AND resource_id = :v"
                ),
                {"v": visits.covered},
            ).scalar_one()
        # Nor is a code pre-fill recorded that never happened.
        assert updates == 0

        again, _ = _start(client, as_clinician, visits.covered)
        assert again == 409

    def test_the_covering_clinician_cannot_set_the_visits_codes(
        self,
        client: TestClient,
        as_clinician: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        visits: _Visits,
    ) -> None:
        _accept_now(client, as_clinician)
        as_clinician["id"] = _COVER
        response = client.patch(
            f"/api/appointments/{visits.covered}", json={"diagnosis_codes": [_PROBLEM_CODE]}
        )
        assert response.status_code == 403, response.text
        assert _row(engine, tenant_schema, visits.covered) == (None, None)

    def test_the_visit_of_a_client_not_covered_stays_closed(
        self, client: TestClient, as_clinician: dict[str, str], visits: _Visits
    ) -> None:
        _accept_now(client, as_clinician)
        status, _ = _start(client, as_clinician, visits.uncovered)
        assert status == 404


class TestOutsideTheCover:
    def test_ending_the_away_period_early_closes_the_calendar_and_the_visit(
        self, client: TestClient, as_clinician: dict[str, str], visits: _Visits
    ) -> None:
        period = _accept_now(client, as_clinician)
        assert _start(client, as_clinician, visits.covered)[0] == 201
        as_clinician["id"] = _AWAY
        ended = client.post(f"/api/away-periods/{period['id']}/end")
        assert ended.status_code == 200, ended.text

        assert {b["kind"] for b in _blocks(client, as_clinician)} == {"busy"}
        status, _ = _start(client, as_clinician, visits.later)
        assert status == 404

    def test_a_cover_not_yet_begun_opens_nothing(
        self, client: TestClient, as_clinician: dict[str, str], visits: _Visits
    ) -> None:
        start = _today() + timedelta(days=3)
        period = _set_away(client, as_clinician, start=start, end=start + timedelta(days=2))
        _answer(client, as_clinician, period["id"], "accept")

        assert {b["kind"] for b in _blocks(client, as_clinician)} == {"busy"}
        status, _ = _start(client, as_clinician, visits.covered)
        assert status == 404


class TestTheDatabaseGuard:
    """The policy and trigger hold without the route: what a covering write may change."""

    def _update(
        self, engine: Engine, schema: str, who: str, sql: str, *, armed: bool = True, **params: str
    ) -> int:
        with engine.begin() as conn:
            _scoped(conn, schema, who)
            conn.execute(text(ARM), {"on": "on" if armed else ""})
            return conn.execute(text(sql), params).rowcount

    def _session(self, engine: Engine, schema: str, pid: str) -> str:
        sid = str(uuid.uuid4())
        with engine.begin() as conn:
            _scoped(conn, schema, _COVER)
            conn.execute(
                text(
                    "INSERT INTO therapy_sessions (id, user_id, patient_id, session_date, "
                    "session_number, status, transcript, created_at) VALUES (CAST(:s AS uuid), "
                    "CAST(:u AS uuid), CAST(:p AS uuid), now(), 1, 'scheduled', '{}', now())"
                ),
                {"s": sid, "u": _COVER, "p": pid},
            )
        return sid

    def test_a_covering_write_may_only_link_an_unlinked_visit(
        self,
        client: TestClient,
        as_clinician: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        seed: _Seed,
        visits: _Visits,
    ) -> None:
        _accept_now(client, as_clinician)
        s = tenant_schema
        mine = self._session(engine, s, seed.away[0])
        link = "UPDATE appointments SET session_id = CAST(:s AS uuid) WHERE id = CAST(:v AS uuid)"
        with pytest.raises(DBAPIError, match="only links a session"):
            self._update(
                engine,
                s,
                _COVER,
                "UPDATE appointments SET session_id = CAST(:s AS uuid), notes = 'x' "
                "WHERE id = CAST(:v AS uuid)",
                s=mine,
                v=visits.covered,
            )
        assert self._update(engine, s, _COVER, link, s=mine, v=visits.covered) == 1
        # Linked now: neither relinking nor unlinking reaches the row.
        assert self._update(engine, s, _COVER, link, s=mine, v=visits.covered) == 0
        unlink = "UPDATE appointments SET session_id = NULL WHERE id = CAST(:v AS uuid)"
        assert self._update(engine, s, _COVER, unlink, v=visits.covered) == 0
        # A client the colleague does not cover is not theirs to link.
        assert self._update(engine, s, _COVER, link, s=mine, v=visits.uncovered) == 0
        # The third, who covers nobody, reaches nothing.
        assert self._update(engine, s, _THIRD, link, s=mine, v=visits.later) == 0
        # The visit's own clinician still writes every column.
        own = (
            "UPDATE appointments SET notes = 'mine', session_id = NULL WHERE id = CAST(:v AS uuid)"
        )
        assert self._update(engine, s, _AWAY, own, v=visits.covered) == 1

    def test_unarmed_a_covering_write_reaches_nothing(
        self,
        client: TestClient,
        as_clinician: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        seed: _Seed,
        visits: _Visits,
    ) -> None:
        _accept_now(client, as_clinician)
        s = tenant_schema
        mine = self._session(engine, s, seed.away[0])
        link = "UPDATE appointments SET session_id = CAST(:s AS uuid) WHERE id = CAST(:v AS uuid)"
        assert self._update(engine, s, _COVER, link, armed=False, s=mine, v=visits.covered) == 0
        # The client merge's per-clinician move, run as the covering clinician.
        move = (
            "UPDATE appointments AS t SET patient_id = CAST(:b AS uuid) "
            "WHERE t.patient_id = CAST(:a AS uuid)"
        )
        moved = self._update(engine, s, _COVER, move, armed=False, a=seed.away[0], b=seed.away[1])
        assert moved == 0
        assert _row(engine, s, visits.covered) == (None, None)

    def test_a_second_link_answers_with_the_session_that_won(
        self,
        client: TestClient,
        as_clinician: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        seed: _Seed,
        visits: _Visits,
    ) -> None:
        _accept_now(client, as_clinician)
        first = self._session(engine, tenant_schema, seed.away[0])
        second = self._session(engine, tenant_schema, seed.away[0])
        now = datetime.now(UTC)
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _COVER)
            orm = OrmSession(bind=conn)
            assert link_covered_visit(orm, visits.covered, first, now) == first
            assert link_covered_visit(orm, visits.covered, second, now) == first
            # Disarmed again: an ordinary write to another unlinked visit reaches nothing.
            stray = (
                "UPDATE appointments SET session_id = CAST(:s AS uuid) WHERE id = CAST(:v AS uuid)"
            )
            assert conn.execute(text(stray), {"s": second, "v": visits.later}).rowcount == 0
        assert _row(engine, tenant_schema, visits.covered) == (first, None)

    def test_without_row_security_the_guard_acts_only_when_armed(
        self,
        client: TestClient,
        as_clinician: dict[str, str],
        tenant_schema: str,
        visits: _Visits,
    ) -> None:
        """A connection that bypasses row security, as a compose stack's: the trigger alone."""
        url = os.environ.get("INTEGRATION_SUPERUSER_DATABASE_URL")
        if not url:
            pytest.skip("INTEGRATION_SUPERUSER_DATABASE_URL is not set")
        _accept_now(client, as_clinician)
        superuser = create_engine(url)
        edit = "UPDATE appointments SET notes = 'moved' WHERE id = CAST(:v AS uuid)"
        try:
            # Unarmed, a colleague's write is whatever the connection allows, as on main.
            moved = self._update(
                superuser, tenant_schema, _COVER, edit, armed=False, v=visits.covered
            )
            assert moved == 1
            with pytest.raises(DBAPIError, match="only links a session"):
                self._update(superuser, tenant_schema, _COVER, edit, v=visits.covered)
        finally:
            superuser.dispose()


def _chart(engine: Engine, schema: str, created: str) -> str:
    pid = str(uuid.uuid4())
    with engine.begin() as conn:
        _scoped(conn, schema, _AWAY)
        conn.execute(
            text(
                "INSERT INTO patients (id, first_name, last_name, first_name_lower, "
                "last_name_lower, status, session_count, created_at, updated_at) "
                "VALUES (CAST(:p AS uuid), 'Dup', 'Client', 'dup', 'client', 'active', 0, "
                "CAST(:c AS timestamptz), now())"
            ),
            {"p": pid, "c": created},
        )
        conn.execute(
            text(
                "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role) "
                "VALUES (CAST(:p AS uuid), :u, :u, 'primary')"
            ),
            {"p": pid, "u": _AWAY},
        )
    return pid


class TestClientMergeWhileCovering:
    def test_a_covered_client_merges_with_the_covering_clinicians_pass_first(
        self,
        client: TestClient,
        as_clinician: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        visits: _Visits,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        older = _chart(engine, tenant_schema, "2025-01-01T00:00:00Z")
        newer = _chart(engine, tenant_schema, "2026-01-01T00:00:00Z")
        _visit(engine, tenant_schema, newer, 3)
        _accept_now(client, as_clinician)
        listed = merge.practice_clinicians
        # The bug showed only when the covering clinician's move ran before the visit's own.
        monkeypatch.setattr(
            merge,
            "practice_clinicians",
            lambda session, schema: sorted(listed(session, schema), key=lambda u: u != _COVER),
        )
        as_clinician["id"] = _AWAY
        response = client.post(
            f"/api/patients/{newer}/merge",
            json={"other_id": older, "confirm_same_person": True, "confirm_last_name": "client"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["moved"]["appointments"] == 1
