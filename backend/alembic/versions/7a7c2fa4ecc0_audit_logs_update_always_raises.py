# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""audit_logs: an UPDATE raises even with the retention purge setting on

The append-only trigger let any row operation through while
``app.allow_audit_purge`` was on, returning OLD, so an UPDATE reported one
row changed and changed nothing. Nothing updates an audit row, so the setting
now opens DELETE only and an UPDATE always raises. Downgrade restores the old
body.

Revision ID: 7a7c2fa4ecc0
Revises: f68be61ba242
Create Date: 2026-12-24
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]

revision: str = "7a7c2fa4ecc0"
down_revision: str | Sequence[str] | None = "f68be61ba242"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FUNCTION_SQL = """
    CREATE OR REPLACE FUNCTION __SCHEMA__.audit_logs_append_only()
    RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
        IF TG_OP = 'DELETE' AND current_setting('app.allow_audit_purge', true) = 'on' THEN
            RETURN OLD;
        END IF;
        RAISE EXCEPTION USING
            MESSAGE = 'audit_logs is append-only (' || TG_OP || ' blocked)',
            ERRCODE = 'check_violation';
    END;
    $$
"""

# The body before this revision, kept here so the downgrade does not follow the app.
_PREVIOUS_SQL = """
    CREATE OR REPLACE FUNCTION __SCHEMA__.audit_logs_append_only()
    RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
        IF current_setting('app.allow_audit_purge', true) = 'on' THEN
            RETURN COALESCE(OLD, NEW);
        END IF;
        RAISE EXCEPTION USING
            MESSAGE = 'audit_logs is append-only (' || TG_OP || ' blocked)',
            ERRCODE = 'check_violation';
    END;
    $$
"""


def _replace_function(sql: str) -> None:
    from app.db import _validate_schema_name  # noqa: PLC0415

    schema = str(op.get_bind().execute(text("SELECT current_schema()")).scalar_one())
    _validate_schema_name(schema)
    op.execute(sql.replace("__SCHEMA__", schema))


def upgrade() -> None:
    _replace_function(_FUNCTION_SQL)


def downgrade() -> None:
    _replace_function(_PREVIOUS_SQL)
