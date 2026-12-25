# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What the app role can do to the audit tables, run rather than read from code.

The app connects as the role that owns ``audit_logs`` and
``platform.platform_audit_logs``. An owner can switch off, drop or grant
around any guard on its own table, so each case runs the capability and
asserts what Postgres does today. Every case runs in one transaction that
is rolled back, so the schema is left as it was found.

The cases that change once the tables are owned by a role the app is not
read ``EXPECT_APP_ROLE_OWNS_AUDIT``: flip it to ``False`` there.
"""

from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest
from app.db import DEFAULT_PRACTICE_OWN_SCHEMA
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

# True while the app role owns the audit tables. The follow-up that moves
# ownership away flips this, and every case below that reads it changes with it.
EXPECT_APP_ROLE_OWNS_AUDIT = True

# The deployment's own practice schema, where audit rows live. The template
# ("practice") has FORCE ROW LEVEL SECURITY off, so it would hide the RLS cases.
_SCHEMA = DEFAULT_PRACTICE_OWN_SCHEMA
_USER = "audit-capability-user"
_CHECK_VIOLATION = "23514"
_INSUFFICIENT_PRIVILEGE = "42501"
_DELETE_ROW = "DELETE FROM audit_logs WHERE id = CAST(:id AS uuid)"


@contextmanager
def _audit_row(engine: Engine, *, purge: bool) -> Iterator[tuple[Connection, str]]:
    """Yield a connection holding one fresh audit_logs row; roll everything back."""
    row_id = str(uuid.uuid4())
    with engine.connect() as conn:
        conn.begin()
        try:
            conn.execute(text(f"SET LOCAL search_path = {_SCHEMA}, platform, public"))
            conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _USER})
            conn.execute(
                text(
                    'INSERT INTO audit_logs (id, "timestamp", expires_at, '
                    "user_id, action, resource_type, resource_id) "
                    "VALUES (CAST(:id AS uuid), now(), now() - interval '1 day', "
                    ":u, 'read', 'patient', 'res-1')"
                ),
                {"id": row_id, "u": _USER},
            )
            if purge:
                conn.execute(text("SET LOCAL app.allow_audit_purge = 'on'"))
            yield conn, row_id
        finally:
            conn.rollback()


@contextmanager
def _platform_row(engine: Engine) -> Iterator[tuple[Connection, str]]:
    """Yield a connection holding one fresh platform_audit_logs row; roll back."""
    row_id = str(uuid.uuid4())
    with engine.connect() as conn:
        conn.begin()
        try:
            conn.execute(
                text(
                    'INSERT INTO platform.platform_audit_logs (id, "timestamp", '
                    "expires_at, actor_user_id, action, resource_type, resource_id) "
                    "VALUES (CAST(:id AS uuid), now(), now() + interval '1 day', "
                    ":u, 'read', 'practice', 'res-1')"
                ),
                {"id": row_id, "u": _USER},
            )
            yield conn, row_id
        finally:
            conn.rollback()


def _pgcode(exc: pytest.ExceptionInfo[DBAPIError]) -> str | None:
    return getattr(exc.value.orig, "pgcode", None)


def _run_owner_power(conn: Connection, sql: str, row_id: str | None = None) -> None:
    """Run a statement only the table's owner may run, and assert today's answer."""
    params = {"id": row_id} if row_id else {}
    if EXPECT_APP_ROLE_OWNS_AUDIT:
        conn.execute(text(sql), params)
        return
    with pytest.raises(DBAPIError) as exc:
        conn.execute(text(sql), params)
    assert _pgcode(exc) == _INSUFFICIENT_PRIVILEGE


def _action(conn: Connection, table: str, row_id: str) -> str | None:
    return conn.execute(
        text(f"SELECT action FROM {table} WHERE id = CAST(:id AS uuid)"),  # noqa: S608 — fixed names
        {"id": row_id},
    ).scalar()


class TestAuditLogsUnderPurgeSetting:
    """With the retention purge setting on, as the retention cron runs."""

    def test_delete_one_row(self, engine: Engine) -> None:
        # After the owner-role change: InsufficientPrivilege.
        with _audit_row(engine, purge=True) as (conn, row_id):
            _run_owner_power(conn, _DELETE_ROW, row_id)
            if EXPECT_APP_ROLE_OWNS_AUDIT:
                assert _action(conn, "audit_logs", row_id) is None

    def test_update_raises_and_changes_nothing(self, engine: Engine) -> None:
        # The setting opens DELETE only; the savepoint keeps the row readable after.
        with _audit_row(engine, purge=True) as (conn, row_id):
            with pytest.raises(DBAPIError) as exc, conn.begin_nested():
                conn.execute(
                    text("UPDATE audit_logs SET action = 'tamper' WHERE id = CAST(:id AS uuid)"),
                    {"id": row_id},
                )
            assert _pgcode(exc) == _CHECK_VIOLATION
            assert _action(conn, "audit_logs", row_id) == "read"

    def test_truncate(self, engine: Engine) -> None:
        # After the owner-role change: InsufficientPrivilege.
        with _audit_row(engine, purge=True) as (conn, _row_id):
            _run_owner_power(conn, "TRUNCATE TABLE audit_logs")
            if EXPECT_APP_ROLE_OWNS_AUDIT:
                assert conn.execute(text("SELECT count(*) FROM audit_logs")).scalar() == 0


class TestAuditLogsOwnerPowers:
    """With no purge setting: what owning the table lets the app role switch off."""

    @pytest.mark.parametrize(
        "sql",
        [
            # After the owner-role change, each of these: InsufficientPrivilege.
            "ALTER TABLE audit_logs DISABLE TRIGGER audit_logs_append_only",
            "DROP TRIGGER audit_logs_append_only ON audit_logs",
        ],
        ids=["disable_trigger", "drop_trigger"],
    )
    def test_owner_statement(self, engine: Engine, sql: str) -> None:
        with _audit_row(engine, purge=False) as (conn, _row_id):
            _run_owner_power(conn, sql)

    def test_no_force_rls(self, engine: Engine) -> None:
        # After the owner-role change: InsufficientPrivilege, FORCE stays on.
        forced = text("SELECT relforcerowsecurity FROM pg_class WHERE oid = to_regclass(:t)")
        table = {"t": f"{_SCHEMA}.audit_logs"}
        with _audit_row(engine, purge=False) as (conn, _row_id):
            assert conn.execute(forced, table).scalar() is True
            _run_owner_power(conn, "ALTER TABLE audit_logs NO FORCE ROW LEVEL SECURITY")
            if EXPECT_APP_ROLE_OWNS_AUDIT:
                assert conn.execute(forced, table).scalar() is False

    def test_disabled_trigger_lets_a_delete_through(self, engine: Engine) -> None:
        # What a disabled trigger is worth: the row goes with no purge setting.
        if not EXPECT_APP_ROLE_OWNS_AUDIT:
            pytest.skip("the app role can no longer disable the trigger")
        with _audit_row(engine, purge=False) as (conn, row_id):
            conn.execute(text("ALTER TABLE audit_logs DISABLE TRIGGER audit_logs_append_only"))
            conn.execute(text(_DELETE_ROW), {"id": row_id})
            assert _action(conn, "audit_logs", row_id) is None

    def test_grant_itself_delete(self, engine: Engine) -> None:
        # An owner can grant itself back any privilege it lost, so revoking
        # privileges from the owning role is no guard. The trigger still blocks
        # the DELETE today. After the owner-role change the GRANT grants nothing
        # and the DELETE is refused before the trigger: InsufficientPrivilege.
        with _audit_row(engine, purge=False) as (conn, row_id):
            conn.execute(text("GRANT DELETE ON audit_logs TO current_user"))
            with pytest.raises(DBAPIError) as exc:
                conn.execute(text(_DELETE_ROW), {"id": row_id})
            expected = _CHECK_VIOLATION if EXPECT_APP_ROLE_OWNS_AUDIT else _INSUFFICIENT_PRIVILEGE
            assert _pgcode(exc) == expected


class TestPlatformAuditLogs:
    """platform_audit_logs has no trigger: with no setting, the owner may do anything."""

    def test_delete(self, engine: Engine) -> None:
        # After the owner-role change: InsufficientPrivilege.
        with _platform_row(engine) as (conn, row_id):
            _run_owner_power(
                conn,
                "DELETE FROM platform.platform_audit_logs WHERE id = CAST(:id AS uuid)",
                row_id,
            )
            if EXPECT_APP_ROLE_OWNS_AUDIT:
                assert _action(conn, "platform.platform_audit_logs", row_id) is None

    def test_update(self, engine: Engine) -> None:
        # After the owner-role change: InsufficientPrivilege.
        with _platform_row(engine) as (conn, row_id):
            _run_owner_power(
                conn,
                "UPDATE platform.platform_audit_logs SET action = 'tamper' "
                "WHERE id = CAST(:id AS uuid)",
                row_id,
            )
            if EXPECT_APP_ROLE_OWNS_AUDIT:
                assert _action(conn, "platform.platform_audit_logs", row_id) == "tamper"

    def test_truncate(self, engine: Engine) -> None:
        # After the owner-role change: InsufficientPrivilege.
        with _platform_row(engine) as (conn, _row_id):
            _run_owner_power(conn, "TRUNCATE TABLE platform.platform_audit_logs")
            if EXPECT_APP_ROLE_OWNS_AUDIT:
                count = conn.execute(text("SELECT count(*) FROM platform.platform_audit_logs"))
                assert count.scalar() == 0
