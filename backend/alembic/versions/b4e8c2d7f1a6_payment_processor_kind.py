# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""charge ledger and saved cards: which processor each row belongs to

``processor_kind`` on ``patient_charges`` and ``patient_payment_methods``,
defaulted to ``'stripe'``, the only processor before this revision. A payment
id is unique per processor, not across them, so the payment-id index becomes
``(processor_kind, stripe_payment_intent_id)``.

Written with ``IF [NOT] EXISTS`` so the revision re-walks over a schema built
from the tenant template.

Revision ID: b4e8c2d7f1a6
Revises: a9d4e7c2f163
Create Date: 2026-12-14
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "b4e8c2d7f1a6"
down_revision: str | Sequence[str] | None = "a9d4e7c2f163"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("patient_charges", "patient_payment_methods")
_INDEX = "ux_patient_charges_payment_intent"


def _payment_index(columns: str) -> None:
    op.execute(f"DROP INDEX IF EXISTS {_INDEX}")
    op.execute(
        f"CREATE UNIQUE INDEX {_INDEX} ON patient_charges ({columns}) "
        "WHERE stripe_payment_intent_id IS NOT NULL"
    )


def upgrade() -> None:
    for table in _TABLES:
        op.execute(
            f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS "
            "processor_kind VARCHAR(32) NOT NULL DEFAULT 'stripe'"
        )
    _payment_index("processor_kind, stripe_payment_intent_id")


def downgrade() -> None:
    _payment_index("stripe_payment_intent_id")
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS processor_kind")
