# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""practice_locations, a place on every block, and where each service is offered

Adds the ``practice_locations`` table and ``appointment_types.where_offered``
(default ``either``). The practice's first office is created from its address,
once, and every practice-wide ``working_hours`` block that names no place is
stamped "in that office, video allowed". Nothing narrows: every block hosts
both ways and every service takes either. Additive, and a no-op over a schema
built from the template. The RLS suspend / restore is written out here, as in
``a9d4e7c2f163``, so this revision keeps its meaning when the app moves.

Revision ID: 8bdceeb8d8d2
Revises: a9d4e7c2f163
Create Date: 2026-12-13
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "8bdceeb8d8d2"
down_revision: str | Sequence[str] | None = "a9d4e7c2f163"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = sa.Uuid(as_uuid=False)
_TS = sa.DateTime(timezone=True)
_PLACE_KEYS = ("place", "location_id", "video_from_office", "week", "week_a_start")
_ADDRESS = ("address_line1", "address_line2", "city", "state", "postal_code")


def stamped_params(params: dict[str, Any], office_id: str) -> dict[str, Any]:
    """A block's params with the first office as its place; a placed block is left alone."""
    if "place" in params:
        return dict(params)
    return {**params, "place": "office", "location_id": office_id, "video_from_office": True}


def _suspend_rls() -> None:
    """Record the tables' RLS flags, then stand them down."""
    op.execute(
        """DO $$
        DECLARE r RECORD;
        BEGIN
            DROP TABLE IF EXISTS _practice_locations_rls_state;
            CREATE TEMP TABLE _practice_locations_rls_state AS
            SELECT n.nspname AS schema_name, c.relname AS table_name,
                   c.relrowsecurity AS rls_enabled,
                   c.relforcerowsecurity AS rls_forced
            FROM pg_class c
            JOIN pg_namespace n ON c.relnamespace = n.oid
            WHERE n.nspname = current_schema()
              AND c.relname IN ('availability_rules', 'practice_billing_profile',
                                'practice_locations')
              AND c.relrowsecurity;
            FOR r IN SELECT * FROM _practice_locations_rls_state LOOP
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
            IF to_regclass('_practice_locations_rls_state') IS NULL THEN
                RETURN;
            END IF;
            FOR r IN SELECT * FROM _practice_locations_rls_state LOOP
                IF r.rls_enabled THEN
                    EXECUTE format('ALTER TABLE %I.%I ENABLE ROW LEVEL SECURITY',
                                   r.schema_name, r.table_name);
                END IF;
                IF r.rls_forced THEN
                    EXECUTE format('ALTER TABLE %I.%I FORCE ROW LEVEL SECURITY',
                                   r.schema_name, r.table_name);
                END IF;
            END LOOP;
            DROP TABLE IF EXISTS _practice_locations_rls_state;
        END $$;"""
    )


def _first_office(conn: sa.Connection) -> str:
    """Office 1's id, creating it from the practice's address when there is no office."""
    existing = conn.execute(
        sa.text("SELECT id::text FROM practice_locations ORDER BY position LIMIT 1")
    ).scalar()
    if existing is not None:
        return str(existing)
    address = conn.execute(
        sa.text(f"SELECT {', '.join(_ADDRESS)} FROM practice_billing_profile LIMIT 1")  # noqa: S608 — fixed column names
    ).first()
    office_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    conn.execute(
        sa.text(
            f"INSERT INTO practice_locations (id, name, {', '.join(_ADDRESS)}, position,"  # noqa: S608 — fixed column names
            f" created_at, updated_at) VALUES (:id, 'Office',"
            f" {', '.join(':' + c for c in _ADDRESS)}, 1, :now, :now)"
        ),
        {"id": office_id, "now": now, **dict(zip(_ADDRESS, address or (None,) * 5, strict=True))},
    )
    return office_id


def backfill(conn: sa.Connection) -> None:
    """Create office 1 if needed and stamp every unplaced practice-wide block with it."""
    office_id = _first_office(conn)
    blocks = conn.execute(
        sa.text(
            "SELECT id, params FROM availability_rules WHERE rule_type = 'working_hours'"
            " AND appointment_type_id IS NULL AND NOT (params ? 'place')"
        )
    ).all()
    for rule_id, params in blocks:
        conn.execute(
            sa.text("UPDATE availability_rules SET params = CAST(:p AS jsonb) WHERE id = :id"),
            {"id": rule_id, "p": json.dumps(stamped_params(params, office_id))},
        )


def upgrade() -> None:
    op.create_table(
        "practice_locations",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("address_line1", sa.String(255), nullable=True),
        sa.Column("address_line2", sa.String(255), nullable=True),
        sa.Column("city", sa.String(100), nullable=True),
        sa.Column("state", sa.String(2), nullable=True),
        sa.Column("postal_code", sa.String(10), nullable=True),
        sa.Column("color", sa.String(7), nullable=True),
        sa.Column("icon", sa.String(32), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("archived_at", _TS, nullable=True),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        if_not_exists=True,
    )
    op.create_index(
        "uq_practice_locations_active_name",
        "practice_locations",
        [sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("archived_at IS NULL"),
        if_not_exists=True,
    )
    op.add_column(
        "appointment_types",
        sa.Column("where_offered", sa.String(10), nullable=False, server_default="either"),
        if_not_exists=True,
    )
    op.execute(
        "ALTER TABLE appointment_types DROP CONSTRAINT IF EXISTS ck_appointment_types_where_offered"
    )
    op.execute(
        "ALTER TABLE appointment_types ADD CONSTRAINT ck_appointment_types_where_offered"
        " CHECK (where_offered IN ('in_person', 'video', 'either'))"
    )
    _suspend_rls()
    try:
        backfill(op.get_bind())
    finally:
        _restore_rls()


def downgrade() -> None:
    _suspend_rls()
    try:
        strip = " - ".join(f"'{key}'" for key in _PLACE_KEYS)
        op.execute(
            f"UPDATE availability_rules SET params = params - {strip}"  # noqa: S608 — fixed keys
            " WHERE rule_type = 'working_hours'"
        )
    finally:
        _restore_rls()
    op.drop_column("appointment_types", "where_offered")
    op.drop_table("practice_locations")
