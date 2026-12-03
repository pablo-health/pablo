# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""good faith estimates, and whether a client pays without insurance

Additive only, and a no-op over a schema built from the template. Row-level
security comes from the template pass after the chain: the table carries
``patient_id``.

Revision ID: b7d41e9c2a65
Revises: 9fe8c12bc497
Create Date: 2026-12-02
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "b7d41e9c2a65"
down_revision: str | Sequence[str] | None = "9fe8c12bc497"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = sa.Uuid(as_uuid=False)
_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column(
        "patients",
        sa.Column("pays_without_insurance", sa.Boolean(), nullable=True),
        if_not_exists=True,
    )
    op.create_table(
        "good_faith_estimates",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column(
            "patient_id", _UUID, sa.ForeignKey("patients.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("trigger", sa.String(20), nullable=False),
        sa.Column("delivered_via", sa.String(20), nullable=True),
        sa.Column(
            "signature_id",
            _UUID,
            sa.ForeignKey("patient_intake_signatures.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("appointment_id", _UUID, nullable=True),
        sa.Column("appointment_type_id", _UUID, nullable=True),
        sa.Column("draft_key", sa.String(200), nullable=True),
        sa.Column("scheduled_at", _TS, nullable=True),
        sa.Column("requested_at", _TS, nullable=True),
        sa.Column("due_by", sa.Date(), nullable=True),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("line_items", JSONB(), nullable=False),
        sa.Column(
            "diagnosis_codes", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("provider", JSONB(), nullable=True),
        sa.Column("tax_id_encrypted", sa.Text(), nullable=True),
        sa.Column("total_cents", sa.Integer(), nullable=True),
        sa.Column("issued_at", _TS, nullable=True),
        sa.Column("issued_by", _UUID, nullable=True),
        sa.Column("pdf_key", sa.Text(), nullable=True),
        sa.Column(
            "supersedes_id",
            _UUID,
            sa.ForeignKey("good_faith_estimates.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_by", _UUID, nullable=True),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.CheckConstraint(
            "status IN ('draft', 'issued', 'superseded', 'void')",
            name="ck_good_faith_estimates_status",
        ),
        sa.CheckConstraint(
            "trigger IN ('packet', 'scheduled', 'requested', 'reissue')",
            name="ck_good_faith_estimates_trigger",
        ),
        sa.CheckConstraint(
            "delivered_via IS NULL OR delivered_via IN ('packet_signature', 'clinician')",
            name="ck_good_faith_estimates_delivered_via",
        ),
        sa.CheckConstraint(
            "period_end >= period_start AND period_end < period_start + 366",
            name="ck_good_faith_estimates_period",
        ),
        if_not_exists=True,
    )
    op.create_index(
        "ix_good_faith_estimates_patient_id",
        "good_faith_estimates",
        ["patient_id"],
        if_not_exists=True,
    )
    op.create_index(
        "uq_good_faith_estimates_draft_key",
        "good_faith_estimates",
        ["draft_key"],
        unique=True,
        postgresql_where=sa.text("draft_key IS NOT NULL"),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("good_faith_estimates")
    op.drop_column("patients", "pays_without_insurance")
