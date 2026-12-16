# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The Good Faith Estimate page in the client's intake packet: reading it and signing it.

The page exists only on a ``good_faith_estimate`` item, and only when the client pays for
themselves and the estimate can be priced; otherwise it is 404 and the deadline job drafts
one for the clinician. Audit payloads carry ids only.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from ..api_errors import ConflictError, NotFoundError
from ..auth.patient_context import PatientContext, get_patient_context, require_stepped_up
from ..auth.route_access import subscription_exempt
from ..claims.good_faith_estimate import provider_snapshot
from ..claims.good_faith_estimate_packet import (
    PacketEstimate,
    estimate_for_signature,
    issue_packet_estimate,
    packet_estimate,
)
from ..db import get_db_session
from ..models.audit import AuditAction, ResourceType
from ..models.good_faith_estimate import (
    EstimateLineModel,
    GoodFaithEstimateResponse,
    PacketEstimateResponse,
    PacketEstimateSignedResponse,
    SignPacketEstimateRequest,
)
from ..repositories import get_user_repository
from ..request_context import extract_request_context
from ..services.audit_service import AuditService, get_audit_service
from ..services.file_storage import FileStorageProvider
from ..services.patient_intake_assignment_service import (
    IntakeAssignmentService,
)
from ..services.patient_intake_signature_service import (
    IntakeSignatureService,
    SigningRequest,
)
from ..utcnow import utc_now
from .claims import _practice_timezone
from .good_faith_estimates import get_estimate_bucket, get_estimate_storage
from .intake_signing_errors import SIGNING_REFUSALS, signing_refused
from .patient_intake_assignments import (
    _own_assignment,
    get_patient_intake_assignment_service,
    get_patient_intake_signature_service,
)

if TYPE_CHECKING:
    from ..repositories.row import Row
    from ..repositories.user import UserRepository

router = APIRouter(
    prefix="/api/patient/intake",
    tags=["patient-intake"],
    dependencies=[Depends(subscription_exempt)],
)

CurrentPatient = Annotated[PatientContext, Depends(get_patient_context)]
PatientAssignments = Annotated[
    IntakeAssignmentService, Depends(get_patient_intake_assignment_service)
]
PatientSignatures = Annotated[IntakeSignatureService, Depends(get_patient_intake_signature_service)]
UsersRepo = Annotated["UserRepository", Depends(get_user_repository)]
Storage = Annotated[FileStorageProvider, Depends(get_estimate_storage)]
Bucket = Annotated[str, Depends(get_estimate_bucket)]

_NO_ESTIMATE = "There is no estimate to sign here."


def _estimate_item(service: IntakeAssignmentService, assignment: Row, item_id: str) -> None:
    """404 unless ``item_id`` is an estimate page on this form."""
    item = service.item(str(assignment["version_id"]), item_id)
    if item is None or item["item_type"] != "good_faith_estimate":
        raise NotFoundError(_NO_ESTIMATE, {"item_id": item_id})


def _current_estimate(patient: PatientContext, users: UserRepository) -> PacketEstimate | None:
    return packet_estimate(
        get_db_session(),
        patient.patient_id,
        users=users,
        tz_for=lambda user_id: _practice_timezone(users, user_id),
        now=utc_now(),
    )


def _view(item_id: str, estimate: PacketEstimate) -> PacketEstimateResponse:
    return PacketEstimateResponse(
        item_id=item_id,
        client_name=estimate.client_name,
        client_date_of_birth=estimate.client.date_of_birth,
        period_start=estimate.period_start,
        period_end=estimate.period_end,
        line_items=[EstimateLineModel.model_validate(line.as_json()) for line in estimate.lines],
        total_cents=estimate.total_cents,
        provider={
            k: None if v is None else str(v) for k, v in provider_snapshot(estimate.block).items()
        },
        content_digest=estimate.digest,
    )


