# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""coverage uploads: the CSV files kept for a while after an import

Additive only, and a no-op over a schema built from the template. The table
is practice-level (registered not-row-scoped).

Revision ID: c3e81f5a0d27
Revises: a9d4e7c2f163
Create Date: 2026-12-12
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "c3e81f5a0d27"
down_revision: str | Sequence[str] | None = "a9d4e7c2f163"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = sa.Uuid(as_uuid=False)
_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "coverage_uploads",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("uploaded_by_user_id", _UUID, nullable=False),
        sa.Column("uploaded_at", _TS, nullable=False),
        sa.Column("file_name", sa.String(255), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("object_name", sa.String(512), nullable=False),
        sa.Column("rows_imported", sa.Integer(), nullable=False),
        sa.Column("rows_needing_look", sa.Integer(), nullable=False),
        sa.Column("file_problem", sa.Text(), nullable=True),
        sa.Column("delete_after", _TS, nullable=False),
        sa.Column("deleted_at", _TS, nullable=True),
        if_not_exists=True,
    )
    op.create_index(
        "ix_coverage_uploads_kept_until",
        "coverage_uploads",
        ["delete_after"],
        postgresql_where=sa.text("deleted_at IS NULL"),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_index("ix_coverage_uploads_kept_until", table_name="coverage_uploads", if_exists=True)
    op.drop_table("coverage_uploads", if_exists=True)
