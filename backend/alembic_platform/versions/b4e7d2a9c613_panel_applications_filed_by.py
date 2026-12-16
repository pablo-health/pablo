# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who filed each panel application

A clinician can now file and track her own applications. ``filed_by`` says
which rows are hers to change. Every existing row was filed by an operator,
so the server default backfills them as ``operator``, and an operator writer
that never names the column keeps working.

Revision ID: b4e7d2a9c613
Revises: 06f8d136afea
Create Date: 2026-12-15
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]

revision: str = "b4e7d2a9c613"
down_revision: str | Sequence[str] | None = "06f8d136afea"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "platform.panel_applications"
_CHECK = "ck_panel_applications_filed_by"


def upgrade() -> None:
    # Idempotent: a fresh install's baseline applies the current template,
    # which already has the column and the check.
    op.execute(
        f"ALTER TABLE {_TABLE} "
        "ADD COLUMN IF NOT EXISTS filed_by VARCHAR(16) NOT NULL DEFAULT 'operator'"
    )
    op.execute(f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS {_CHECK}")
    op.execute(
        f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_CHECK} "
        "CHECK (filed_by IN ('clinician', 'operator'))"
    )


def downgrade() -> None:
    op.execute(f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS {_CHECK}")
    op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN IF EXISTS filed_by")
