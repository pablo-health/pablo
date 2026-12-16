# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""good faith estimate re-issues, portal delivery and acknowledgement

Additive: five nullable columns, the re-issue reason's CHECK, ``portal`` in the
delivery CHECK, and one pending re-issue per client.

Revision ID: c4e1a7d93b20
Revises: 6be93918b6b8
Create Date: 2026-12-16
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "c4e1a7d93b20"
down_revision: str | Sequence[str] | None = "6be93918b6b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "good_faith_estimates"
_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("reissue_reason", sa.String(30)), if_not_exists=True)
    op.add_column(_TABLE, sa.Column("edited_at", _TS), if_not_exists=True)
    op.add_column(_TABLE, sa.Column("acknowledged_at", _TS), if_not_exists=True)
    op.add_column(_TABLE, sa.Column("schedule_basis", JSONB()), if_not_exists=True)
    op.add_column(_TABLE, sa.Column("renewal_opened_at", _TS), if_not_exists=True)
    # Drop-then-add: a schema built from the template already has both CHECKs.
    for name in ("ck_good_faith_estimates_delivered_via", "ck_good_faith_estimates_reissue_reason"):
        op.execute(f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS {name}")
    op.create_check_constraint(
        "ck_good_faith_estimates_delivered_via",
        _TABLE,
        "delivered_via IS NULL OR delivered_via IN ('packet_signature', 'clinician', 'portal')",
    )
    op.create_check_constraint(
        "ck_good_faith_estimates_reissue_reason",
        _TABLE,
        "reissue_reason IS NULL OR reissue_reason IN ('services_changed', 'frequency_changed', "
        "'fee_changed', 'period_ending', 'client_request')",
    )
    op.create_index(
        "uq_good_faith_estimates_pending_reissue",
        _TABLE,
        ["patient_id"],
        unique=True,
        postgresql_where=sa.text("trigger = 'reissue' AND status = 'draft'"),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_index("uq_good_faith_estimates_pending_reissue", table_name=_TABLE)
    op.drop_constraint("ck_good_faith_estimates_reissue_reason", _TABLE)
    op.drop_constraint("ck_good_faith_estimates_delivered_via", _TABLE)
    op.create_check_constraint(
        "ck_good_faith_estimates_delivered_via",
        _TABLE,
        "delivered_via IS NULL OR delivered_via IN ('packet_signature', 'clinician')",
    )
    for column in (
        "renewal_opened_at",
        "schedule_basis",
        "acknowledged_at",
        "edited_at",
        "reissue_reason",
    ):
        op.drop_column(_TABLE, column)
