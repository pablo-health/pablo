# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""platform.idle_sessions: the idle sign-out clock when no Redis is configured

One row per sign-in, keyed by a hash of (subject, auth_time): when it was last
active, and when it idled out. Idempotent, like the rest of this chain. No PHI.

Revision ID: c8e4a17f2d93
Revises: d6a2f9c41e58
Create Date: 2026-12-24
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "c8e4a17f2d93"
down_revision: str | Sequence[str] | None = "d6a2f9c41e58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS platform.idle_sessions (
            session_hash    VARCHAR(64) NOT NULL PRIMARY KEY,
            last_active_at  TIMESTAMP WITH TIME ZONE NOT NULL,
            revoked_at      TIMESTAMP WITH TIME ZONE,
            expires_at      TIMESTAMP WITH TIME ZONE NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_platform_idle_sessions_expires_at
            ON platform.idle_sessions (expires_at);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS platform.idle_sessions;")
