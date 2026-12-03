# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Portal client passkeys: credentials, ceremonies, known browsers, approvals.

Design: ``docs/design/portal-client-passkeys.md``. Per-practice tables, not
row-scoped for the same reason as ``companion_sessions``: sign-in runs before
any principal exists, so the tenant schema is the boundary. No column holds a
token, an assertion, an email, a phone number or a code; only hashes and
public keys. Imported by ``app.db.models`` so the tables are on ``Base``.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 — SQLAlchemy reads Mapped[...] at runtime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ..portal.passkey_store import (
    APPROVAL_STATUSES,
    BROWSER_ADDED_VIA,
    CEREMONIES,
    ENROLLED_VIA,
    REVOKED_BY,
    SECOND_STEPS,
    STEP_UP_PURPOSES,
)
from .models import Base, _sql_in


def _patient_fk() -> ForeignKey:
    return ForeignKey("patients.id", ondelete="CASCADE")


class PortalPasskeyCredentialRow(Base):
    """A client's passkey. ``user_handle`` is per client, shared by their passkeys."""

    __tablename__ = "portal_passkey_credentials"
    __table_args__ = (
        CheckConstraint(
            _sql_in("enrolled_via", ENROLLED_VIA), name="ck_portal_passkey_credentials_enrolled_via"
        ),
        CheckConstraint(
            _sql_in("revoked_by", REVOKED_BY), name="ck_portal_passkey_credentials_revoked_by"
        ),
        Index("ix_portal_passkey_credentials_patient", "patient_id"),
        Index("ix_portal_passkey_credentials_user_handle", "user_handle"),
    )

    credential_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    patient_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), _patient_fk(), nullable=False)
    user_handle: Mapped[str] = mapped_column(String(64), nullable=False)
    rp_id: Mapped[str] = mapped_column(String(255), nullable=False)
    public_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    sign_count: Mapped[int] = mapped_column(BigInteger, nullable=False)
    transports: Mapped[list | None] = mapped_column(JSONB)
    aaguid: Mapped[str | None] = mapped_column(String(36))
    backup_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    backup_state: Mapped[bool] = mapped_column(Boolean, nullable=False)
    enrolled_via: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[str | None] = mapped_column(String(16))


class PortalPasskeyChallengeRow(Base):
    """A single-use ceremony challenge, stored as its SHA-256 only."""

    __tablename__ = "portal_passkey_challenges"
    __table_args__ = (
        CheckConstraint(
            _sql_in("ceremony", CEREMONIES), name="ck_portal_passkey_challenges_ceremony"
        ),
        # The patient cascade and the sweep of expired challenges go by these.
        Index("ix_portal_passkey_challenges_patient", "patient_id"),
        Index("ix_portal_passkey_challenges_expires_at", "expires_at"),
    )

    challenge_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    ceremony: Mapped[str] = mapped_column(String(16), nullable=False)
    # Null for a usernameless sign-in: the credential names the client at finish.
    patient_id: Mapped[str | None] = mapped_column(Uuid(as_uuid=False), _patient_fk())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PortalKnownBrowserRow(Base):
    """One browser a client has signed in on, by the SHA-256 of its cookie.

    One browser can be known for two clients, so the token hash is unique per
    client rather than across the table. Only a live row holds it: a revoked
    browser that signs in again with the cookie it kept gets a new row.
    """

    __tablename__ = "portal_known_browsers"
    __table_args__ = (
        CheckConstraint(
            _sql_in("added_via", BROWSER_ADDED_VIA), name="ck_portal_known_browsers_added"
        ),
        CheckConstraint(
            _sql_in("revoked_by", REVOKED_BY), name="ck_portal_known_browsers_revoked_by"
        ),
        Index(
            "ux_portal_known_browsers_token",
            "patient_id",
            "token_hash",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
        # Not unique, so the patient cascade and the devices list use this one.
        Index("ix_portal_known_browsers_patient", "patient_id"),
    )

    browser_key: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    patient_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), _patient_fk(), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    browser_family: Mapped[str] = mapped_column(String(80), nullable=False)
    added_via: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[str | None] = mapped_column(String(16))


class PortalSignInApprovalRow(Base):
    """A passkey sign-in from a new browser, waiting on its second step."""

    __tablename__ = "portal_sign_in_approvals"
    __table_args__ = (
        CheckConstraint(
            _sql_in("status", APPROVAL_STATUSES), name="ck_portal_sign_in_approvals_status"
        ),
        CheckConstraint(
            _sql_in("completed_via", SECOND_STEPS), name="ck_portal_sign_in_approvals_completed_via"
        ),
        Index("ix_portal_sign_in_approvals_patient", "patient_id"),
        # The credential cascade goes by this.
        Index("ix_portal_sign_in_approvals_credential", "credential_id"),
    )

    approval_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    patient_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), _patient_fk(), nullable=False)
    credential_id: Mapped[str] = mapped_column(
        String(255),
        ForeignKey("portal_passkey_credentials.credential_id", ondelete="CASCADE"),
        nullable=False,
    )
    browser_family: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    completed_via: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PortalClientProtectionRow(Base):
    """Protected mode for one client, as the clinician last set it."""

    __tablename__ = "portal_client_protection"

    patient_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), _patient_fk(), primary_key=True)
    protected: Mapped[bool] = mapped_column(Boolean, nullable=False)
    set_by: Mapped[str] = mapped_column(Uuid(as_uuid=False), nullable=False)
    set_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PortalStepUpTextRow(Base):
    """One sign-in text, counted against the caps. No number, code or message."""

    __tablename__ = "portal_step_up_texts"
    __table_args__ = (
        CheckConstraint(
            _sql_in("purpose", STEP_UP_PURPOSES), name="ck_portal_step_up_texts_purpose"
        ),
        Index("ix_portal_step_up_texts_sent_at", "sent_at"),
        Index("ix_portal_step_up_texts_patient", "patient_id", "sent_at"),
    )

    text_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    patient_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), _patient_fk(), nullable=False)
    purpose: Mapped[str] = mapped_column(String(16), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
