# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""a write-off records whether a claim produced the balance, and who approved it

Adds ``failed_collection`` to the write-off reasons, ``patient_charges.insured_balance``
(false on every existing row) and ``patient_charges.approved_by``, with a CHECK
that a flagged row is a write-off naming its approver.

Idempotent, so it replays over a schema built from the template.

Revision ID: b7e2c5a9d314
Revises: 7a7c2fa4ecc0
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "b7e2c5a9d314"
down_revision: str | Sequence[str] | None = "7a7c2fa4ecc0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_REASON = "ck_patient_charges_write_off_reason"
_INSURED = "ck_patient_charges_insured_write_off"
_REASONS = ("hardship", "small_balance", "courtesy", "error")


def _reason_check(reasons: tuple[str, ...]) -> None:
    op.execute(f"ALTER TABLE patient_charges DROP CONSTRAINT IF EXISTS {_REASON}")
    listed = ", ".join(f"'{reason}'" for reason in reasons)
    op.create_check_constraint(
        _REASON, "patient_charges", f"write_off_reason IS NULL OR write_off_reason IN ({listed})"
    )


def upgrade() -> None:
    _reason_check((*_REASONS, "failed_collection"))
    op.add_column(
        "patient_charges",
        sa.Column("insured_balance", sa.Boolean(), nullable=False, server_default=sa.false()),
        if_not_exists=True,
    )
    op.add_column(
        "patient_charges",
        sa.Column("approved_by", sa.String(length=128), nullable=True),
        if_not_exists=True,
    )
    op.execute(f"ALTER TABLE patient_charges DROP CONSTRAINT IF EXISTS {_INSURED}")
    op.create_check_constraint(
        _INSURED,
        "patient_charges",
        "NOT insured_balance OR (kind = 'write_off' AND approved_by IS NOT NULL)",
    )


def downgrade() -> None:
    op.drop_constraint(_INSURED, "patient_charges", type_="check")
    op.drop_column("patient_charges", "approved_by")
    op.drop_column("patient_charges", "insured_balance")
    # Fails while a failed_collection write-off exists, rather than relabel it.
    _reason_check(_REASONS)
