# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The database guards that keep a staff member from acting as a clinician.

A staff member (a row in ``practice_staff``) never holds a client, keeps a
calendar, records a session or writes or signs a note. Each table that names
the clinician carries a trigger that refuses a row naming a staff member, so
an app path that forgets its own check still fails. The other direction is
``practice_staff_guard`` (:mod:`app.db.practice_directory_definitions`): a
member who still holds a client or a future visit cannot be made staff.

Both sides lock the member first (:func:`member_lock_key`), so a grant and a
kind change made at the same moment run one after the other. A writer that
touches more than one member takes every lock up front with
:func:`lock_members`, in one order, so two such writers cannot deadlock.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.engine import Connection
    from sqlalchemy.orm import Session

GUARD_FUNCTION = "staff_never_clinician"

#: (table, column): every column that names the clinician a row belongs to.
GUARDED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("patient_clinicians", "user_id"),
    ("appointments", "user_id"),
    ("therapy_sessions", "user_id"),
    ("notes", "author_user_id"),
    ("note_signatures", "signed_by"),
    ("session_dictations", "author_user_id"),
)

#: The rows a staff member may keep, as ``practice_staff_guard`` reads "holds":
#: (columns that decide it, predicate over the new row as ``$1``). An update to
#: one of these stays allowed while the row stays past, cancelled or expired.
LIVE_WHEN: dict[str, tuple[tuple[str, ...], str]] = {
    "appointments": (
        ("start_at", "status"),
        "($1).start_at > now() AND ($1).status <> 'cancelled'",
    ),
    "patient_clinicians": (
        ("starts_at", "expires_at"),
        "($1).expires_at IS NULL OR ($1).expires_at > now()",
    ),
}

#: Raised by both guards; the app maps it to a clean error where it can.
STAFF_ACTS_AS_CLINICIAN = "STAFF_CANNOT_ACT_AS_CLINICIAN"
HOLDS_CLIENTS = "HOLDS_CLIENTS"

# Advisory locks are database-wide, so the key names what it locks and where.
_LOCK_SQL = (
    "pg_advisory_xact_lock(hashtextextended('practice_member:' || {schema} || ':' || {member}, 0))"
)


_GUARD_SQL = """
    CREATE OR REPLACE FUNCTION __SCHEMA__.staff_never_clinician() RETURNS trigger
    LANGUAGE plpgsql VOLATILE
    SET search_path = pg_catalog, pg_temp
    AS $$
    DECLARE
        member text;
        before text;
        live boolean;
    BEGIN
        EXECUTE format('SELECT ($1).%I::text', TG_ARGV[0]) USING NEW INTO member;
        IF member IS NULL THEN
            RETURN NEW;
        END IF;
        IF TG_OP = 'UPDATE' AND TG_NARGS > 1 THEN
            EXECUTE format('SELECT ($1).%I::text', TG_ARGV[0]) USING OLD INTO before;
            EXECUTE 'SELECT ' || TG_ARGV[1] USING NEW INTO live;
            IF before IS NOT DISTINCT FROM member AND live IS NOT TRUE THEN
                RETURN NEW;
            END IF;
        END IF;
        PERFORM __LOCK__;
        IF EXISTS (SELECT 1 FROM __SCHEMA__.practice_staff s WHERE s.user_id::text = member) THEN
            RAISE EXCEPTION USING
                MESSAGE = 'STAFF_CANNOT_ACT_AS_CLINICIAN: ' || TG_TABLE_NAME || '.' || TG_ARGV[0]
                    || ' cannot name a staff member',
                ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END;
    $$
"""


def member_lock_key(schema: str, user_id: str) -> str:
    """The text a member's advisory lock is hashed from, as the triggers build it."""
    return f"practice_member:{schema}:{user_id}"


def lock_members(db: Session | Connection, schema: str, user_ids: Iterable[str]) -> None:
    """Lock every member a write is about to touch, before its first write.

    Sorted by key, so two writers about the same members always wait in the
    same order. The triggers take the same locks again; a held lock is a no-op.
    """
    for key in sorted({member_lock_key(schema, str(user_id)) for user_id in user_ids}):
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key})


def lock_sql(schema_expr: str, member_expr: str) -> str:
    """The lock statement for SQL bodies, over two SQL text expressions."""
    return _LOCK_SQL.format(schema=schema_expr, member=member_expr)


def guard_statements(schema: str) -> list[str]:
    """The function and one trigger per guarded column; idempotent. ``schema`` is validated."""
    statements = [
        _GUARD_SQL.replace("__SCHEMA__", schema).replace(
            "__LOCK__", lock_sql("TG_TABLE_SCHEMA", "member")
        )
    ]
    for table, column in GUARDED_COLUMNS:
        trigger = f"{table}_staff_guard"
        watched, live = LIVE_WHEN.get(table, ((), ""))
        args = f"'{column}'" + (", '{}'".format(live.replace("'", "''")) if live else "")
        statements += [
            f"DROP TRIGGER IF EXISTS {trigger} ON {schema}.{table}",
            f"CREATE TRIGGER {trigger} BEFORE INSERT OR UPDATE OF {', '.join((column, *watched))}"
            f" ON {schema}.{table} FOR EACH ROW EXECUTE FUNCTION {schema}.{GUARD_FUNCTION}({args})",
        ]
    return statements


def drop_guard_statements(schema: str) -> list[str]:
    """Undo :func:`guard_statements`."""
    statements = [
        f"DROP TRIGGER IF EXISTS {table}_staff_guard ON {schema}.{table}"
        for table, _ in GUARDED_COLUMNS
    ]
    return [*statements, f"DROP FUNCTION IF EXISTS {schema}.{GUARD_FUNCTION}()"]