@router.get("/assignments/{assignment_id}/items/{item_id}/estimate")
def get_my_packet_estimate(
    assignment_id: str,
    item_id: str,
    request: Request,
    patient: CurrentPatient,
    service: PatientAssignments,
    users: UsersRepo,
    audit: AuditService = Depends(get_audit_service),
) -> PacketEstimateResponse:
    """The estimate page, regenerated now; 404 when no estimate applies."""
    require_stepped_up(patient)
    assignment = _own_assignment(service, assignment_id, patient.patient_id)
    _estimate_item(service, assignment, item_id)
    estimate = _current_estimate(patient, users)
    if estimate is None:
        raise NotFoundError(_NO_ESTIMATE, {"item_id": item_id})
    audit.log_patient_principal_action(
        action=AuditAction.GOOD_FAITH_ESTIMATE_VIEWED,
        request=request,
        patient_id=patient.patient_id,
        resource_type=ResourceType.PATIENT_INTAKE_ASSIGNMENT,
        resource_id=assignment_id,
        session_id=patient.session_id,
        changes={"item_id": item_id, "content_digest": estimate.digest},
    )
    return _view(item_id, estimate)


@router.post(
    "/assignments/{assignment_id}/items/{item_id}/estimate/signature",
    status_code=status.HTTP_201_CREATED,
)
def sign_my_packet_estimate(
    assignment_id: str,
    item_id: str,
    body: SignPacketEstimateRequest,
    request: Request,
    response: Response,
    patient: CurrentPatient,
    service: PatientAssignments,
    signatures: PatientSignatures,
    users: UsersRepo,
    storage: Storage,
    bucket: Bucket,
    audit: AuditService = Depends(get_audit_service),
) -> PacketEstimateSignedResponse:
    """Sign the estimate shown, and issue it to the client with its PDF.

    A retry returns the estimate the first signing issued (200). A fee or booking that changed
    since the page was read is 409 and stores nothing.
    """
    require_stepped_up(patient)
    assignment = _own_assignment(service, assignment_id, patient.patient_id)
    _estimate_item(service, assignment, item_id)
    session = get_db_session()

    signed = signatures.live_for_item(assignment, patient.patient_id, item_id)
    if signed is not None:
        issued = estimate_for_signature(session, str(signed["id"]))
        if issued is None:
            raise ConflictError("This has already been signed.", {"item_id": item_id})
        response.status_code = status.HTTP_200_OK
        return PacketEstimateSignedResponse(
            signature_id=str(signed["id"]), estimate=GoodFaithEstimateResponse.from_row(issued)
        )

    estimate = _current_estimate(patient, users)
    if estimate is None:
        raise NotFoundError(_NO_ESTIMATE, {"item_id": item_id})
    if estimate.digest != body.content_digest:
        raise ConflictError(
            "This estimate has changed since you opened it. Read the new one and sign it.",
            {"item_id": item_id},
        )

    ip_address, user_agent = extract_request_context(request)
    try:
        signature = signatures.sign_estimate(
            SigningRequest(
                assignment=assignment,
                patient_id=patient.patient_id,
                item_id=item_id,
                signer_role=body.signer_role,
                typed_name=body.typed_name,
                affirmed=body.affirm,
                auth_strength=patient.auth_strength.value,
                session_id=patient.session_id,
                ip=ip_address,
                user_agent=user_agent,
            ),
            estimate.digest,
        )
    except SIGNING_REFUSALS as exc:
        raise signing_refused(exc, assignment_id, item_id) from exc

    def upload(estimate_id: str, pdf: bytes) -> str:
        key = f"{patient.practice_schema}/good_faith_estimate/{estimate_id}.pdf"
        storage.upload_bytes(
            bucket=bucket, object_name=key, data=pdf, content_type="application/pdf"
        )
        return key

    row = issue_packet_estimate(
        session, estimate, signature_id=str(signature["id"]), upload=upload, now=utc_now()
    )
    audit.log_patient_principal_action(
        action=AuditAction.GOOD_FAITH_ESTIMATE_ISSUED,
        request=request,
        patient_id=patient.patient_id,
        resource_type=ResourceType.PATIENT_INTAKE_ASSIGNMENT,
        resource_id=assignment_id,
        session_id=patient.session_id,
        changes={"estimate_id": row.id, "signature_id": str(signature["id"]), "item_id": item_id},
    )
    return PacketEstimateSignedResponse(
        signature_id=str(signature["id"]), estimate=GoodFaithEstimateResponse.from_row(row)
    )
