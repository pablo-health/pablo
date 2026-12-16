# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""a client signs a Good Faith Estimate in the intake packet

An intake signature names either a document version or an estimate:
``subject_kind`` says which, and a CHECK ties it to whether
``document_version_id`` is set. Existing rows are documents through the default.
An estimate keeps the digest of what was shown, and one signature delivers at
most one estimate. Two item kinds join the intake item CHECK.

Revision ID: a4aa8864ef29
Revises: c4e1a7d93b20
Create Date: 2026-12-16
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "a4aa8864ef29"
down_revision: str | Sequence[str] | None = "c4e1a7d93b20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Literals, so a later change to the model's lists cannot change this revision.
_ITEM_TYPES_BEFORE = (
    "section",
    "instructions",
    "demographics",
    "reason",
    "free_text",
    "single_choice",
    "multi_choice",
    "yes_no",
    "scale",
    "number",
    "date",
    "instrument",
    "emergency_contact",
    "guardian",
    "consent_document",
    "insurance_card",
    "document_request",
)
_ITEM_TYPES_AFTER = (*_ITEM_TYPES_BEFORE, "payment_method", "good_faith_estimate")


def _in_list(values: tuple[str, ...]) -> str:
    return ",".join(f"'{value}'" for value in values)


def _replace_check(table: str, name: str, condition: str) -> None:
    op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
    op.create_check_constraint(name, table, condition)


def _item_type_check(values: tuple[str, ...]) -> None:
    _replace_check(
        "intake_item_definitions",
        "ck_intake_item_definitions_type",
        f"item_type IN ({_in_list(values)})",
    )


def upgrade() -> None:
    # Idempotent: replayed over schemas the template already built at head.
    op.alter_column("patient_intake_signatures", "document_version_id", nullable=True)
    op.add_column(
        "patient_intake_signatures",
        sa.Column("subject_kind", sa.String(16), nullable=False, server_default="document"),
        if_not_exists=True,
    )
    _replace_check(
        "patient_intake_signatures",
        "ck_patient_intake_signatures_subject_kind",
        "subject_kind IN ('document','estimate')",
    )
    _replace_check(
        "patient_intake_signatures",
        "ck_patient_intake_signatures_subject",
        "(subject_kind = 'document') = (document_version_id IS NOT NULL)",
    )
    op.add_column(
        "good_faith_estimates", sa.Column("content_digest", sa.String(64)), if_not_exists=True
    )
    op.execute(
        "ALTER TABLE good_faith_estimates "
        "DROP CONSTRAINT IF EXISTS uq_good_faith_estimates_signature_id"
    )
    op.create_unique_constraint(
        "uq_good_faith_estimates_signature_id", "good_faith_estimates", ["signature_id"]
    )
    _item_type_check(_ITEM_TYPES_AFTER)


def downgrade() -> None:
    # Refuses while an estimate signature or a new item kind is stored: evidence is not deleted.
    _item_type_check(_ITEM_TYPES_BEFORE)
    op.drop_constraint(
        "uq_good_faith_estimates_signature_id", "good_faith_estimates", type_="unique"
    )
    op.drop_column("good_faith_estimates", "content_digest")
    op.drop_constraint(
        "ck_patient_intake_signatures_subject", "patient_intake_signatures", type_="check"
    )
    op.drop_constraint(
        "ck_patient_intake_signatures_subject_kind", "patient_intake_signatures", type_="check"
    )
    op.drop_column("patient_intake_signatures", "subject_kind")
    op.alter_column("patient_intake_signatures", "document_version_id", nullable=False)
