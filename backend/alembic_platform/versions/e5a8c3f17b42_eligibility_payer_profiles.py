# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""platform.eligibility_payer_profiles: what eligibility refreshes learned per payer

One row per payer id, shared by every practice: counts of which service type
found benefits, which administrator a carve-out names, which passes ran,
reject codes and response times (``app.claims.payer_profiles``). No PHI and
no practice: nothing in a row names a client or who asked.

Revision ID: e5a8c3f17b42
Revises: a6248b0a751e
Create Date: 2026-12-08
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "e5a8c3f17b42"
down_revision: str | Sequence[str] | None = "a6248b0a751e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS platform.eligibility_payer_profiles (
            payer_id    VARCHAR(80) NOT NULL PRIMARY KEY,
            profile     JSONB NOT NULL,
            updated_at  TIMESTAMP WITH TIME ZONE NOT NULL
        );
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS platform.eligibility_payer_profiles;")
