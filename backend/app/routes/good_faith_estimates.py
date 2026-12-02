# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Good Faith Estimates on the client record, the practice's drafts, and the client's copy.

Clinician routes follow the superbill's access rule: a client the caller cannot see is 404.
The portal lists issued estimates only; a draft, or another client's estimate, is 404.
Audit payloads and logs carry ids and dates, never a name or an amount.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from ..auth.patient_context import PatientContext, get_patient_context, require_stepped_up
from ..auth.route_access import subscription_exempt
from ..auth.service import TenantContext, get_tenant_context, require_baa_acceptance
from ..claims.assembly import billing_snapshot, client_snapshot
from ..claims.good_faith_estimate import (
    EstimateDocument,
    due_by_at_scheduling,
    due_by_on_request,
    quote,
    render_estimate_pdf,
    valid_diagnosis_code,
)
from ..claims.good_faith_estimate_records import (
    DraftFields,
    EstimateIncompleteError,
    EstimateNotEditableError,
    create_draft,
    get_for_patient,
    issue,
    lines_of,
    list_drafts,
    list_for_patient,
    update_draft,
    void,
)
from ..claims.superbill import ProviderBlock, provider_block
from ..db import get_db_session
from ..db.good_faith_estimate_models import GoodFaithEstimateRow  # noqa: TC001 — read at runtime
from ..models.audit import AuditAction, ResourceType
from ..models.good_faith_estimate import (
    CreateGoodFaithEstimateRequest,
    EstimateIncompleteResponse,
    GoodFaithEstimateListResponse,
    GoodFaithEstimateResponse,
    UpdateGoodFaithEstimateRequest,
)
from ..repositories import (
    get_appointment_repository,
    get_appointment_type_repository,
    get_clinician_profile_repository,
    get_patient_repository,
    get_user_repository,
)
from ..scheduling_engine.services.business_days import local_date
from ..scheduling_engine.services.rate_resolver import resolve_rate_cents
from ..services import AuditService, get_audit_service
from ..services.file_storage import FileStorageProvider, file_storage_from_settings
from ..services.token_encryption import decrypt_tokens
from ..settings import Settings, get_settings
from ..utcnow import utc_now
from ._deps import client_not_found, visible_patient
from .claims import _practice_timezone, get_billing_profile_loader
from .superbills import get_billing_tax_id_loader

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ..models import Patient, User
    from ..repositories.clinician_profile import ClinicianProfileRepository
    from ..repositories.patient import PatientRepository
    from ..repositories.user import UserRepository
    from ..scheduling_engine.repositories.appointment import AppointmentRepository
    from ..scheduling_engine.repositories.appointment_type import AppointmentTypeRepository

router = APIRouter(prefix="/api/patients", tags=["good-faith-estimates"])
practice_router = APIRouter(prefix="/api/good-faith-estimates", tags=["good-faith-estimates"])
patient_router = APIRouter(
    prefix="/api/patient/good-faith-estimates",
    tags=["patient-portal"],
    dependencies=[Depends(subscription_exempt)],
)

_NOT_FOUND = "Estimate not found."
_CATEGORY = "good_faith_estimate"


def get_estimate_storage(settings: Settings = Depends(get_settings)) -> FileStorageProvider:
    return file_storage_from_settings(settings)


def get_estimate_bucket(settings: Settings = Depends(get_settings)) -> str:
    bucket = settings.patient_documents_gcs_bucket
    if not bucket:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Document storage is not set up.")
    return bucket


CurrentUser = Annotated["User", Depends(require_baa_acceptance)]
PatientsRepo = Annotated["PatientRepository", Depends(get_patient_repository)]
AppointmentsRepo = Annotated["AppointmentRepository", Depends(get_appointment_repository)]
AppointmentTypesRepo = Annotated[
    "AppointmentTypeRepository", Depends(get_appointment_type_repository)
]
ClinicianProfilesRepo = Annotated[
    "ClinicianProfileRepository", Depends(get_clinician_profile_repository)
]
UsersRepo = Annotated["UserRepository", Depends(get_user_repository)]
TaxId = Annotated[str | None, Depends(get_billing_tax_id_loader)]
BillingProfile = Annotated["Mapping[str, object]", Depends(get_billing_profile_loader)]
Storage = Annotated[FileStorageProvider, Depends(get_estimate_storage)]
Bucket = Annotated[str, Depends(get_estimate_bucket)]
Tenant = Annotated[TenantContext, Depends(get_tenant_context)]
CurrentPatient = Annotated[PatientContext, Depends(get_patient_context)]


def _estimate(patient_id: str, estimate_id: str) -> GoodFaithEstimateRow:
    row = get_for_patient(get_db_session(), patient_id, estimate_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _NOT_FOUND)
    return row


