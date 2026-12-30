# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who reads a group's sessions, members and attendance.

``group_sessions`` holds the leader's shared summary and no ``patient_id``, so
it has its own policy: the group's leaders, the practice's admins and its
owner. Membership and attendance rows carry ``patient_id`` and follow the
client's grants like any chart row. Built with the real
``create_practice_schema`` under the NOBYPASSRLS ``pablo`` role.

The cast: a LEADER and a COLLEAGUE who both treat the client, an ADMIN and the
OWNER who do not, a STAFF_ADMIN (an admin who is staff, so reads no clinical
text), a STRANGER who is none of these, and an OTHER_LEADER who leads a second
group with a session of its own.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Connection, Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason=(
        "PostgreSQL not configured. Set DATABASE_URL and "
        "DATABASE_BACKEND=postgres; testcontainers should set both."
    ),
)

_LEADER, _COLLEAGUE, _ADMIN, _OWNER, _STRANGER, _OTHER_LEADER, _STAFF_ADMIN = (
    str(uuid.uuid4()) for _ in range(7)
)
#: Billers read every claim, and no group's shared summary.
_STAFF_BILLER, _CLINICIAN_BILLER = (str(uuid.uuid4()) for _ in range(2))
_START = datetime(2026, 12, 7, 18, tzinfo=UTC)


class _Group:
    def __init__(
        self, schema: str, client: str, group_id: str, session_id: str, other_group_id: str
    ) -> None:
        self.schema = schema
        self.client = client
        self.group_id = group_id
        self.session_id = session_id
        self.other_group_id = other_group_id


def _as(conn: Connection, schema: str, user_id: str) -> None:
    conn.execute(text(f"SET search_path = {schema}, platform, public"))
    conn.execute(text("SELECT set_config('app.current_user_id', :u, false)"), {"u": user_id})
    conn.execute(text("SELECT set_config('app.current_patient_id', '', false)"))


@pytest.fixture(scope="module")
def group(engine: Engine) -> Iterator[_Group]:
    from app.db.provisioning import create_practice_schema

    schema = f"practice_test_groups_{uuid.uuid4().hex[:8]}"
    create_practice_schema(engine, schema)
    practice_id = f"test-practice-{uuid.uuid4().hex[:8]}"
    client, group_id, session_id, other_group_id = (str(uuid.uuid4()) for _ in range(4))
    now = datetime.now(UTC)

    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO platform.practices (id, name, schema_name, owner_email,"
                " owner_user_id, product, status, is_active, created_at)"
                " VALUES (:id, 'Group Practice', :schema, 'owner@example.com',"
                " CAST(:owner AS uuid), 'pablo', 'active', TRUE, now())"
            ),
            {"id": practice_id, "schema": schema, "owner": _OWNER},
        )
        _as(conn, schema, _LEADER)
        conn.execute(
            text(
                "INSERT INTO patients (id, first_name, last_name, first_name_lower,"
                " last_name_lower, status, session_count, created_at, updated_at)"
                " VALUES (CAST(:p AS uuid), 'Sam', 'Member', 'sam', 'member', 'active', 0,"
                " now(), now())"
            ),
            {"p": client},
        )
        for user_id, role in ((_LEADER, "primary"), (_COLLEAGUE, "co_treating")):
            _as(conn, schema, user_id)
            conn.execute(
                text(
                    "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role)"
                    " VALUES (CAST(:p AS uuid), :u, :u, :role)"
                ),
                {"p": client, "u": user_id, "role": role},
            )
        _as(conn, schema, _LEADER)
        for admin in (_ADMIN, _STAFF_ADMIN):
            conn.execute(
                text(
                    "INSERT INTO practice_admins (user_id, granted_by, granted_at)"
                    " VALUES (:a, :o, :t)"
                ),
                {"a": admin, "o": _OWNER, "t": now},
            )
        for staff in (_STAFF_ADMIN, _STAFF_BILLER):
            conn.execute(
                text("INSERT INTO practice_staff (user_id, made_by, made_at) VALUES (:a, :o, :t)"),
                {"a": staff, "o": _OWNER, "t": now},
            )
        for biller in (_STAFF_BILLER, _CLINICIAN_BILLER):
            conn.execute(
                text(
                    "INSERT INTO practice_member_roles (user_id, role, granted_by, granted_at)"
                    " VALUES (:b, 'biller', :o, :t)"
                ),
                {"b": biller, "o": _OWNER, "t": now},
            )
        for gid, leader in ((group_id, _LEADER), (other_group_id, _OTHER_LEADER)):
            _as(conn, schema, leader)
            conn.execute(
                text(
                    "INSERT INTO groups (id, name, kind, capacity, place, weekday, start_time,"
                    " duration_minutes, starts_on, note_shape, created_by, created_at,"
                    " updated_at) VALUES (:g, 'Tuesday group', 'therapy', 8, 'in_person', 1,"
                    " '18:00', 90, '2026-12-01', 'summary_and_member_note', :u, :t, :t)"
                ),
                {"g": gid, "u": leader, "t": now},
            )
            conn.execute(
                text("INSERT INTO group_leaders (group_id, user_id, role) VALUES (:g, :u, 'lead')"),
                {"g": gid, "u": leader},
            )
            conn.execute(
                text(
                    "INSERT INTO group_sessions (id, group_id, start_at, end_at, summary_topics)"
                    " VALUES (:s, :g, :start, :end, 'Coping with cravings')"
                ),
                {
                    "s": session_id if gid == group_id else str(uuid.uuid4()),
                    "g": gid,
                    "start": _START,
                    "end": _START + timedelta(hours=1),
                },
            )
        _as(conn, schema, _LEADER)
        conn.execute(
            text(
                "INSERT INTO group_memberships (id, group_id, patient_id, status, joined_at)"
                " VALUES (:m, :g, :p, 'active', :t)"
            ),
            {"m": str(uuid.uuid4()), "g": group_id, "p": client, "t": now},
        )
        conn.execute(
            text(
                "INSERT INTO group_attendance (group_session_id, patient_id, status, marked_by,"
                " marked_at) VALUES (:s, :p, 'present', :u, :t)"
            ),
            {"s": session_id, "p": client, "u": _LEADER, "t": now},
        )

    yield _Group(schema, client, group_id, session_id, other_group_id)

    with engine.begin() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        conn.execute(text("DELETE FROM platform.practices WHERE id = :id"), {"id": practice_id})


