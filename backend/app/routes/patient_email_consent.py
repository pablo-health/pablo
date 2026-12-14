# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The portal's question about email, asked once of a client with an email on file.

* ``GET /api/patient/email-consent``: whether to ask, and the wording to show.
* ``POST /api/patient/email-consent``: the client's answer, against the digest
  of the wording they saw.

The patient id comes off the principal, never the request. "Decide later" is
the client's screen not posting at all: nothing is recorded, so the next
sign-in asks again. Once any answer is on the chart, from staff or the client,
the portal stops asking.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from ..api_errors import ConflictError, NotFoundError
from ..auth.patient_context import PatientContext, get_patient_context, require_stepped_up
from ..auth.route_access import subscription_exempt
from ..db import get_db_session
from ..db.models import PatientRow
from ..intake.documents import fill_practice_values, render_html
from ..models.audit import AuditAction, ResourceType
from ..services.audit_service import AuditService, get_audit_service
from ..services.client_email_consent import (
    EmailConsentAnswer,
    email_consent_wording,
    record_email_consent,
)

# Runtime import: FastAPI resolves these annotations when it builds the route.
from ..services.intake_document_service import IntakeDocumentService
from .intake_documents import get_patient_document_values, get_patient_intake_document_service

router = APIRouter(prefix="/api/patient/email-consent", tags=["patient-email-consent"])

CurrentPatient = Annotated[PatientContext, Depends(get_patient_context)]
Documents = Annotated[IntakeDocumentService, Depends(get_patient_intake_document_service)]
Values = Annotated[dict[str, str], Depends(get_patient_document_values)]

#: A patient does not hold the practice's subscription; their answer should not fail for it.
_SUBSCRIPTION_EXEMPT = Depends(subscription_exempt)


class EmailConsentWordingResponse(BaseModel):
    title: str
    rendered_html: str
    digest: str


class EmailConsentAskResponse(BaseModel):
    """``ask`` is false once an answer is on file or with no email to ask about."""

    ask: bool
    wording: EmailConsentWordingResponse | None = None


class EmailConsentAnswerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["granted", "declined"]
    wording_digest: str = Field(min_length=64, max_length=64)


class EmailConsentAnswerResponse(BaseModel):
    decision: Literal["granted", "declined"]


def _own_chart(patient: PatientContext, *, lock: bool = False) -> PatientRow:
    # Locked to answer, so two tabs answering at once cannot both pass the check.
    row = get_db_session().get(PatientRow, patient.patient_id, with_for_update=lock)
    if row is None or row.deleted_at is not None:
        raise NotFoundError("Record not found")
    return row


def _should_ask(row: PatientRow) -> bool:
    return row.phi_email_consent is None and bool((row.email or "").strip())


@router.get("", response_model=EmailConsentAskResponse, dependencies=[_SUBSCRIPTION_EXEMPT])
def get_email_consent_ask(
    patient: CurrentPatient, documents: Documents, values: Values
) -> EmailConsentAskResponse:
    """Whether the portal asks this client about email, and in what words.

    Not audited: it discloses only the practice's own wording, the same to
    everybody, and whether to show it.
    """
    require_stepped_up(patient)
    if not _should_ask(_own_chart(patient)):
        return EmailConsentAskResponse(ask=False)
    wording = email_consent_wording(documents)
    return EmailConsentAskResponse(
        ask=True,
        wording=EmailConsentWordingResponse(
            title=wording.title,
            rendered_html=render_html(fill_practice_values(wording.body_markdown, values)),
            digest=wording.digest,
        ),
    )


@router.post("", response_model=EmailConsentAnswerResponse, dependencies=[_SUBSCRIPTION_EXEMPT])
def answer_email_consent(
    body: EmailConsentAnswerRequest,
    request: Request,
    patient: CurrentPatient,
    documents: Documents,
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> EmailConsentAnswerResponse:
    """Record the client's answer.

    ``409`` when the wording changed since the page loaded (they answered
    other words), when an answer is already on file (a second tab), or when
    there is no email on file to consent to.
    """
    require_stepped_up(patient)
    if not _should_ask(_own_chart(patient, lock=True)):
        raise ConflictError("Your answer about email is already on file.")
    wording = email_consent_wording(documents)
    if body.wording_digest != wording.digest:
        raise ConflictError("The wording has changed. Read it again before you answer.")

    record_email_consent(
        get_db_session(),
        patient.patient_id,
        EmailConsentAnswer(decision=body.decision, source="portal", wording=wording),
    )
    audit.log_patient_principal_action(
        action=AuditAction.PATIENT_EMAIL_CONSENT_RECORDED,
        request=request,
        patient_id=patient.patient_id,
        resource_type=ResourceType.PATIENT,
        resource_id=patient.patient_id,
        changes={"decision": body.decision, "source": "portal"},
    )
    return EmailConsentAnswerResponse(decision=body.decision)