def _changes(row: GoodFaithEstimateRow) -> dict[str, object]:
    """What an estimate's audit row says: ids and dates only."""
    return {
        "estimate_id": row.id,
        "status": row.status,
        "period_start": row.period_start.isoformat(),
        "period_end": row.period_end.isoformat(),
    }


def _pdf_response(pdf: bytes, row: GoodFaithEstimateRow) -> Response:
    filename = f"good-faith-estimate-{row.period_start.isoformat()}.pdf"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/{patient_id}/good-faith-estimates")
def list_estimates(
    patient_id: str,
    request: Request,
    user: CurrentUser,
    patients: PatientsRepo,
    users: UsersRepo,
    audit: AuditService = Depends(get_audit_service),
) -> GoodFaithEstimateListResponse:
    patient = visible_patient(patients, patient_id, user.id, client_not_found)
    today = local_date(utc_now(), _practice_timezone(users, user.id))
    rows = list_for_patient(get_db_session(), patient_id)
    audit.log(
        AuditAction.GOOD_FAITH_ESTIMATE_VIEWED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        patient=patient,
        changes={"estimate_ids": [r.id for r in rows]},
    )
    return GoodFaithEstimateListResponse(
        data=[GoodFaithEstimateResponse.from_row(r, today) for r in rows]
    )


@router.get("/{patient_id}/good-faith-estimates/{estimate_id}")
def get_estimate(
    patient_id: str,
    estimate_id: str,
    request: Request,
    user: CurrentUser,
    patients: PatientsRepo,
    users: UsersRepo,
    audit: AuditService = Depends(get_audit_service),
) -> GoodFaithEstimateResponse:
    patient = visible_patient(patients, patient_id, user.id, client_not_found)
    today = local_date(utc_now(), _practice_timezone(users, user.id))
    row = _estimate(patient_id, estimate_id)
    audit.log(
        AuditAction.GOOD_FAITH_ESTIMATE_VIEWED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        patient=patient,
        changes=_changes(row),
    )
    return GoodFaithEstimateResponse.from_row(row, today)


@router.post("/{patient_id}/good-faith-estimates", status_code=status.HTTP_201_CREATED)
def create_estimate(
    patient_id: str,
    body: CreateGoodFaithEstimateRequest,
    request: Request,
    user: CurrentUser,
    patients: PatientsRepo,
    users: UsersRepo,
    appointments: AppointmentsRepo,
    appointment_types: AppointmentTypesRepo,
    audit: AuditService = Depends(get_audit_service),
) -> GoodFaithEstimateResponse:
    """A clinician's draft: on a client's request, or for a client the packet did not reach."""
    patient = visible_patient(patients, patient_id, user.id, client_not_found)
    tz = _practice_timezone(users, user.id)
    now = utc_now()
    today = local_date(now, tz)
    booked = [
        a
        for a in appointments.list_by_patient(user.id, patient_id)
        if a.start_at >= now and a.status in ("pending", "confirmed")
    ]
    series = (
        [
            a
            for a in booked
            if booked
            and (a.recurring_appointment_id or a.id)
            == (booked[0].recurring_appointment_id or booked[0].id)
        ]
        if booked
        else []
    )
    first_type = (
        appointment_types.get(series[0].appointment_type_id, user.id)
        if series and series[0].appointment_type_id
        else None
    )
    quoted = quote(series, first_type, resolve_rate_cents(patient.rate_cents, first_type), tz)
    lines = (
        [m.to_line() for m in body.line_items]
        if body.line_items
        else ([quoted.line] if quoted else [])
    )
    start = body.period_start or (quoted.period_start if quoted else None)
    end = body.period_end or (quoted.period_end if quoted else start)
    if start is None or end is None or not lines:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Add the services and the dates they cover; this client has nothing booked.",
        )
    fields = DraftFields(
        patient_id=patient_id,
        trigger="requested" if body.requested else "scheduled",
        period_start=start,
        period_end=end,
        lines=lines,
        due_by=due_by_on_request(today)
        if body.requested
        else (due_by_at_scheduling(today, start) if quoted else None),
        requested_at=now if body.requested else None,
        scheduled_at=None if body.requested else now,
        appointment_id=quoted.appointment_id if quoted else None,
        appointment_type_id=quoted.appointment_type_id if quoted else None,
        created_by=user.id,
    )
    session = get_db_session()
    try:
        estimate_id = create_draft(session, fields, now)
    except Exception as exc:
        if "ck_good_faith_estimates_period" in str(exc):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "A period of care runs at most 12 months."
            ) from exc
        raise
    row = _estimate(patient_id, str(estimate_id))
    audit.log(
        AuditAction.GOOD_FAITH_ESTIMATE_DRAFTED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        patient=patient,
        changes=_changes(row),
    )
    return GoodFaithEstimateResponse.from_row(row, today)


