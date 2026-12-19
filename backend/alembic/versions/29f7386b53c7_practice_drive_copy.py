# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""practice_drive_copy: where a practice's weekly copy goes

Additive only, and a no-op over a schema built from the template. The table is
practice-level (not row-scoped), registered in app.db.not_row_scoped.

Revision ID: 29f7386b53c7
Revises: c5d2e8a1f3b7
Create Date: 2026-12-19
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "29f7386b53c7"
down_revision: str | Sequence[str] | None = "c5d2e8a1f3b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "practice_drive_copy",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column("connected_by_user_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("account_email", sa.String(320), nullable=False),
        sa.Column("hosted_domain", sa.String(255), nullable=False),
        sa.Column("refresh_token", sa.Text(), nullable=False),
        sa.Column("folder_id", sa.String(255), nullable=False),
        sa.Column("attestation_version", sa.String(16), nullable=False),
        sa.Column("attested_at", _TS, nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("last_run_at", _TS, nullable=True),
        sa.Column("last_success_at", _TS, nullable=True),
        sa.Column("last_error_code", sa.String(64), nullable=True),
        sa.Column(
            "consecutive_failures", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("kept_file_ids", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        if_not_exists=True,
    )
    op.create_index(
        "ux_practice_drive_copy_one",
        "practice_drive_copy",
        [sa.text("(true)")],
        unique=True,
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_index("ux_practice_drive_copy_one", table_name="practice_drive_copy", if_exists=True)
    op.drop_table("practice_drive_copy", if_exists=True)
