# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""a patient's upload records its malware scan state

Adds nullable ``patient_documents.scan_status`` (pending, clean, infected,
unavailable). NULL means no scanner was configured when the file landed.
Idempotent, so it replays over a schema built from the template.

Revision ID: d4e1b7a93c52
Revises: c20b91cbd71b
Create Date: 2026-12-28
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "d4e1b7a93c52"
down_revision: str | Sequence[str] | None = "c20b91cbd71b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "patient_documents",
        sa.Column("scan_status", sa.String(length=16), nullable=True),
        if_not_exists=True,
    )
    op.execute(
        "ALTER TABLE patient_documents DROP CONSTRAINT IF EXISTS ck_patient_documents_scan_status"
    )
    op.create_check_constraint(
        "ck_patient_documents_scan_status",
        "patient_documents",
        "scan_status IS NULL OR scan_status IN ('pending', 'clean', 'infected', 'unavailable')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_patient_documents_scan_status", "patient_documents", type_="check")
    op.drop_column("patient_documents", "scan_status")