@router.patch("/{patient_id}/good-faith-estimates/{estimate_id}")
def edit_estimate(
    patient_id: str,
    estimate_id: str,
    body: UpdateGoodFaithEstimateRequest,
    request: Request,
    user: CurrentUser,
    patients: PatientsRepo,
    users: UsersRepo,
    audit: AuditService = Depends(get_audit_service),
) -> GoodFaithEstimateResponse:
    patient = visible_patient(patients, patient_id, user.id, client_not_found)
    row = _estimate(patient_id, estimate_id)
    codes = (
        [c.strip().upper() for c in body.diagnosis_codes]
        if body.diagnosis_codes is not None
        else None
    )
    if codes is not None and not all(valid_diagnosis_code(c) for c in codes):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Use ICD-10 codes, like F41.1.")
    try:
        update_draft(
            row,
            lines=[m.to_line() for m in body.line_items] if body.line_items else None,
            diagnosis_codes=codes,
            period_start=body.period_start,
            period_end=body.period_end,
            now=utc_now(),
        )
    except EstimateNotEditableError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "Only a draft can be changed.") from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    audit.log(
        AuditAction.GOOD_FAITH_ESTIMATE_DRAFTED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        patient=patient,
        changes=_changes(row),
    )
    today = local_date(utc_now(), _practice_timezone(users, user.id))
    return GoodFaithEstimateResponse.from_row(row, today)


@router.post(
    "/{patient_id}/good-faith-estimates/{estimate_id}/issue",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}}},
        422: {"model": EstimateIncompleteResponse},
    },
)
def issue_estimate(
    patient_id: str,
    estimate_id: str,
    request: Request,
    user: CurrentUser,
    patients: PatientsRepo,
    clinician_profiles: ClinicianProfilesRepo,
    tax_id: TaxId,
    billing_profile: BillingProfile,
    storage: Storage,
    bucket: Bucket,
    tenant: Tenant,
    audit: AuditService = Depends(get_audit_service),
) -> Response:
    """Issue a draft: the PDF is rendered, stored on the client record and returned."""
    patient = visible_patient(patients, patient_id, user.id, client_not_found)
    row = _estimate(patient_id, estimate_id)
    block = provider_block(
        billing_snapshot(billing_profile, clinician_profiles.get(user.id), user),
        tax_id,
        clinician_profiles.get,
    )
    now = utc_now()

    def store(frozen: GoodFaithEstimateRow) -> tuple[bytes, str]:
        pdf = render_estimate_pdf(_document(frozen, patient, block))
        key = f"{tenant.practice_schema or 'default'}/{_CATEGORY}/{frozen.id}.pdf"
        storage.upload_bytes(
            bucket=bucket, object_name=key, data=pdf, content_type="application/pdf"
        )
        return pdf, key

    try:
        pdf = issue(
            get_db_session(),
            row,
            provider=provider_snapshot(block),
            tax_id=tax_id,
            issued_by=user.id,
            delivered_via="clinician",
            signature_id=None,
            store_pdf=store,
            now=now,
        )
    except EstimateNotEditableError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "Only a draft can be issued.") from exc
    except EstimateIncompleteError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            EstimateIncompleteResponse(message=str(exc), missing=exc.missing).model_dump(),
        ) from exc
    audit.log(
        AuditAction.GOOD_FAITH_ESTIMATE_ISSUED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        patient=patient,
        changes=_changes(row),
    )
    return _pdf_response(pdf, row)


@router.post("/{patient_id}/good-faith-estimates/{estimate_id}/void")
def void_estimate(
    patient_id: str,
    estimate_id: str,
    request: Request,
    user: CurrentUser,
    patients: PatientsRepo,
    audit: AuditService = Depends(get_audit_service),
) -> GoodFaithEstimateResponse:
    patient = visible_patient(patients, patient_id, user.id, client_not_found)
    row = _estimate(patient_id, estimate_id)
    try:
        void(row, utc_now())
    except EstimateNotEditableError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "This estimate is already closed.") from exc
    audit.log(
        AuditAction.GOOD_FAITH_ESTIMATE_VOIDED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        patient=patient,
        changes=_changes(row),
    )
    return GoodFaithEstimateResponse.from_row(row)


