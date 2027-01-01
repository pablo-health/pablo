# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""a coverage keeps its previous eligibility answer beside the latest

Adds nullable ``patient_coverage.previous_271`` and
``previous_verified_at``, so each answer can be compared with the one
before. No backfill: existing rows start with no previous answer.
Idempotent, so it replays over a schema built from the template.

Revision ID: f4da99702a7c
Revises: d4e1b7a93c52
Create Date: 2027-01-01
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "f4da99702a7c"
down_revision: str | Sequence[str] | None = "d4e1b7a93c52"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "patient_coverage",
        sa.Column("previous_271", postgresql.JSONB(), nullable=True),
        if_not_exists=True,
    )
    op.add_column(
        "patient_coverage",
        sa.Column("previous_verified_at", sa.DateTime(timezone=True), nullable=True),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_column("patient_coverage", "previous_verified_at")
    op.drop_column("patient_coverage", "previous_271")
