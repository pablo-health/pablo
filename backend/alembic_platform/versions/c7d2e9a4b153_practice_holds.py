# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""platform.practice_holds: an operator's hold on one practice

While a practice has an active hold (``released_at IS NULL``, at most one per
practice) its members see the hold's message instead of the app. A released
hold stays as the record of it. A ``self_service`` hold can be released by its
members through a verifier the deployment registers.

No PHI: operator-written text and account ids.

Revision ID: c7d2e9a4b153
Revises: b4e7d2a9c613
Create Date: 2026-12-15
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "c7d2e9a4b153"
down_revision: str | Sequence[str] | None = "b4e7d2a9c613"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS platform.practice_holds (
            id                         UUID         NOT NULL PRIMARY KEY,
            practice_id                VARCHAR(128) NOT NULL
                REFERENCES platform.practices (id) ON DELETE CASCADE,
            reason                     TEXT         NOT NULL,
            message                    TEXT         NOT NULL,
            later_message              TEXT,
            later_after_business_days  SMALLINT,
            held_at                    TIMESTAMP WITH TIME ZONE NOT NULL,
            held_by                    VARCHAR(255) NOT NULL,
            self_service               BOOLEAN      NOT NULL DEFAULT false,
            released_at                TIMESTAMP WITH TIME ZONE,
            released_by                VARCHAR(255),
            release_reason             TEXT,
            CONSTRAINT ck_practice_holds_later_pair
                CHECK ((later_message IS NULL) = (later_after_business_days IS NULL)),
            CONSTRAINT ck_practice_holds_later_after_positive
                CHECK (later_after_business_days IS NULL OR later_after_business_days >= 1),
            CONSTRAINT ck_practice_holds_release_pair
                CHECK ((released_at IS NULL) = (released_by IS NULL))
        );
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_practice_holds_active
            ON platform.practice_holds (practice_id)
            WHERE released_at IS NULL;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS platform.practice_holds;")
