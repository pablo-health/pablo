# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""audit_logs.via

How a read reached its records: one record opened, a list or search
screen, the calendar, or a briefing. Set by the server on read rows; NULL
on writes and on every row written before this column, which cannot be
split after the fact.

Unconstrained short text, checked at the application boundary, the same as
``actor_component``. ``audit_logs`` is per-tenant, so this runs once per
schema through the tenant fan-out and the tenant template is regenerated.

Revision ID: f6c7d0f0a535
Revises: c5d2e8a1f3b7
Create Date: 2026-12-17
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "f6c7d0f0a535"
down_revision: str | Sequence[str] | None = "c5d2e8a1f3b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _current_schema() -> str:
    return op.get_bind().execute(text("SELECT current_schema()")).scalar_one()


def upgrade() -> None:
    schema = _current_schema()
    op.execute(f"ALTER TABLE {schema}.audit_logs ADD COLUMN IF NOT EXISTS via VARCHAR(16)")


def downgrade() -> None:
    schema = _current_schema()
    op.execute(f"ALTER TABLE {schema}.audit_logs DROP COLUMN IF EXISTS via")
