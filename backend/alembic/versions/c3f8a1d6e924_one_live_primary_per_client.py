# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""patient_clinicians: one live primary grant per client

A partial unique index on ``patient_id`` over rows with ``role = 'primary'``
and no ``expires_at``. A schema that already holds a client with two such
rows fails the upgrade with a message rather than picking one: which
clinician keeps the client is a person's decision.

Idempotent, like every revision in this chain: it is fanned out once per
practice schema.

Revision ID: c3f8a1d6e924
Revises: 431501522fb9
Create Date: 2026-12-03
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "c3f8a1d6e924"
down_revision: str | Sequence[str] | None = "431501522fb9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            CREATE UNIQUE INDEX IF NOT EXISTS uq_patient_clinicians_one_live_primary
                ON patient_clinicians (patient_id)
                WHERE role = 'primary' AND expires_at IS NULL;
        EXCEPTION WHEN unique_violation THEN
            RAISE EXCEPTION
                'schema %: a client has more than one live primary clinician; '
                'end all but one of those grants, then upgrade again', current_schema();
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_patient_clinicians_one_live_primary;")