@router.get(
    "/{patient_id}/good-faith-estimates/{estimate_id}/pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def download_estimate(
    patient_id: str,
    estimate_id: str,
    request: Request,
    user: CurrentUser,
    patients: PatientsRepo,
    storage: Storage,
    bucket: Bucket,
    audit: AuditService = Depends(get_audit_service),
) -> Response:
    patient = visible_patient(patients, patient_id, user.id, client_not_found)
    row = _estimate(patient_id, estimate_id)
    if row.pdf_key is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This estimate has not been issued.")
    pdf = storage.download_bytes(bucket=bucket, object_name=row.pdf_key)
    audit.log(
        AuditAction.GOOD_FAITH_ESTIMATE_DOWNLOADED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        patient=patient,
        changes=_changes(row),
    )
    return _pdf_response(pdf, row)


@practice_router.get("/drafts")
def practice_drafts(
    request: Request,
    user: CurrentUser,
    users: UsersRepo,
    audit: AuditService = Depends(get_audit_service),
) -> GoodFaithEstimateListResponse:
    """Every draft this clinician's clients have, with its due-by date and whether it is late."""
    today = local_date(utc_now(), _practice_timezone(users, user.id))
    rows = list_drafts(get_db_session())
    audit.log(
        AuditAction.GOOD_FAITH_ESTIMATE_VIEWED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id="good_faith_estimate_drafts",
        changes={
            "estimate_ids": [r.id for r in rows],
            "patient_ids": sorted({r.patient_id for r in rows}),
        },
    )
    return GoodFaithEstimateListResponse(
        data=[GoodFaithEstimateResponse.from_row(r, today) for r in rows]
    )


# ---------------------------------------------------------------------------
# The client's copy
# ---------------------------------------------------------------------------


def _issued_for(patient: PatientContext, estimate_id: str) -> GoodFaithEstimateRow:
    row = get_for_patient(get_db_session(), patient.patient_id, estimate_id)
    if row is None or row.status != "issued" or row.pdf_key is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _NOT_FOUND)
    return row


@patient_router.get("")
def list_my_estimates(
    request: Request,
    patient: CurrentPatient,
    audit: AuditService = Depends(get_audit_service),
) -> GoodFaithEstimateListResponse:
    rows = [
        r for r in list_for_patient(get_db_session(), patient.patient_id) if r.status == "issued"
    ]
    audit.log_patient_principal_action(
        action=AuditAction.GOOD_FAITH_ESTIMATE_VIEWED,
        request=request,
        patient_id=patient.patient_id,
        resource_type=ResourceType.PATIENT,
        resource_id=patient.patient_id,
        session_id=patient.session_id,
        changes={"estimate_ids": [r.id for r in rows]},
    )
    return GoodFaithEstimateListResponse(data=[GoodFaithEstimateResponse.from_row(r) for r in rows])


@patient_router.get(
    "/{estimate_id}/pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def download_my_estimate(
    estimate_id: str,
    request: Request,
    patient: CurrentPatient,
    storage: Storage,
    bucket: Bucket,
    audit: AuditService = Depends(get_audit_service),
) -> Response:
    require_stepped_up(patient)
    row = _issued_for(patient, estimate_id)
    pdf = storage.download_bytes(bucket=bucket, object_name=str(row.pdf_key))
    audit.log_patient_principal_action(
        action=AuditAction.PATIENT_DOCUMENT_DOWNLOADED,
        request=request,
        patient_id=patient.patient_id,
        resource_type=ResourceType.PATIENT,
        resource_id=patient.patient_id,
        session_id=patient.session_id,
        changes={"kind": _CATEGORY, "estimate_id": row.id},
    )
    return _pdf_response(pdf, row)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def provider_snapshot(block: ProviderBlock) -> dict[str, object]:
    """The provider as stored on the estimate: everything but the TIN, plus a name and NPI."""
    snapshot: dict[str, object] = {k: v for k, v in asdict(block).items() if k != "tax_id"}
    snapshot["name"] = block.practice_name or block.clinician_name
    snapshot["npi"] = block.practice_npi or block.clinician_npi
    return snapshot


def _document(
    row: GoodFaithEstimateRow, patient: Patient, block: ProviderBlock | None = None
) -> EstimateDocument:
    if block is None:
        stored = dict(row.provider or {})
        tax_id = (
            decrypt_tokens(row.tax_id_encrypted).get("tax_id") if row.tax_id_encrypted else None
        )
        block = ProviderBlock(
            **{k: stored.get(k) for k in ProviderBlock.__dataclass_fields__ if k != "tax_id"},  # type: ignore[arg-type]
            tax_id=tax_id,
        )
    issued = row.issued_at or utc_now()
    return EstimateDocument(
        provider=block,
        patient=client_snapshot(patient),
        lines=tuple(lines_of(row)),
        diagnosis_codes=tuple(row.diagnosis_codes),
        period_start=row.period_start,
        period_end=row.period_end,
        issued_on=issued.date(),
    )
