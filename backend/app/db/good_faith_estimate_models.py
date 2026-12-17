# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Good Faith Estimates: the written estimate a self-pay client is owed.

One row per estimate, drafted or issued. An issued row is frozen: its lines,
provider snapshot and PDF are what the client was given. Imported by
``app.db.models`` so the table is on ``Base``.
"""

from __future__ import annotations

from datetime import date, datetime  # noqa: TC003 — SQLAlchemy reads Mapped[...] at runtime

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, _sql_in_list

STATUSES = ("draft", "issued", "superseded", "void")
TRIGGERS = ("packet", "scheduled", "requested", "reissue")
DELIVERIES = ("packet_signature", "clinician", "portal")
REISSUE_REASONS = (
    "services_changed",
    "frequency_changed",
    "fee_changed",
    "period_ending",
    "client_request",
)


class GoodFaithEstimateRow(Base):
    """One estimate. ``draft_key`` makes the deadline job's draft once per service and fee."""

    __tablename__ = "good_faith_estimates"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({_sql_in_list(STATUSES)})", name="ck_good_faith_estimates_status"
        ),
        CheckConstraint(
            f"trigger IN ({_sql_in_list(TRIGGERS)})", name="ck_good_faith_estimates_trigger"
        ),
        CheckConstraint(
            f"delivered_via IS NULL OR delivered_via IN ({_sql_in_list(DELIVERIES)})",
            name="ck_good_faith_estimates_delivered_via",
        ),
        CheckConstraint(
            f"reissue_reason IS NULL OR reissue_reason IN ({_sql_in_list(REISSUE_REASONS)})",
            name="ck_good_faith_estimates_reissue_reason",
        ),
        CheckConstraint(
            "period_end >= period_start AND period_end < period_start + 366",
            name="ck_good_faith_estimates_period",
        ),
        # One signature delivers at most one estimate: a retried packet signing makes no second.
        UniqueConstraint("signature_id", name="uq_good_faith_estimates_signature_id"),
        Index(
            "uq_good_faith_estimates_draft_key",
            "draft_key",
            unique=True,
            postgresql_where=text("draft_key IS NOT NULL"),
        ),
        # At most one re-issue waits for the clinician per client.
        Index(
            "uq_good_faith_estimates_pending_reissue",
            "patient_id",
            unique=True,
            postgresql_where=text("trigger = 'reissue' AND status = 'draft'"),
        ),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    patient_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("patients.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    trigger: Mapped[str] = mapped_column(String(20), nullable=False)
    delivered_via: Mapped[str | None] = mapped_column(String(20))
    signature_id: Mapped[str | None] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("patient_intake_signatures.id", ondelete="SET NULL"),
    )
    appointment_id: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    appointment_type_id: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    draft_key: Mapped[str | None] = mapped_column(String(200))
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    due_by: Mapped[date | None] = mapped_column(Date)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    line_items: Mapped[list] = mapped_column(JSONB, nullable=False)
    diagnosis_codes: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    # Name, NPI and location; the TIN rides encrypted beside it, as the billing profile keeps it.
    provider: Mapped[dict | None] = mapped_column(JSONB)
    tax_id_encrypted: Mapped[str | None] = mapped_column(Text)
    total_cents: Mapped[int | None] = mapped_column(Integer)
    # sha256 of what a packet signer was shown; equals the signature's ``document_digest``.
    content_digest: Mapped[str | None] = mapped_column(String(64))
    issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    issued_by: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    pdf_key: Mapped[str | None] = mapped_column(Text)
    supersedes_id: Mapped[str | None] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("good_faith_estimates.id", ondelete="SET NULL")
    )
    created_by: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    reissue_reason: Mapped[str | None] = mapped_column(String(30))
    # A re-issue draft follows the schedule and fee until the clinician first edits it.
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # On an issued estimate: the series and fees it was last checked against, so a
    # change from them opens a re-issue once. Not part of what the client was given.
    schedule_basis: Mapped[dict | None] = mapped_column(JSONB)
    renewal_opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
