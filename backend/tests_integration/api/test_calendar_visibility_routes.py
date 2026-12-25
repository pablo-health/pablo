# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Seeing colleagues' calendars, on the real stack under row-level security.

One practice: the owner, B (an admin), A (whose calendar is read) and C (the
viewer). A sees X, whom C may also hold a grant on, and Z, whom only A
holds. C sees W, C's own client. A is away and has asked C to cover.

Each matrix case gives C one relationship to X and one level, then reads the
practice calendar as C. What it would catch: a client named without a grant
in force, or named at ``availability`` without covering; a busy block
carrying anything but who and when; ``off`` letting a viewer in who covers
nobody, or showing more than the covered colleague; a covering grant read
before it starts or after it ends; the owner's or an admin's view changed by
a level; a removed clinician let in; a level set by anyone but the owner or
an admin, or changed without an audit row.

Run: ``make test-integration``.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from tests_integration.api.test_coverage import _scoped
from tests_integration.api.test_patient_clinicians_routes import _A, _B, _C, _CLINICIANS, _OWNER
from tests_integration.api.test_patient_clinicians_routes import tenant_schema as _tenant_schema

#: The practice of test_patient_clinicians_routes: the owner, A, B, C and one more.
tenant_schema = _tenant_schema

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Connection, Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_START = datetime(2026, 3, 2, tzinfo=UTC)
_WINDOW = {"start": _START.isoformat(), "end": (_START + timedelta(days=7)).isoformat()}
_ADMIN = _B
_LEVELS = ("off", "availability", "full")
_DAY = timedelta(days=1)
#: C's relationship to X: (role, starts_at offset, expires_at offset) from now.
_CASES: dict[str, tuple[str, timedelta | None, timedelta | None] | None] = {
    "no_grant": None,
    "primary": ("primary", None, None),
    "co_treating": ("co_treating", None, None),
    "supervisor": ("supervisor", None, None),
    "covering_live": ("covering", -_DAY, _DAY),
    "covering_not_started": ("covering", _DAY, 2 * _DAY),
    "covering_ended": ("covering", -2 * _DAY, -_DAY),
}
_IN_FORCE = {"primary", "co_treating", "supervisor", "covering_live"}


def _patient(conn: Connection, schema: str, holder: str, role: str, first_name: str) -> str:
    pid = str(uuid.uuid4())
    _scoped(conn, schema, holder)
    conn.execute(
        text(
            "INSERT INTO patients (id, first_name, last_name, first_name_lower, "
            "last_name_lower, status, session_count, created_at, updated_at) "
            "VALUES (CAST(:p AS uuid), :f, 'Client', lower(:f), 'client', 'active', 0, "
            "now(), now())"
        ),
        {"p": pid, "f": first_name},
    )
    conn.execute(
        text(
            "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role) "
            "VALUES (CAST(:p AS uuid), :u, :u, :r)"
        ),
        {"p": pid, "u": holder, "r": role},
    )
    return pid


def _visit(conn: Connection, schema: str, clinician: str, pid: str, day: int) -> str:
    vid = str(uuid.uuid4())
    _scoped(conn, schema, clinician)
    conn.execute(
        text(
            "INSERT INTO appointments (id, user_id, patient_id, title, start_at, end_at, "
            "duration_minutes, status, session_type, is_exception, reminder_24h_sent, "
            "reminder_1h_sent, created_at) VALUES (CAST(:id AS uuid), CAST(:u AS uuid), "
            "CAST(:p AS uuid), 'Session', :s, :s + interval '50 minutes', 50, 'confirmed', "
            "'individual', false, false, false, now())"
        ),
        {"id": vid, "u": clinician, "p": pid, "s": _START + timedelta(days=day, hours=10)},
    )
    return vid


@pytest.fixture(scope="module")
def world(engine: Engine, tenant_schema: str) -> dict[str, str]:
    s = tenant_schema
    with engine.begin() as conn:
        _scoped(conn, s, _OWNER)
        conn.execute(
            text(
                "INSERT INTO practice_admins (user_id, granted_by, granted_at) "
                "VALUES (CAST(:a AS uuid), CAST(:o AS uuid), now())"
            ),
            {"a": _ADMIN, "o": _OWNER},
        )
        x = _patient(conn, s, _A, "co_treating", "Xan")
        z = _patient(conn, s, _A, "primary", "Zed")
        w = _patient(conn, s, _C, "primary", "Wren")
        period = str(uuid.uuid4())
        _scoped(conn, s, _A)
        conn.execute(
            text(
                "INSERT INTO clinician_away_periods (id, user_id, start_date, end_date, "
                "return_date, covering_user_id, coverage_status, acknowledgment_text, "
                "created_at, updated_at) VALUES (CAST(:id AS uuid), CAST(:u AS uuid), "
                "current_date - 1, current_date + 1, current_date + 2, CAST(:c AS uuid), "
                "'accepted', 'Away.', now(), now())"
            ),
            {"id": period, "u": _A, "c": _C},
        )
        return {
            "x": x,
            "z": z,
            "w": w,
            "period": period,
            "vx": _visit(conn, s, _A, x, 0),
            "vz": _visit(conn, s, _A, z, 1),
            "vw": _visit(conn, s, _C, w, 2),
        }


