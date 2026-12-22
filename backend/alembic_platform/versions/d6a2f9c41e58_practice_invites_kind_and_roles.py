# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""platform.practice_invites.kind and roles: what the invitee joins as

An invitation names whether the invitee joins as a clinician or as staff, and
the per-practice roles they start with; redeem applies both. Existing
invitations invite a clinician with no role, as before.

Idempotent, like the rest of this chain. No PHI: a kind and role keys.

Revision ID: d6a2f9c41e58
Revises: a3f8d1c6e297
Create Date: 2026-12-22
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "d6a2f9c41e58"
down_revision: str | Sequence[str] | None = "a3f8d1c6e297"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE platform.practice_invites"
        " ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'clinician',"
        " ADD COLUMN IF NOT EXISTS roles TEXT[] NOT NULL DEFAULT '{}'::text[];"
    )
    op.execute(
        "ALTER TABLE platform.practice_invites"
        " DROP CONSTRAINT IF EXISTS ck_practice_invites_kind,"
        " ADD CONSTRAINT ck_practice_invites_kind CHECK (kind IN ('clinician', 'staff'));"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE platform.practice_invites"
        " DROP CONSTRAINT IF EXISTS ck_practice_invites_kind,"
        " DROP COLUMN IF EXISTS roles,"
        " DROP COLUMN IF EXISTS kind;"
    )
