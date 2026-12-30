# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""supervision_pairings, note_cosigns, and the kind of a note signature

``supervision_pairings`` records who supervises whom; it is registered
not-row-scoped, like ``practice_admins``. ``note_cosigns`` is where a
supervisee's signed note stands with the supervisor; it is a note child, so
its policy follows the note and lands with the reconcile pass after migrate.
``note_signatures.kind`` tells a co-signature from a signed version; every
existing row is ``sign``, so the unique key widens to include it.

Idempotent, like every revision in this chain: it is fanned out once per
practice schema.

Revision ID: 5d2b8e7a41c3
Revises: 9c4e1b7d2a58
Create Date: 2026-12-30
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]

revision: str = "5d2b8e7a41c3"
down_revision: str | Sequence[str] | None = "9c4e1b7d2a58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS supervision_pairings (
            id                 UUID        PRIMARY KEY,
            supervisor_user_id UUID        NOT NULL,
            supervisee_user_id UUID        NOT NULL,
            starts_on          DATE        NOT NULL,
            ends_on            DATE,
            created_by         UUID        NOT NULL,
            created_at         TIMESTAMPTZ NOT NULL,
            ended_by           UUID,
            ended_at           TIMESTAMPTZ,
            CONSTRAINT ck_supervision_pairings_two_people
                CHECK (supervisor_user_id <> supervisee_user_id),
            CONSTRAINT ck_supervision_pairings_dates
                CHECK (ends_on IS NULL OR ends_on >= starts_on)
        );
        CREATE INDEX IF NOT EXISTS ix_supervision_pairings_supervisee
            ON supervision_pairings (supervisee_user_id);
        CREATE INDEX IF NOT EXISTS ix_supervision_pairings_supervisor
            ON supervision_pairings (supervisor_user_id);

        CREATE TABLE IF NOT EXISTS note_cosigns (
            id                 UUID        PRIMARY KEY,
            note_id            UUID        NOT NULL REFERENCES notes (id) ON DELETE CASCADE,
            pairing_id         UUID        NOT NULL,
            supervisor_user_id UUID        NOT NULL,
            state              TEXT        NOT NULL,
            comment            TEXT,
            requested_at       TIMESTAMPTZ NOT NULL,
            decided_at         TIMESTAMPTZ,
            CONSTRAINT uq_note_cosigns_note UNIQUE (note_id),
            CONSTRAINT ck_note_cosigns_state
                CHECK (state IN ('awaiting', 'returned', 'cosigned'))
        );
        CREATE INDEX IF NOT EXISTS ix_note_cosigns_supervisor_state
            ON note_cosigns (supervisor_user_id, state);

        ALTER TABLE note_signatures
            ADD COLUMN IF NOT EXISTS kind VARCHAR(10) NOT NULL DEFAULT 'sign';
        ALTER TABLE note_signatures DROP CONSTRAINT IF EXISTS ck_note_signatures_kind;
        ALTER TABLE note_signatures
            ADD CONSTRAINT ck_note_signatures_kind CHECK (kind IN ('sign', 'cosign'));
        ALTER TABLE note_signatures DROP CONSTRAINT IF EXISTS uq_note_signatures_note_version;
        ALTER TABLE note_signatures
            ADD CONSTRAINT uq_note_signatures_note_version UNIQUE (note_id, kind, version);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DELETE FROM note_signatures WHERE kind = 'cosign';
        ALTER TABLE note_signatures DROP CONSTRAINT IF EXISTS uq_note_signatures_note_version;
        ALTER TABLE note_signatures
            ADD CONSTRAINT uq_note_signatures_note_version UNIQUE (note_id, version);
        ALTER TABLE note_signatures DROP CONSTRAINT IF EXISTS ck_note_signatures_kind;
        ALTER TABLE note_signatures DROP COLUMN IF EXISTS kind;
        DROP TABLE IF EXISTS note_cosigns;
        DROP TABLE IF EXISTS supervision_pairings;
        """
    )