@pytest.fixture(autouse=True)
def _levels_reset(engine: Engine, tenant_schema: str) -> Iterator[None]:
    yield
    with engine.begin() as conn:
        _scoped(conn, tenant_schema, _OWNER)
        conn.execute(text("DELETE FROM clinician_calendar_visibility"))


def _relate(engine: Engine, schema: str, world: dict[str, str], case: str) -> None:
    """Give C exactly ``case``'s grant on X, and nothing else on it."""
    spec = _CASES[case]
    now = datetime.now(UTC)
    with engine.begin() as conn:
        _scoped(conn, schema, _C)
        conn.execute(
            text("DELETE FROM patient_clinicians WHERE user_id = :u AND patient_id = :p"),
            {"u": _C, "p": world["x"]},
        )
        if spec is None:
            return
        role, starts, expires = spec
        conn.execute(
            text(
                "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role, "
                "starts_at, expires_at, away_period_id) VALUES (CAST(:p AS uuid), :u, :u, :r, "
                ":s, :e, CAST(:ap AS uuid))"
            ),
            {
                "p": world["x"],
                "u": _C,
                "r": role,
                "s": None if starts is None else now + starts,
                "e": None if expires is None else now + expires,
                "ap": world["period"] if role == "covering" else None,
            },
        )


def _level(engine: Engine, schema: str, who: str, level: str) -> None:
    with engine.begin() as conn:
        _scoped(conn, schema, _OWNER)
        conn.execute(
            text(
                "INSERT INTO clinician_calendar_visibility (user_id, level, granted_by, "
                "granted_at) VALUES (CAST(:u AS uuid), :l, CAST(:o AS uuid), now()) "
                "ON CONFLICT (user_id) DO UPDATE SET level = EXCLUDED.level"
            ),
            {"u": who, "l": level, "o": _OWNER},
        )


def _calendar(api: TestClient, acting: dict[str, str], who: str) -> tuple[int, dict]:
    acting["id"] = who
    response = api.get("/api/practice/calendar", params=_WINDOW)
    return response.status_code, response.json()


def _busy(block: dict) -> bool:
    if block["kind"] != "busy":
        return False
    # A busy block says who and when, and nothing else.
    assert {k for k, v in block.items() if v not in (None, False)} == {
        "kind",
        "clinician_ids",
        "start_at",
        "end_at",
    }, block
    return True


def _by_slot(body: dict) -> dict[str, dict]:
    """Blocks keyed by their start, since a busy block carries no id."""
    return {b["start_at"][:10]: b for b in body["blocks"]}


_X_DAY, _Z_DAY, _W_DAY = "2026-03-02", "2026-03-03", "2026-03-04"


