# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""appointment_types: the booking window becomes notice hours plus calendar days

Each type had three overlapping window settings: an earliest working day,
a notice in hours and a horizon in working or calendar days. It now has two:
``min_notice_hours`` (as soon as) and ``horizon`` in calendar days (as far
ahead). ``earliest_offer_business_days`` stays as a column, set to 0.

EVERY ROW KEEPS ITS WINDOW OR NARROWS IT, never widens, as Pablo reads the
window when it picks times to offer:

* Notice becomes ``max(effective notice, notice_for_earliest(earliest))``,
  where effective notice is the type's own or the practice's. A type on the
  practice default stays on it unless the earliest day asked for more.
* A ``business`` horizon of N becomes N calendar days (N working days span at
  least that), or N - 1 when same-day was allowed, because the calendar-day
  window includes its last day.

Working weekdays come from the clinician's ``working_hours`` rules, Mon-Fri
when they have none. The RLS snapshot / suspend / restore is written out here,
as in ``b8e3f1a6d924``, so this revision keeps its meaning when the app moves.

Revision ID: a9d4e7c2f163
Revises: 56ef301fe4ee
Create Date: 2026-12-05
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "a9d4e7c2f163"
down_revision: str | Sequence[str] | None = "56ef301fe4ee"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MON_TO_FRI = frozenset(range(5))
_PRACTICE_NOTICE_DEFAULT = 24


def notice_for_earliest(earliest: int, working: frozenset[int]) -> int:
    """Hours of notice that offer nothing before the old first offerable day.

    Day N was the Nth working day after today, so the notice must reach past
    the (N-1)th from any weekday. The extra hour is slack for a DST change.
    """
    if earliest <= 0:
        return 0
    if earliest == 1:
        return 24
    worst = 0
    for start in range(7):
        offset = seen = 0
        while seen < earliest - 1:
            offset += 1
            seen += (start + offset) % 7 in working
        worst = max(worst, offset)
    return 24 * (worst + 1) + 1


def horizon_days(horizon: int, unit: str, earliest: int) -> int:
    """The old horizon as calendar days counted from today, never longer."""
    if unit == "business" and earliest <= 0:
        return max(horizon - 1, 1)
    return horizon


def migrated_notice(
    own: int | None, practice: int, earliest: int, working: frozenset[int]
) -> int | None:
    """The type's new ``min_notice_hours``; None keeps it on the practice default."""
    needed = notice_for_earliest(earliest, working)
    return own if needed <= (practice if own is None else own) else needed


def _suspend_rls() -> None:
    """Record the tables' RLS flags, then stand them down."""
    op.execute(
        """DO $$
        DECLARE r RECORD;
        BEGIN
            DROP TABLE IF EXISTS _booking_window_rls_state;
            CREATE TEMP TABLE _booking_window_rls_state AS
            SELECT n.nspname AS schema_name, c.relname AS table_name,
                   c.relrowsecurity AS rls_enabled,
                   c.relforcerowsecurity AS rls_forced
            FROM pg_class c
            JOIN pg_namespace n ON c.relnamespace = n.oid
            WHERE n.nspname = current_schema()
              AND c.relname IN ('appointment_types', 'availability_rules',
                                'scheduling_policy')
              AND c.relrowsecurity;
            FOR r IN SELECT * FROM _booking_window_rls_state LOOP
                EXECUTE format('ALTER TABLE %I.%I NO FORCE ROW LEVEL SECURITY',
                               r.schema_name, r.table_name);
                EXECUTE format('ALTER TABLE %I.%I DISABLE ROW LEVEL SECURITY',
                               r.schema_name, r.table_name);
            END LOOP;
        END $$;"""
    )


def _restore_rls() -> None:
    """Put back exactly the flags ``_suspend_rls`` observed."""
    op.execute(
        """DO $$
        DECLARE r RECORD;
        BEGIN
            IF to_regclass('_booking_window_rls_state') IS NULL THEN
                RETURN;
            END IF;
            FOR r IN SELECT * FROM _booking_window_rls_state LOOP
                IF r.rls_enabled THEN
                    EXECUTE format('ALTER TABLE %I.%I ENABLE ROW LEVEL SECURITY',
                                   r.schema_name, r.table_name);
                END IF;
                IF r.rls_forced THEN
                    EXECUTE format('ALTER TABLE %I.%I FORCE ROW LEVEL SECURITY',
                                   r.schema_name, r.table_name);
                END IF;
            END LOOP;
            DROP TABLE IF EXISTS _booking_window_rls_state;
        END $$;"""
    )


def _convert_rows(conn: sa.Connection) -> None:
    practice = conn.execute(sa.text("SELECT min_notice_hours FROM scheduling_policy")).scalar()
    practice_notice = _PRACTICE_NOTICE_DEFAULT if practice is None else int(practice)
    working: dict[str, set[int]] = {}
    rules = conn.execute(
        sa.text(
            "SELECT user_id::text, (params->>'day_of_week')::int FROM availability_rules"
            " WHERE rule_type = 'working_hours' AND params ? 'day_of_week'"
        )
    )
    for user_id, day in rules:
        working.setdefault(user_id, set()).add(day)
    types = conn.execute(
        sa.text(
            "SELECT id, user_id::text, min_notice_hours, earliest_offer_business_days,"
            " horizon, horizon_unit FROM appointment_types"
        )
    ).all()
    for type_id, user_id, own, earliest, horizon, unit in types:
        days = frozenset(working.get(user_id) or _MON_TO_FRI)
        conn.execute(
            sa.text(
                "UPDATE appointment_types SET min_notice_hours = :notice,"
                " earliest_offer_business_days = 0, horizon = :horizon, horizon_unit = 'days'"
                " WHERE id = :id"
            ),
            {
                "id": type_id,
                "notice": migrated_notice(own, practice_notice, earliest, days),
                "horizon": horizon_days(horizon, unit, earliest),
            },
        )


def upgrade() -> None:
    _suspend_rls()
    try:
        _convert_rows(op.get_bind())
    finally:
        _restore_rls()
    op.alter_column("appointment_types", "earliest_offer_business_days", server_default="0")
    op.alter_column("appointment_types", "horizon_unit", server_default="days")


def downgrade() -> None:
    # The old values are not recoverable; the converted window means the same either way.
    op.alter_column("appointment_types", "earliest_offer_business_days", server_default="1")
    op.alter_column("appointment_types", "horizon_unit", server_default="business")
