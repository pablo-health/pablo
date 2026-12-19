# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""platform.practices.accept_verbal_ai_notes_consent: on for existing practices

Whether a client's spoken answer at the start of a session is enough to record
it. Off, recording waits for the client's signed consent form.

Existing practices are turned on, so nothing they do changes on upgrade; the
column default is then set to off, so every practice created afterwards waits
for the signed form.

No PHI: a single practice preference.

**Written idempotently** on the paths that materialise the platform tables
from the models before this chain runs: there the column already exists with
the off default and no practice rows, and both statements are no-ops.

Revision ID: a3f8d1c6e297
Revises: c7d2e9a4b153
Create Date: 2026-12-18
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "a3f8d1c6e297"
down_revision: str | Sequence[str] | None = "c7d2e9a4b153"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE platform.practices"
        " ADD COLUMN IF NOT EXISTS accept_verbal_ai_notes_consent BOOLEAN NOT NULL DEFAULT true;"
    )
    op.execute(
        "ALTER TABLE platform.practices"
        " ALTER COLUMN accept_verbal_ai_notes_consent SET DEFAULT false;"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE platform.practices DROP COLUMN IF EXISTS accept_verbal_ai_notes_consent;"
    )
