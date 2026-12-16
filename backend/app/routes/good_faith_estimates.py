# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Good Faith Estimates on the client record, the practice's drafts, and the client's copy.

Clinician routes follow the superbill's access rule: a client the caller cannot see is 404.
The portal lists issued estimates only; a draft, or another client's estimate, is 404. A
client's acknowledgement or request is written over a session armed as their clinician,
because a client only reads this table.
Audit payloads and logs carry ids and dates, never a name or an amount.
"""

from __future__ import annotations

from dataclasses import asdict
from operator import attrgetter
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
    render_estimate_pdf,
    twelve_months_from,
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
    next_booking_quote,
    update_draft,
    void,
)
from ..claims.good_faith_estimate_upkeep import (
    billed_cents,
    record_basis,
    refresh_draft,
    request_reissue,
)
from ..claims.superbill import ProviderBlock, provider_block
from ..db import get_db_session
from ..db.good_faith_estimate_models import GoodFaithEstimateRow
from ..db.models import AppointmentRow
from ..models.audit import AuditAction, ResourceType
from ..models.good_faith_estimate import (
    CreateGoodFaithEstimateRequest,
    EstimateIncompleteResponse,
    GoodFaithEstimateListResponse,
    GoodFaithEstimateResponse,
    UpdateGoodFaithEstimateRequest,
)
from ..permissions.clinician_roles import ClinicianAction, for_client, only_rate_visible
from ..portal.clinicians import primary_clinician_id
from ..portal.portal_settings import portal_enabled_for_schema
from ..repositories import (
    get_clinician_profile_repository,
    get_patient_repository,
    get_user_repository,
)
from ..repositories.postgres.user import PostgresUserRepository
from ..scheduling_engine.services.business_days import local_date
from ..services import AuditService, get_audit_service
from ..services.file_storage import FileStorageProvider, file_storage_from_settings
from ..settings import Settings, get_settings
from ..utcnow import utc_now
from ._deps import client_not_found, visible_patient
from .claims import _practice_timezone, get_billing_profile_loader
from .patient_booking import clinician_session
from .superbills import get_billing_tax_id_loader

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime, tzinfo

    from sqlalchemy.orm import Session

    from ..models import Patient, User
    from ..repositories.clinician_profile import ClinicianProfileRepository
    from ..repositories.patient import PatientRepository
    from ..repositories.user import UserRepository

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
AppSettings = Annotated[Settings, Depends(get_settings)]


def _estimate(patient_id: str, estimate_id: str) -> GoodFaithEstimateRow:
    row = get_for_patient(get_db_session(), patient_id, estimate_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _NOT_FOUND)
    return row


def _as_read(
    session: Session, row: GoodFaithEstimateRow, now: datetime, tz: tzinfo
) -> GoodFaithEstimateResponse:
    """A clinician's read: an unedited re-issue follows the schedule; issued shows billed so far."""
    refresh_draft(session, row, now, tz)
    billed = billed_cents(session, row, tz) if row.status == "issued" else None
    return GoodFaithEstimateResponse.from_row(row, local_date(now, tz), billed)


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
    for_client(user, patient_id).require(ClinicianAction.VIEW_RATES)
    tz, now, session = _practice_timezone(users, user.id), utc_now(), get_db_session()
    rows = list_for_patient(session, patient_id)
    audit.log(
        AuditAction.GOOD_FAITH_ESTIMATE_VIEWED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        patient=patient,
        changes={"estimate_ids": [r.id for r in rows]},
    )
    return GoodFaithEstimateListResponse(data=[_as_read(session, r, now, tz) for r in rows])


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
    for_client(user, patient_id).require(ClinicianAction.VIEW_RATES)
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
    return _as_read(get_db_session(), row, utc_now(), _practice_timezone(users, user.id))


