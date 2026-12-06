# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""appointments.manage_token_hash: the booker's view-and-cancel token, hashed

A hold now carries two tokens. The confirmation token is mailed to the
address on the form and is the only one that confirms the hold; the manage
token goes back in the booking response. Only the SHA-256 digest is stored.

Revision ID: 361800c1a06c
Revises: c3f8a1d6e924
Create Date: 2026-12-05
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "361800c1a06c"
down_revision: str | Sequence[str] | None = "c3f8a1d6e924"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE appointments ADD COLUMN IF NOT EXISTS manage_token_hash VARCHAR(64) NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_appointments_manage_token_hash "
        "ON appointments (manage_token_hash) "
        "WHERE manage_token_hash IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_appointments_manage_token_hash")
    op.execute("ALTER TABLE appointments DROP COLUMN IF EXISTS manage_token_hash")
