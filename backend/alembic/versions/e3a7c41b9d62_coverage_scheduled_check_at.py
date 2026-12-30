# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""a coverage records when the claims pipeline last queued it a scheduled eligibility check

Adds nullable ``patient_coverage.scheduled_check_at``. Idempotent, so it
replays over a schema built from the template.

Revision ID: e3a7c41b9d62
Revises: b7e2c5a9d314
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "e3a7c41b9d62"
down_revision: str | Sequence[str] | None = "b7e2c5a9d314"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "patient_coverage",
        sa.Column("scheduled_check_at", sa.DateTime(timezone=True), nullable=True),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_column("patient_coverage", "scheduled_check_at")