class TestMatrix:
    @pytest.mark.parametrize("level", _LEVELS)
    @pytest.mark.parametrize("case", list(_CASES))
    def test_a_clinician_sees_what_their_level_and_grant_allow(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        world: dict[str, str],
        case: str,
        level: str,
    ) -> None:
        _relate(engine, tenant_schema, world, case)
        _level(engine, tenant_schema, _C, level)
        status, body = _calendar(api, acting, _C)

        covering = case == "covering_live"
        if level == "off" and not covering:
            assert status == 403, body
            assert body["error"]["code"] == "CALENDAR_OFF"
            return
        assert status == 200, body
        blocks = _by_slot(body)
        # At off, only the covered colleague's calendar, and C's own is not on it.
        assert set(blocks) == ({_X_DAY, _Z_DAY} if level == "off" else {_X_DAY, _Z_DAY, _W_DAY})
        shown = {c["clinician_id"] for c in body["clinicians"]}
        assert shown == ({_A} if level == "off" else set(_CLINICIANS))
        named_x = case in _IN_FORCE and (level == "full" or covering)
        if named_x:
            assert blocks[_X_DAY]["first_name"] == "Xan"
            assert blocks[_X_DAY]["id"] == world["vx"]
            assert blocks[_X_DAY]["covered"] is covering
        else:
            assert _busy(blocks[_X_DAY])
        # Nobody but A holds Z, so its block is busy at every level.
        assert _busy(blocks[_Z_DAY])
        if level != "off":
            assert blocks[_W_DAY]["first_name"] == "Wren"
        raw = json.dumps(body)
        assert world["z"] not in raw
        assert "Zed" not in raw
        if not named_x:
            assert world["x"] not in raw
            assert "Xan" not in raw

    @pytest.mark.parametrize("level", _LEVELS)
    @pytest.mark.parametrize("who", [_OWNER, _ADMIN])
    def test_the_owner_and_admins_see_every_block_whatever_their_level(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        world: dict[str, str],
        who: str,
        level: str,
    ) -> None:
        _relate(engine, tenant_schema, world, "no_grant")
        _level(engine, tenant_schema, who, level)
        status, body = _calendar(api, acting, who)
        assert status == 200, body
        assert {b["id"] for b in body["blocks"]} == {world["vx"], world["vz"], world["vw"]}
        assert {c["clinician_id"] for c in body["clinicians"]} == set(_CLINICIANS)
        # Neither holds a grant, so nobody is named, as before levels existed.
        assert all(b["kind"] == "appointment" for b in body["blocks"])
        assert all(b["first_name"] is None for b in body["blocks"])

    @pytest.mark.parametrize("level", _LEVELS)
    def test_a_removed_clinician_is_refused_even_while_covering(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        world: dict[str, str],
        level: str,
    ) -> None:
        from app.db.platform_models import EmailTenantMappingRow
        from sqlalchemy.orm import Session as OrmSession

        _relate(engine, tenant_schema, world, "covering_live")
        _level(engine, tenant_schema, _C, level)
        email = _CLINICIANS[_C][0]
        with OrmSession(engine) as session:
            mapping = session.get(EmailTenantMappingRow, email)
            assert mapping is not None
            practice_id = mapping.practice_id
            session.delete(mapping)
            session.commit()
        try:
            status, body = _calendar(api, acting, _C)
            assert status == 403, body
        finally:
            with OrmSession(engine) as session:
                session.add(
                    EmailTenantMappingRow(
                        email=email,
                        tenant_id=practice_id,
                        practice_id=practice_id,
                        created_at=datetime.now(UTC),
                    )
                )
                session.commit()


class TestSetting:
    def test_no_row_reads_as_availability(
        self, api: TestClient, acting: dict[str, str], world: dict[str, str]
    ) -> None:
        acting["id"] = _OWNER
        response = api.get("/api/practice/calendar-visibility")
        assert response.status_code == 200, response.text
        rows = {c["user_id"]: c for c in response.json()["clinicians"]}
        assert set(rows) == set(_CLINICIANS)
        assert {c["level"] for c in rows.values()} == {"availability"}
        assert rows[_OWNER]["sees_whole_practice"] is True
        assert rows[_ADMIN]["sees_whole_practice"] is True
        assert rows[_C]["sees_whole_practice"] is False

    @pytest.mark.parametrize("who", [_OWNER, _ADMIN])
    def test_the_owner_or_an_admin_sets_a_level_and_it_is_audited(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        world: dict[str, str],
        who: str,
    ) -> None:
        acting["id"] = who
        for level in ("full", "off", "off"):
            response = api.put(f"/api/practice/calendar-visibility/{_C}", json={"level": level})
            assert response.status_code == 200, response.text
            row = next(c for c in response.json()["clinicians"] if c["user_id"] == _C)
            assert row["level"] == level
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, who)
            changes = conn.execute(
                text(
                    "SELECT changes FROM audit_logs WHERE action = 'calendar_visibility_changed' "
                    "AND user_id = :u ORDER BY timestamp"
                ),
                {"u": who},
            ).scalars()
            # Setting the level already held writes nothing.
            assert [(c["user_id"], c["old"], c["new"]) for c in changes] == [
                (_C, "availability", "full"),
                (_C, "full", "off"),
            ]

    @pytest.mark.parametrize("target", [_C, _A])
    def test_a_clinician_cannot_set_their_own_level_or_a_colleagues(
        self, api: TestClient, acting: dict[str, str], world: dict[str, str], target: str
    ) -> None:
        acting["id"] = _C
        response = api.put(f"/api/practice/calendar-visibility/{target}", json={"level": "full"})
        assert response.status_code == 403, response.text
        assert api.get("/api/practice/calendar-visibility").status_code == 403

    def test_someone_outside_the_practice_is_not_found(
        self, api: TestClient, acting: dict[str, str], world: dict[str, str]
    ) -> None:
        acting["id"] = _OWNER
        stranger = str(uuid.uuid4())
        response = api.put(f"/api/practice/calendar-visibility/{stranger}", json={"level": "full"})
        assert response.status_code == 404, response.text

    def test_an_unknown_level_is_refused(
        self, api: TestClient, acting: dict[str, str], world: dict[str, str]
    ) -> None:
        acting["id"] = _OWNER
        response = api.put(f"/api/practice/calendar-visibility/{_C}", json={"level": "some"})
        assert response.status_code == 422, response.text
