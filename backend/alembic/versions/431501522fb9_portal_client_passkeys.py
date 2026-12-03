# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""portal client passkeys: six tables, minted_via and code_source

Additive only, and a no-op over a schema built from the template. The six
tables are not row-scoped (``app.db._CORE_NOT_ROW_SCOPED``), like
``companion_sessions``. Every ``patient_id`` cascades from ``patients``.

Revision ID: 431501522fb9
Revises: 9fe8c12bc497
Create Date: 2026-12-02
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "431501522fb9"
down_revision: str | Sequence[str] | None = "9fe8c12bc497"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = sa.Uuid(as_uuid=False)
_TS = sa.DateTime(timezone=True)

# Written out rather than imported: a revision keeps the values it shipped with.
_REVOKED_BY = "revoked_by IN ('patient', 'clinician')"


def _patient(*, nullable: bool = False, primary_key: bool = False) -> sa.Column:
    return sa.Column(
        "patient_id",
        _UUID,
        sa.ForeignKey("patients.id", ondelete="CASCADE"),
        nullable=nullable,
        primary_key=primary_key,
    )


def upgrade() -> None:
    op.create_table(
        "portal_passkey_credentials",
        sa.Column("credential_id", sa.String(255), primary_key=True),
        _patient(),
        sa.Column("user_handle", sa.String(64), nullable=False),
        sa.Column("rp_id", sa.String(255), nullable=False),
        sa.Column("public_key", sa.LargeBinary(), nullable=False),
        sa.Column("sign_count", sa.BigInteger(), nullable=False),
        sa.Column("transports", JSONB(), nullable=True),
        sa.Column("aaguid", sa.String(36), nullable=True),
        sa.Column("backup_eligible", sa.Boolean(), nullable=False),
        sa.Column("backup_state", sa.Boolean(), nullable=False),
        sa.Column("enrolled_via", sa.String(16), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("last_used_at", _TS, nullable=True),
        sa.Column("revoked_at", _TS, nullable=True),
        sa.Column("revoked_by", sa.String(16), nullable=True),
        sa.CheckConstraint(
            "enrolled_via IN ('sms', 'in_session', 'passkey')",
            name="ck_portal_passkey_credentials_enrolled_via",
        ),
        sa.CheckConstraint(_REVOKED_BY, name="ck_portal_passkey_credentials_revoked_by"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_portal_passkey_credentials_patient",
        "portal_passkey_credentials",
        ["patient_id"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_portal_passkey_credentials_user_handle",
        "portal_passkey_credentials",
        ["user_handle"],
        if_not_exists=True,
    )
    op.create_table(
        "portal_passkey_challenges",
        sa.Column("challenge_hash", sa.String(64), primary_key=True),
        sa.Column("ceremony", sa.String(16), nullable=False),
        _patient(nullable=True),
        sa.Column("expires_at", _TS, nullable=False),
        sa.Column("consumed_at", _TS, nullable=True),
        sa.CheckConstraint(
            "ceremony IN ('register', 'authenticate')",
            name="ck_portal_passkey_challenges_ceremony",
        ),
        if_not_exists=True,
    )
    op.create_index(
        "ix_portal_passkey_challenges_patient",
        "portal_passkey_challenges",
        ["patient_id"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_portal_passkey_challenges_expires_at",
        "portal_passkey_challenges",
        ["expires_at"],
        if_not_exists=True,
    )
    op.create_table(
        "portal_known_browsers",
        sa.Column("browser_key", _UUID, primary_key=True),
        _patient(),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("browser_family", sa.String(80), nullable=False),
        sa.Column("added_via", sa.String(16), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("last_seen_at", _TS, nullable=False),
        sa.Column("revoked_at", _TS, nullable=True),
        sa.Column("revoked_by", sa.String(16), nullable=True),
        sa.CheckConstraint(
            "added_via IN ('enrollment', 'approval', 'text', 'email', 'in_session')",
            name="ck_portal_known_browsers_added",
        ),
        sa.CheckConstraint(_REVOKED_BY, name="ck_portal_known_browsers_revoked_by"),
        if_not_exists=True,
    )
    op.create_index(
        "ux_portal_known_browsers_token",
        "portal_known_browsers",
        ["patient_id", "token_hash"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_portal_known_browsers_patient",
        "portal_known_browsers",
        ["patient_id"],
        if_not_exists=True,
    )
    op.create_table(
        "portal_sign_in_approvals",
        sa.Column("approval_id", _UUID, primary_key=True),
        _patient(),
        sa.Column(
            "credential_id",
            sa.String(255),
            sa.ForeignKey("portal_passkey_credentials.credential_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("browser_family", sa.String(80), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("completed_via", sa.String(16), nullable=True),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("expires_at", _TS, nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'denied', 'expired', 'completed')",
            name="ck_portal_sign_in_approvals_status",
        ),
        sa.CheckConstraint(
            "completed_via IN ('approval', 'text', 'email')",
            name="ck_portal_sign_in_approvals_completed_via",
        ),
        if_not_exists=True,
    )
    op.create_index(
        "ix_portal_sign_in_approvals_patient",
        "portal_sign_in_approvals",
        ["patient_id"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_portal_sign_in_approvals_credential",
        "portal_sign_in_approvals",
        ["credential_id"],
        if_not_exists=True,
    )
    op.create_table(
        "portal_client_protection",
        _patient(primary_key=True),
        sa.Column("protected", sa.Boolean(), nullable=False),
        sa.Column("set_by", _UUID, nullable=False),
        sa.Column("set_at", _TS, nullable=False),
        if_not_exists=True,
    )
    op.create_table(
        "portal_step_up_texts",
        sa.Column("text_id", _UUID, primary_key=True),
        _patient(),
        sa.Column("purpose", sa.String(16), nullable=False),
        sa.Column("sent_at", _TS, nullable=False),
        sa.CheckConstraint(
            "purpose IN ('enrollment', 'new_browser', 'fallback')",
            name="ck_portal_step_up_texts_purpose",
        ),
        if_not_exists=True,
    )
    op.create_index(
        "ix_portal_step_up_texts_sent_at", "portal_step_up_texts", ["sent_at"], if_not_exists=True
    )
    op.create_index(
        "ix_portal_step_up_texts_patient",
        "portal_step_up_texts",
        ["patient_id", "sent_at"],
        if_not_exists=True,
    )

    op.add_column("companion_sessions", sa.Column("minted_via", sa.String(20)), if_not_exists=True)
    op.add_column(
        "companion_auth_challenges", sa.Column("code_source", sa.String(16)), if_not_exists=True
    )
    op.execute(
        "ALTER TABLE companion_sessions DROP CONSTRAINT IF EXISTS ck_companion_sessions_minted_via"
    )
    op.execute(
        "ALTER TABLE companion_sessions ADD CONSTRAINT ck_companion_sessions_minted_via"
        " CHECK (minted_via IN ('sms', 'in_session', 'passkey_known', 'passkey_approval',"
        " 'passkey_text', 'passkey_email'))"
    )
    op.execute(
        "ALTER TABLE companion_auth_challenges"
        " DROP CONSTRAINT IF EXISTS ck_companion_auth_challenges_code_source"
    )
    op.execute(
        "ALTER TABLE companion_auth_challenges ADD CONSTRAINT"
        " ck_companion_auth_challenges_code_source CHECK (code_source IN ('sms', 'in_session'))"
    )


def downgrade() -> None:
    op.drop_column("companion_auth_challenges", "code_source")
    op.drop_column("companion_sessions", "minted_via")
    for table in (
        "portal_step_up_texts",
        "portal_client_protection",
        "portal_sign_in_approvals",
        "portal_known_browsers",
        "portal_passkey_challenges",
        "portal_passkey_credentials",
    ):
        op.drop_table(table)