def _count(engine: Engine, schema: str, user_id: str, table: str, group_id: str = "") -> int:
    where = " WHERE group_id = CAST(:g AS uuid)" if group_id else ""
    with engine.begin() as conn:
        _as(conn, schema, user_id)
        sql = text(f"SELECT count(*) FROM {table}{where}")  # noqa: S608
        return int(conn.execute(sql, {"g": group_id}).scalar_one())


class TestGroupSessions:
    @pytest.mark.parametrize("reader", [_LEADER, _ADMIN, _OWNER], ids=["leader", "admin", "owner"])
    def test_the_leaders_and_the_practices_admins_read_them(
        self, engine: Engine, group: _Group, reader: str
    ) -> None:
        assert _count(engine, group.schema, reader, "group_sessions", group.group_id) == 1

    @pytest.mark.parametrize(
        "reader",
        [
            _COLLEAGUE,
            _STRANGER,
            _OTHER_LEADER,
            _STAFF_ADMIN,
            _STAFF_BILLER,
            _CLINICIAN_BILLER,
            "",
        ],
        ids=[
            "colleague",
            "stranger",
            "other_leader",
            "staff_admin",
            "staff_biller",
            "clinician_biller",
            "unarmed",
        ],
    )
    def test_no_one_else_does_even_with_access_to_every_member(
        self, engine: Engine, group: _Group, reader: str
    ) -> None:
        assert _count(engine, group.schema, reader, "group_sessions", group.group_id) == 0

    def test_a_leader_reads_only_their_own_groups(self, engine: Engine, group: _Group) -> None:
        assert _count(engine, group.schema, _OTHER_LEADER, "group_sessions") == 1
        assert (
            _count(engine, group.schema, _OTHER_LEADER, "group_sessions", group.other_group_id) == 1
        )
        assert _count(engine, group.schema, _LEADER, "group_sessions") == 1

    def test_a_colleague_cannot_change_or_add_one(self, engine: Engine, group: _Group) -> None:
        with engine.begin() as conn:
            _as(conn, group.schema, _COLLEAGUE)
            updated = conn.execute(
                text("UPDATE group_sessions SET summary_topics = 'x' WHERE id = :s"),
                {"s": group.session_id},
            ).rowcount
        assert updated == 0

        later = _START + timedelta(days=7)
        insert = text(
            "INSERT INTO group_sessions (id, group_id, start_at, end_at)"
            " VALUES (:s, :g, :start, :end)"
        )
        params = {
            "s": str(uuid.uuid4()),
            "g": group.group_id,
            "start": later,
            "end": later + timedelta(hours=1),
        }
        with engine.begin() as conn:
            _as(conn, group.schema, _COLLEAGUE)
            with pytest.raises(DBAPIError, match="row-level security"):
                conn.execute(insert, params)


class TestMembersAndAttendance:
    @pytest.mark.parametrize("table", ["group_memberships", "group_attendance"])
    def test_follow_the_clients_grants(self, engine: Engine, group: _Group, table: str) -> None:
        assert _count(engine, group.schema, _LEADER, table) == 1
        assert _count(engine, group.schema, _COLLEAGUE, table) == 1
        # Admin and owner read the session, not a client they hold no grant on.
        assert _count(engine, group.schema, _ADMIN, table) == 0
        assert _count(engine, group.schema, _OWNER, table) == 0
        assert _count(engine, group.schema, _STRANGER, table) == 0
