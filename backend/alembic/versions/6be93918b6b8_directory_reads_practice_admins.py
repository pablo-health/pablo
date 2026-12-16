# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The practice directory role reads practice_admins.user_id

``rls_practice_billing`` on claims, claim_lines and claim_events names no
role, so the directory role evaluates it whenever a directory function reads
those tables, and its first arm reads ``practice_admins``. Without this the
read fails with permission denied. The role gets that one column and no
policy: practice_admins has no row security.

Revision ID: 6be93918b6b8
Revises: eefb3853e0bb
Create Date: 2026-12-14
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]

revision: str = "6be93918b6b8"
down_revision: str | Sequence[str] | None = "eefb3853e0bb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Literals, as in d4a7e2c91b06: a later rename of the constants must not change this.
_ROLE = "pablo_practice_directory"


def _schema() -> str | None:
    """The practice schema this pass migrates, or None for the template schema."""
    from app.db import DEFAULT_PRACTICE_SCHEMA, _validate_schema_name  # noqa: PLC0415

    schema = op.get_bind().execute(text("SELECT current_schema()")).scalar()
    if not schema:
        msg = "directory_reads_practice_admins: no current schema to migrate"
        raise RuntimeError(msg)
    _validate_schema_name(schema)
    # The template schema carries no directory access and nothing reads it.
    return None if schema == DEFAULT_PRACTICE_SCHEMA else str(schema)


def upgrade() -> None:
    if schema := _schema():
        op.execute(f"GRANT SELECT (user_id) ON {schema}.practice_admins TO {_ROLE}")


def downgrade() -> None:
    if schema := _schema():
        op.execute(f"REVOKE SELECT (user_id) ON {schema}.practice_admins FROM {_ROLE}")  # noqa: S608 — validated
