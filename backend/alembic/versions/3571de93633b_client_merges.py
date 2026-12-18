# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Client merge: the merge ledger, the merged-into pointer, deferrable client FKs

patients gains merged_into_id and merged_at: a record merged into
another is archived and points at the one that stayed. client_merges is one
row per merge, client_merge_moves every row it changed, so the owner can
undo it. Their row policies, and the move arm on every client-keyed table, come
from the reconcile pass that follows every migration.

The eight composite foreign keys that pin a child row to its parent's client
become DEFERRABLE INITIALLY IMMEDIATE: every statement still checks them at
once, and only the merge defers them, so it can move parent and child in either
order inside one transaction.

A trigger on client_merges refuses changes to the records a merge joined, and
arms it only for the owner, an admin, or the merger still primary on the survivor.

Idempotent, like every revision in this chain: it is fanned out once per
practice schema.

Revision ID: 3571de93633b
Revises: a4aa8864ef29
Create Date: 2026-12-14
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "3571de93633b"
down_revision: str | Sequence[str] | None = "a4aa8864ef29"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: (table, constraint): the composite FKs a merge must move parent and child under.
DEFERRED_CLIENT_FKS: tuple[tuple[str, str], ...] = (
    ("note_chart_proposals", "fk_note_chart_proposals_intake"),
    ("patient_intake_artifacts", "fk_patient_intake_artifacts_assignment"),
    ("patient_intake_responses", "fk_patient_intake_responses_assignment"),
    ("patient_intake_review_events", "fk_patient_intake_review_events_assignment"),
    ("patient_intake_signatures", "fk_patient_intake_signatures_assignment"),
    ("patient_message_attachments", "fk_patient_message_attachments_document"),
    ("patient_message_attachments", "fk_patient_message_attachments_message"),
    ("patient_messages", "fk_patient_messages_thread"),
)


def _present_fks(bind: sa.engine.Connection) -> set[str]:
    """The DEFERRED_CLIENT_FKS this schema has: one rebuilt from part of the chain can lack one."""
    return set(
        bind.execute(
            sa.text(
                "SELECT conname FROM pg_constraint"
                " WHERE connamespace = to_regnamespace(current_schema()) AND conname = ANY(:c)"
            ),
            {"c": [c for _, c in DEFERRED_CLIENT_FKS]},
        ).scalars()
    )


def upgrade() -> None:
    # search_path is set to the tenant schema by the runner.
    op.execute(
        "ALTER TABLE patients "
        "ADD COLUMN IF NOT EXISTS merged_into_id UUID "
        "REFERENCES patients (id) ON DELETE SET NULL, "
        "ADD COLUMN IF NOT EXISTS merged_at TIMESTAMPTZ"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS client_merges (
            id                 UUID         PRIMARY KEY,
            survivor_id        UUID         NOT NULL
                REFERENCES patients (id) ON DELETE CASCADE,
            merged_id          UUID         NOT NULL
                REFERENCES patients (id) ON DELETE CASCADE,
            merged_by          UUID         NOT NULL,
            merged_at          TIMESTAMPTZ  NOT NULL,
            survivor_before    JSONB        NOT NULL,
            merged_before      JSONB        NOT NULL,
            survivor_after     JSONB        NOT NULL DEFAULT '{}'::jsonb,
            field_sources      JSONB        NOT NULL DEFAULT '{}'::jsonb,
            state              VARCHAR(8)   NOT NULL,
            moving             BOOLEAN      NOT NULL DEFAULT false,
            undo_closed_at     TIMESTAMPTZ,
            undo_closed_reason VARCHAR(32),
            undone_at          TIMESTAMPTZ,
            undone_by          UUID,
            CONSTRAINT ck_client_merges_state CHECK (state IN ('done', 'undone')),
            CONSTRAINT ck_client_merges_undo_closed_reason CHECK (
                undo_closed_reason IS NULL OR undo_closed_reason IN ('claim_submitted')
            ),
            CONSTRAINT ck_client_merges_two_records CHECK (survivor_id <> merged_id)
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_client_merges_merged_done "
        "ON client_merges (merged_id) WHERE state = 'done'"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_client_merges_survivor ON client_merges (survivor_id)"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS client_merge_moves (
            id          UUID         PRIMARY KEY,
            merge_id    UUID         NOT NULL
                REFERENCES client_merges (id) ON DELETE CASCADE,
            seq         INTEGER      NOT NULL,
            table_name  VARCHAR(63)  NOT NULL,
            pk          JSONB        NOT NULL,
            column_name VARCHAR(63)  NOT NULL,
            kind        VARCHAR(8)   NOT NULL,
            before      JSONB,
            after       JSONB,
            CONSTRAINT ck_client_merge_moves_kind
                CHECK (kind IN ('moved', 'updated', 'deleted', 'inserted')),
            CONSTRAINT uq_client_merge_moves_seq UNIQUE (merge_id, seq)
        )
        """
    )
    bind = op.get_bind()
    present = _present_fks(bind)
    for table, constraint in DEFERRED_CLIENT_FKS:
        if constraint in present:
            op.execute(
                f"ALTER TABLE {table} ALTER CONSTRAINT {constraint} DEFERRABLE INITIALLY IMMEDIATE"
            )
    # Imported here, not at the top: the revision files are also loaded without
    # env.py (stamping a new schema at head reads the whole script directory),
    # and only env.py puts backend/ on sys.path.
    from app.db.rls_inference.client_merge import merge_guard_statements  # noqa: PLC0415

    schema = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    for statement in merge_guard_statements(schema):
        op.execute(statement)


def downgrade() -> None:
    # The move arm on every client-keyed table reads client_merges.
    arms = op.get_bind().execute(
        sa.text(
            "SELECT tablename, policyname FROM pg_policies WHERE schemaname = current_schema() "
            "AND policyname LIKE 'rls\\_client\\_merge\\_move\\_%'"
        )
    )
    for table, policy in arms.all():
        op.execute(f"DROP POLICY IF EXISTS {policy} ON {table}")
    present = _present_fks(op.get_bind())
    for table, constraint in DEFERRED_CLIENT_FKS:
        if constraint in present:
            op.execute(f"ALTER TABLE {table} ALTER CONSTRAINT {constraint} NOT DEFERRABLE")
    op.execute("DROP TABLE IF EXISTS client_merge_moves")
    op.execute("DROP TABLE IF EXISTS client_merges")
    op.execute("DROP FUNCTION IF EXISTS client_merges_guard()")
    op.execute(
        "ALTER TABLE patients DROP COLUMN IF EXISTS merged_at, DROP COLUMN IF EXISTS merged_into_id"
    )
