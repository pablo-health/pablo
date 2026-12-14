# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""client_email_consent_events: each answer a client gave about email

One row per answer, appended and never changed: whether the client agreed to,
or declined, receiving their health information by email, who recorded it
(staff, the client in the portal, an intake form) and a digest of the exact
wording they answered. See ``ClientEmailConsentEventRow`` for the columns.

Also adds ``patients.phi_email_consent_source``, which says where the current
answer on the chart came from.

The reconcile pass that follows every migration gives the table the
``has_patient_access`` row policy and the patient principal's own-row arm.
Additive only, and idempotent: it is fanned out once per practice schema.

Revision ID: b8d41e7c2a95
Revises: eefb3853e0bb
Create Date: 2026-12-14
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "b8d41e7c2a95"
down_revision: str | Sequence[str] | None = "eefb3853e0bb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # search_path is set to the tenant schema by the runner; unqualified table
    # refs resolve to that schema.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS client_email_consent_events (
            id                          UUID        PRIMARY KEY,
            patient_id                  UUID        NOT NULL
                REFERENCES patients (id) ON DELETE CASCADE,
            decision                    VARCHAR(16) NOT NULL,
            source                      VARCHAR(16) NOT NULL,
            wording_document_version_id UUID,
            wording_digest              VARCHAR(64) NOT NULL,
            recorded_at                 TIMESTAMPTZ NOT NULL,
            recorded_by_user_id         UUID,
            intake_submission_id        UUID,
            CONSTRAINT ck_client_email_consent_events_decision
                CHECK (decision IN ('granted', 'declined')),
            CONSTRAINT ck_client_email_consent_events_source
                CHECK (source IN ('staff', 'portal', 'intake_form')),
            CONSTRAINT ck_client_email_consent_events_recorded_by
                CHECK (source <> 'staff' OR recorded_by_user_id IS NOT NULL)
        );
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_client_email_consent_events_patient_recorded "
        "ON client_email_consent_events (patient_id, recorded_at);"
    )
    op.execute("ALTER TABLE patients ADD COLUMN IF NOT EXISTS phi_email_consent_source VARCHAR(20)")


def downgrade() -> None:
    op.execute("ALTER TABLE patients DROP COLUMN IF EXISTS phi_email_consent_source")
    op.execute("DROP TABLE IF EXISTS client_email_consent_events CASCADE;")
