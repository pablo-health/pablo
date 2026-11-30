# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""eligibility refresh: runs, passes, items and the checks each pass sends

Additive only, and a no-op over a schema built from the template. Row-level
security comes from the template pass after the chain: items carry
``patient_id``; runs and passes are practice-level.

Revision ID: 9fe8c12bc497
Revises: 935993fc0ba8
Create Date: 2026-11-29
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "9fe8c12bc497"
down_revision: str | Sequence[str] | None = "935993fc0ba8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = sa.Uuid(as_uuid=False)
_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "eligibility_refresh_runs",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("started_by_user_id", _UUID, nullable=False),
        sa.Column("started_at", _TS, nullable=False),
        sa.Column("finished_at", _TS, nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False),
        sa.Column("check_count", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'complete', 'failed')",
            name="ck_eligibility_refresh_runs_status",
        ),
        if_not_exists=True,
    )
    op.create_index(
        "ux_eligibility_refresh_runs_one_open",
        "eligibility_refresh_runs",
        [sa.text("(true)")],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
        if_not_exists=True,
    )
    op.create_table(
        "eligibility_refresh_passes",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column(
            "run_id",
            _UUID,
            sa.ForeignKey("eligibility_refresh_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("pass_kind", sa.String(20), nullable=False),
        sa.Column("service_type", sa.String(4), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("vendor_batch_ids", JSONB(), nullable=False),
        sa.Column("submitted", sa.Integer(), nullable=False),
        sa.Column("completed", sa.Integer(), nullable=False),
        sa.Column("failed_count", sa.Integer(), nullable=False),
        sa.Column("poll_attempts", sa.Integer(), nullable=False),
        sa.Column("next_poll_at", _TS, nullable=True),
        sa.Column("started_at", _TS, nullable=False),
        sa.Column("finished_at", _TS, nullable=True),
        sa.CheckConstraint(
            "pass_kind IN ('primary', 'carveout', 'service_type', 'recheck')",
            name="ck_eligibility_refresh_passes_kind",
        ),
        sa.CheckConstraint(
            "status IN ('planned', 'submitted', 'complete', 'failed')",
            name="ck_eligibility_refresh_passes_status",
        ),
        sa.UniqueConstraint("run_id", "ordinal", name="uq_eligibility_refresh_passes_ordinal"),
        if_not_exists=True,
    )
    op.create_table(
        "eligibility_refresh_items",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column(
            "run_id",
            _UUID,
            sa.ForeignKey("eligibility_refresh_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "coverage_id",
            _UUID,
            sa.ForeignKey("patient_coverage.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "patient_id", _UUID, sa.ForeignKey("patients.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column(
            "answered_by_pass_id",
            _UUID,
            sa.ForeignKey("eligibility_refresh_passes.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("error_code", sa.String(40), nullable=True),
        sa.Column("error_text", sa.Text(), nullable=True),
        sa.Column("summary", JSONB(), nullable=True),
        sa.Column("carveout_name", sa.String(255), nullable=True),
        sa.Column("carveout_payer_id", sa.String(80), nullable=True),
        sa.Column("carveout_member_id", sa.String(80), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'done', 'failed')", name="ck_eligibility_refresh_items_status"
        ),
        sa.UniqueConstraint("run_id", "coverage_id", name="uq_eligibility_refresh_items_coverage"),
        if_not_exists=True,
    )
    op.create_table(
        "eligibility_refresh_checks",
        sa.Column(
            "pass_id",
            _UUID,
            sa.ForeignKey("eligibility_refresh_passes.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "item_id",
            _UUID,
            sa.ForeignKey("eligibility_refresh_items.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("batch_id", sa.String(80), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'done', 'failed')", name="ck_eligibility_refresh_checks_status"
        ),
        if_not_exists=True,
    )


def downgrade() -> None:
    for table in (
        "eligibility_refresh_checks",
        "eligibility_refresh_items",
        "eligibility_refresh_passes",
        "eligibility_refresh_runs",
    ):
        op.drop_table(table)
