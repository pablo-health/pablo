# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Recording a client's answer about receiving their health information by email.

:func:`record_email_consent` is the one writer. It appends the answer to
``client_email_consent_events`` and keeps the ``phi_email_consent`` columns on
``patients``, which every reader of the answer reads, in step with it. The
caller checks who may act and writes the audit row; the table's row policy
enforces access again underneath.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from ..db.client_email_consent_models import ClientEmailConsentEventRow
from ..db.models import PatientRow
from ..intake.documents import content_digest
from ..intake.starters import EMAIL_CONSENT
from ..utcnow import utc_now

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from .intake_document_service import IntakeDocumentService

EmailConsentDecision = Literal["granted", "declined"]
EmailConsentSource = Literal["staff", "portal", "intake_form"]

#: What ``phi_email_consent_by`` says when the client answered for themselves.
CLIENT_RECORDED_BY = "client"


class NoEmailOnFileError(ValueError):
    """A grant for a client with no email address: there is nothing to consent to."""


@dataclass(frozen=True)
class EmailConsentWording:
    """The text a client is asked to answer, and the digest that identifies it.

    ``document_version_id`` is the practice's published document version, or
    ``None`` when the practice has none and the built-in text is shown.
    """

    title: str
    body_markdown: str
    digest: str
    document_version_id: str | None


@dataclass(frozen=True)
class EmailConsentAnswer:
    """One answer to record: what was decided, by whom, against which wording.

    A staff entry names the staff member; an intake-form entry names its
    submission.
    """

    decision: EmailConsentDecision
    source: EmailConsentSource
    wording: EmailConsentWording
    recorded_by_user_id: str | None = None
    intake_submission_id: str | None = None


def email_consent_wording(documents: IntakeDocumentService) -> EmailConsentWording:
    """The practice's published email wording, else the built-in text."""
    published = documents.published_titled(EMAIL_CONSENT.title)
    if published is not None:
        return EmailConsentWording(
            title=str(published["title"]),
            body_markdown=str(published["body_markdown"]),
            digest=str(published["digest"]),
            document_version_id=str(published["id"]),
        )
    body = EMAIL_CONSENT.body_markdown or ""
    return EmailConsentWording(
        title=EMAIL_CONSENT.title,
        body_markdown=body,
        digest=content_digest(body),
        document_version_id=None,
    )


def record_email_consent(
    session: Session, patient_id: str, answer: EmailConsentAnswer
) -> ClientEmailConsentEventRow:
    """Append *answer* to the client's record and set the chart's current answer.

    Raises :class:`LookupError` when the client is not on a live chart this
    session can see, and :class:`NoEmailOnFileError` for a grant when the chart
    has no email address. A staff entry without a staff member, or an
    intake-form entry without its submission, is a programming error.
    """
    if answer.source == "staff" and not answer.recorded_by_user_id:
        raise ValueError("A staff entry must name who recorded it.")
    if (answer.source == "intake_form") != (answer.intake_submission_id is not None):
        raise ValueError("An intake-form entry, and only one, names its submission.")

    patient = session.get(PatientRow, patient_id)
    if patient is None or patient.deleted_at is not None:
        raise LookupError(patient_id)
    if answer.decision == "granted" and not (patient.email or "").strip():
        raise NoEmailOnFileError(patient_id)

    now = utc_now()
    wording = answer.wording
    event = ClientEmailConsentEventRow(
        id=str(uuid.uuid4()),
        patient_id=patient_id,
        decision=answer.decision,
        source=answer.source,
        wording_document_version_id=wording.document_version_id,
        wording_digest=wording.digest,
        recorded_at=now,
        recorded_by_user_id=answer.recorded_by_user_id,
        intake_submission_id=answer.intake_submission_id,
    )
    session.add(event)
    patient.phi_email_consent = answer.decision == "granted"
    patient.phi_email_consent_at = now
    patient.phi_email_consent_doc = (
        f"intake_document:{wording.document_version_id}"
        if wording.document_version_id
        else f"sha256:{wording.digest}"
    )
    patient.phi_email_consent_by = (
        answer.recorded_by_user_id if answer.source == "staff" else CLIENT_RECORDED_BY
    )
    patient.phi_email_consent_source = answer.source
    session.flush()
    return event
