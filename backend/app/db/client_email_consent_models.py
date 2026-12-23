# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Each answer a client gave about receiving their health information by email.

Imported by ``app.db.models`` so the table is on ``Base``. Written only through
:mod:`app.services.client_email_consent`, which keeps the ``phi_email_consent``
columns on ``patients`` in step with the latest row.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 — SQLAlchemy reads Mapped[...] at runtime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


class ClientEmailConsentEventRow(Base):
    """One answer, appended and never changed, with the wording it answered.

    ``wording_digest`` is the sha256 of the exact text the client was shown;
    ``wording_document_version_id`` is the practice's published document
    version when the text came from one, NULL when it was the built-in text.
    ``recorded_by_user_id`` is the staff member for a staff entry.

    Clinician side through ``has_patient_access``; the patient principal reads
    its own rows and may insert only its own, and only ``source = 'portal'``.
    """

    __tablename__ = "client_email_consent_events"

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    patient_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("patients.id", ondelete="CASCADE"), nullable=False
    )
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    wording_document_version_id: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    wording_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_by_user_id: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    intake_submission_id: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))

    __table_args__ = (
        CheckConstraint(
            "decision IN ('granted', 'declined')",
            name="ck_client_email_consent_events_decision",
        ),
        CheckConstraint(
            "source IN ('staff', 'portal', 'intake_form')",
            name="ck_client_email_consent_events_source",
        ),
        CheckConstraint(
            "source <> 'staff' OR recorded_by_user_id IS NOT NULL",
            name="ck_client_email_consent_events_recorded_by",
        ),
        Index("ix_client_email_consent_events_patient_recorded", "patient_id", "recorded_at"),
    )
