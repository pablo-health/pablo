# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""a charge records how much of it was refunded, and a part refund keeps the rest collected

Adds ``patient_charges.refunded_cents`` (Stripe's cumulative ``amount_refunded``)
and the ``part_refunded`` status. A row a full refund predates keeps 0:
``refunded`` alone already says none of it was collected.

Revision ID: d3f81a6c2e47
Revises: a9d4e7c2f163
Create Date: 2026-12-10
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "d3f81a6c2e47"
down_revision: str | Sequence[str] | None = "a9d4e7c2f163"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATUS = "ck_patient_charges_status"
_REFUNDED = "ck_patient_charges_refunded"
_STATUSES = ("pending", "succeeded", "failed", "refunded", "disputed", "dispute_lost")


def _status_check(statuses: tuple[str, ...]) -> None:
    op.drop_constraint(_STATUS, "patient_charges", type_="check")
    listed = ", ".join(f"'{status}'" for status in statuses)
    op.create_check_constraint(_STATUS, "patient_charges", f"status IN ({listed})")


def upgrade() -> None:
    op.add_column(
        "patient_charges",
        sa.Column("refunded_cents", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(_REFUNDED, "patient_charges", "refunded_cents <= amount_cents")
    _status_check((*_STATUSES, "part_refunded"))


def downgrade() -> None:
    # Fails while a partially refunded row exists, rather than losing what was refunded.
    _status_check(_STATUSES)
    op.drop_constraint(_REFUNDED, "patient_charges", type_="check")
    op.drop_column("patient_charges", "refunded_cents")