@router.post("/{patient_id}/good-faith-estimates", status_code=status.HTTP_201_CREATED)
def create_estimate(
    patient_id: str,
    body: CreateGoodFaithEstimateRequest,
    request: Request,
    user: CurrentUser,
    patients: PatientsRepo,
    users: UsersRepo,
    audit: AuditService = Depends(get_audit_service),
) -> GoodFaithEstimateResponse:
    """A clinician's draft: on a client's request, or for a client the packet did not reach."""
    patient = visible_patient(patients, patient_id, user.id, client_not_found)
    for_client(user, patient_id).require(ClinicianAction.VIEW_RATES)
    tz = _practice_timezone(users, user.id)
    now = utc_now()
    today = local_date(now, tz)
    quoted = next_booking_quote(get_db_session(), patient_id, patient.rate_cents, now, tz)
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
    if end < start or end > twelve_months_from(start):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "A period of care runs at most 12 months."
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
    estimate_id = create_draft(get_db_session(), fields, now)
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
    for_client(user, patient_id).require(ClinicianAction.VIEW_RATES)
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
    users: UsersRepo,
    clinician_profiles: ClinicianProfilesRepo,
    tax_id: TaxId,
    billing_profile: BillingProfile,
    storage: Storage,
    bucket: Bucket,
    tenant: Tenant,
    settings: AppSettings,
    audit: AuditService = Depends(get_audit_service),
) -> Response:
    """Issue a draft: the PDF is rendered, stored on the client record and returned.

    Where the practice offers the portal, the client reads it there; otherwise the clinician
    hands it over.
    """
    patient = visible_patient(patients, patient_id, user.id, client_not_found)
    for_client(user, patient_id).require(ClinicianAction.VIEW_RATES)
    row = _estimate(patient_id, estimate_id)
    clinician = _rendering_clinician(row, str(tenant.practice_schema or ""), users)
    if clinician is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            EstimateIncompleteResponse(
                message="This client has no clinician to name on the estimate.",
                missing=["provider.clinician"],
            ).model_dump(),
        )
    block = provider_block(
        billing_snapshot(billing_profile, clinician_profiles.get(clinician.id), clinician),
        tax_id,
        clinician_profiles.get,
    )
    tz = _practice_timezone(users, user.id)
    now = utc_now()
    refresh_draft(get_db_session(), row, now, tz)

    def store(frozen: GoodFaithEstimateRow) -> tuple[bytes, str]:
        pdf = render_estimate_pdf(_document(frozen, patient, block, tz))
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
            delivered_via="portal" if _portal_offered(settings, tenant) else "clinician",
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
    record_basis(get_db_session(), row, now, tz)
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
    for_client(user, patient_id).require(ClinicianAction.VIEW_RATES)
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
    for_client(user, patient_id).require(ClinicianAction.VIEW_RATES)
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
    rows = list(only_rate_visible(user.id, list_drafts(get_db_session()), attrgetter("patient_id")))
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


@patient_router.post("/{estimate_id}/acknowledge")
def acknowledge_my_estimate(
    estimate_id: str,
    request: Request,
    patient: CurrentPatient,
    audit: AuditService = Depends(get_audit_service),
) -> GoodFaithEstimateResponse:
    """The client says they received the estimate; the first time is the one kept."""
    row_id = _issued_for(patient, estimate_id).id
    with clinician_session(patient) as (session, _clinician, _practice):
        row = session.get(GoodFaithEstimateRow, row_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, _NOT_FOUND)
        first = row.acknowledged_at is None
        if first:
            row.acknowledged_at = utc_now()
            session.commit()
        response = GoodFaithEstimateResponse.from_row(row)
    if first:
        audit.log_patient_principal_action(
            action=AuditAction.GOOD_FAITH_ESTIMATE_ACKNOWLEDGED,
            request=request,
            patient_id=patient.patient_id,
            resource_type=ResourceType.PATIENT,
            resource_id=patient.patient_id,
            session_id=patient.session_id,
            changes={"estimate_id": row_id},
        )
    return response


@patient_router.post("/request", status_code=status.HTTP_204_NO_CONTENT)
def request_new_estimate(
    request: Request,
    patient: CurrentPatient,
    audit: AuditService = Depends(get_audit_service),
) -> None:
    """The client asks for a new estimate; while one is pending, asking again adds nothing."""
    with clinician_session(patient) as (session, clinician, _practice):
        tz = _practice_timezone(PostgresUserRepository(session), clinician)
        estimate_id = request_reissue(session, patient.patient_id, utc_now(), tz)
        session.commit()
    audit.log_patient_principal_action(
        action=AuditAction.GOOD_FAITH_ESTIMATE_REQUESTED,
        request=request,
        patient_id=patient.patient_id,
        resource_type=ResourceType.PATIENT,
        resource_id=patient.patient_id,
        session_id=patient.session_id,
        changes={"estimate_id": estimate_id},
    )


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def provider_snapshot(block: ProviderBlock) -> dict[str, object]:
    """The provider as stored on the estimate: everything but the TIN, plus a name and NPI."""
    snapshot: dict[str, object] = {k: v for k, v in asdict(block).items() if k != "tax_id"}
    snapshot["name"] = block.practice_name or block.clinician_name
    snapshot["npi"] = block.practice_npi or block.clinician_npi
    return snapshot


def _portal_offered(settings: Settings, tenant: TenantContext) -> bool:
    """The deployment serves the portal and this practice offers it to its clients."""
    return settings.enable_patient_portal and portal_enabled_for_schema(
        str(tenant.practice_schema or "")
    )


def _rendering_clinician(
    row: GoodFaithEstimateRow, schema: str, users: UserRepository
) -> User | None:
    """Who gives the services: the booking's clinician, else the client's primary clinician."""
    session = get_db_session()
    booking = session.get(AppointmentRow, row.appointment_id) if row.appointment_id else None
    if booking is not None:
        clinician_id: str | None = booking.user_id
    else:
        clinician_id = primary_clinician_id(session, schema, row.patient_id) if schema else None
    return users.get(clinician_id) if clinician_id else None


def _document(
    row: GoodFaithEstimateRow, patient: Patient, block: ProviderBlock, tz: tzinfo
) -> EstimateDocument:
    return EstimateDocument(
        provider=block,
        patient=client_snapshot(patient),
        lines=tuple(lines_of(row)),
        diagnosis_codes=tuple(row.diagnosis_codes),
        period_start=row.period_start,
        period_end=row.period_end,
        issued_on=local_date(row.issued_at or utc_now(), tz),
    )
