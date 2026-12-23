# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""claim receipts for a person sending a claim on, and for a held claim

``validated`` records who sent a draft claim on and the scrub warnings still
standing when they did. ``held_for_review`` was already written by the submit
worker but missing from the constraint, so a held claim failed its insert.

The kind list is a CHECK constraint, so widening it is a drop and recreate.
Nothing is backfilled.

Revision ID: e3b7c1d9a5f2
Revises: 5a9ed2006896
Create Date: 2026-12-22
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "e3b7c1d9a5f2"
down_revision: str | Sequence[str] | None = "5a9ed2006896"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONSTRAINT = "ck_claim_events_kind"
_TABLE = "claim_events"

_KINDS_BEFORE = (
    "submitted",
    "ch_accepted",
    "payer_accepted",
    "rejected",
    "stalled",
    "acknowledged",
    "status_checked",
    "deadline_approaching",
    "deadline_missed",
    "adjudicated",
)

_KINDS_AFTER = (*_KINDS_BEFORE, "held_for_review", "validated")


def _in_list(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade() -> None:
    op.drop_constraint(_CONSTRAINT, _TABLE, type_="check")
    op.create_check_constraint(_CONSTRAINT, _TABLE, f"kind IN ({_in_list(_KINDS_AFTER)})")


def downgrade() -> None:
    # Rows of the new kinds would fail the narrower constraint. The claim's
    # own state survives their loss.
    op.execute(f"DELETE FROM {_TABLE} WHERE kind IN ('held_for_review', 'validated')")  # noqa: S608 - constant table name
    op.drop_constraint(_CONSTRAINT, _TABLE, type_="check")
    op.create_check_constraint(_CONSTRAINT, _TABLE, f"kind IN ({_in_list(_KINDS_BEFORE)})")
