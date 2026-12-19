# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""
Patient API routes.

Implements CRUD operations for patient management with multi-tenant isolation.
"""

import logging
import uuid
from datetime import datetime
from typing import Any, cast

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response

from .. import repositories
from ..api_errors import BadRequestError, NotFoundError, ServerError
from ..auth.service import TenantContext, get_tenant_context, require_baa_acceptance
from ..db import get_db_session, release_db_connection
from ..models import (
    AuditAction,
    CloseChartRequest,
    CreatePatientRequest,
    DeletePatientRequest,
    DeletePatientResponse,
    Patient,
    PatientListResponse,
    PatientResponse,
    UpdatePatientRequest,
    User,
)
from ..models.audit import ResourceType
from ..models.audit_via import VIA_LIST, VIA_SEARCH
from ..models.export import Practitioner
from ..permissions.clinician_roles import (
    RATE_FIELDS,
    ClientPermissions,
    ClinicianAction,
    for_client,
    for_clients,
)
from ..problems.dependencies import get_problem_repository, refuse_diagnosis
from ..repositories import (
    NotesRepository,
    PatientProblemRepository,
    PatientRepository,
    TherapySessionRepository,
)
from ..repositories import (
    get_clinician_profile_repository as _clinician_profile_repo_factory,
)
from ..repositories import (
    get_notes_repository as _notes_repo_factory,
)
from ..repositories import (
    get_patient_coverage_repository as _coverage_repo_factory,
)
from ..repositories import (
    get_patient_repository as _patient_repo_factory,
)
from ..repositories import (
    get_session_repository as _session_repo_factory,
)
from ..repositories.coverage import PatientCoverageRepository
from ..services import AuditService, ExportService, PatientDocumentsService, get_audit_service
from ..services.export_archive import practitioner_from
from ..services.export_billing import BillingRecordSource
from ..services.export_clinical import ClinicalRecordSource
from ..services.export_service import IntakeFormFiles
from ..services.next_visit import NextVisit, get_next_visit
from ..services.practice_billing_profile import load_billing_profile
from ..undo_window import IncludeDeletedMode
from ..utcnow import utc_now
from .claims import _practice_timezone
from .client_merge import not_found_details, refuse_restore_if_merged
from .patient_documents import download_action_for, get_patient_documents_service
from .patient_intake_export import get_intake_form_files
from .patient_statements import get_practice_block
from .people_term import people_words_for
from .superbills import get_billing_tax_id_loader

logger = logging.getLogger(__name__)


router = APIRouter(prefix="/api/patients", tags=["patients"])

#: Fields ``update_patient`` may set, in the same name on both
#: ``UpdatePatientRequest`` and the ``Patient`` dataclass.
_PATCHABLE_FIELDS: tuple[str, ...] = (
    "first_name",
    "last_name",
    "email",
    "phone",
    "status",
    "date_of_birth",
    "rate_cents",
    "sliding_scale_note",
    "superbill_includes_diagnosis",
    "pays_without_insurance",
    "address_line1",
    "address_line2",
    "city",
    "state",
    "postal_code",
    "sex",
)

#: Patchable fields an explicit ``null`` clears; for the rest ``null`` means unchanged.
_CLEARABLE_FIELDS: frozenset[str] = frozenset(
    {"rate_cents", "sliding_scale_note", "pays_without_insurance"}
)


def _as_seen_by(
    patient: Patient,
    permissions: ClientPermissions,
    *,
    deleted_at: datetime | None = None,
) -> PatientResponse:
    """The patient as the caller's role shows it: no rate fields without VIEW_RATES."""
    response = PatientResponse.from_patient(patient, deleted_at=deleted_at)
    if not permissions.may(ClinicianAction.VIEW_RATES):
        response = response.model_copy(update=dict.fromkeys(RATE_FIELDS))
    return response


def get_patient_repository(
    _ctx: TenantContext = Depends(get_tenant_context),
) -> PatientRepository:
    """Get patient repository scoped to the tenant's database."""
    return _patient_repo_factory()


def get_therapy_session_repository(
    _ctx: TenantContext = Depends(get_tenant_context),
) -> TherapySessionRepository:
    """Get session repository scoped to the tenant's database."""
    return _session_repo_factory()


def get_notes_repository(
    _ctx: TenantContext = Depends(get_tenant_context),
) -> NotesRepository:
    """Get notes repository scoped to the tenant's database."""
    return _notes_repo_factory()


def get_clinical_record_source(
    _ctx: TenantContext = Depends(get_tenant_context),
) -> ClinicalRecordSource:
    """The chart's own repositories for the clinical lists, scoped to the tenant."""
    return ClinicalRecordSource(
        appointments=repositories.get_appointment_repository(),
        users=repositories.get_user_repository(),
        outcome_measures=repositories.get_outcome_measure_repository(),
        messages=repositories.get_patient_message_repository(),
        medications=repositories.get_medication_repository(),
        diagnoses=repositories.get_diagnostic_assessment_repository(),
    )


def record_exported_files(
    audit: AuditService,
    user: User,
    request: Request,
    patient: Patient,
    export_data: dict[str, Any],
) -> None:
    """Record every file and record that left in one patient's export.

    Shared by the chart's export and the practice export, which builds the
    same archive once per patient: a copy is the same disclosure whichever
    button produced it. The export itself is the caller's row to write.
    """
    # Each file carried beside the chart is a disclosure of that file, so it
    # is recorded the way its own download route records one: an uploaded
    # document under its category's download action (restricted apart), a
    # form under the form export action.
    for document in export_data.get("documents", []):
        audit.log_patient_document_action(
            download_action_for(document.category),
            user,
            request,
            document_id=document.id,
            patient_id=document.patient_id,
            mime_type=document.mime_type,
            size_bytes=document.size_bytes,
            category=document.category.value,
        )
    for assignment_id in export_data.get("intake_assignment_ids", []):
        audit.log(
            action=AuditAction.INTAKE_PACKET_EXPORTED,
            user=user,
            request=request,
            resource_type=ResourceType.PATIENT_INTAKE_ASSIGNMENT,
            resource_id=assignment_id,
            patient=patient,
        )
    # A conversation in the copy is recorded as its own thread export is.
    for thread_id, message_count in export_data.get("message_threads", []):
        audit.log_patient_message_action(
            action=AuditAction.PATIENT_MESSAGE_THREAD_EXPORTED,
            user=user,
            request=request,
            resource_id=thread_id,
            patient_id=patient.id,
            changes={"message_count": message_count},
        )
    # The billing record in the copy is recorded as its own screens and
    # documents record a read: identifiers and amounts, nothing clinical.
    billing_rows: list[tuple[AuditAction, dict[str, Any] | None]] = [
        (AuditAction.PATIENT_CHARGES_VIEWED, _ids(export_data, "charge_ids")),
        (AuditAction.PATIENT_COVERAGE_VIEWED, _ids(export_data, "coverage_ids")),
        (AuditAction.PATIENT_CLAIMS_VIEWED, _ids(export_data, "claim_ids")),
        (
            AuditAction.STATEMENT_GENERATED,
            {
                "charge_ids": export_data.get("charge_ids", []),
                "balance_cents": export_data.get("balance_cents", 0),
            }
            if export_data.get("statement")
            else None,
        ),
        (
            AuditAction.SUPERBILL_GENERATED,
            {"claim_ids": export_data.get("claim_ids", [])}
            if export_data.get("superbill")
            else None,
        ),
    ]
    for action, changes in billing_rows:
        if changes is not None:
            audit.log(
                action,
                user,
                request,
                resource_type=ResourceType.PATIENT,
                resource_id=patient.id,
                patient=patient,
                changes=changes,
                # Part of an export, so never folded into an earlier card read.
                coalesce=False,
            )


def _ids(export_data: dict[str, Any], key: str) -> dict[str, Any] | None:
    """``{key: ids}`` when the export carried any, else ``None`` for no audit row."""
    ids = export_data.get(key, [])
    return {key: ids} if ids else None


def get_billing_record_source(
    _ctx: TenantContext = Depends(get_tenant_context),
) -> BillingRecordSource:
    """The billing screens' own repositories and helpers, scoped to the tenant.

    The statement's practice block, the superbill's tax id and the
    practice timezone come from the routes that render those documents on
    their own, so the copies in an archive are the ones a client would be
    handed.
    """
    users = repositories.get_user_repository()
    profiles = _clinician_profile_repo_factory()
    return BillingRecordSource(
        payments=repositories.get_patient_payment_repository(),
        coverage=repositories.get_patient_coverage_repository(),
        payers=repositories.get_payer_repository(),
        claims=repositories.get_claim_repository(),
        receipts=repositories.get_claim_receipt_repository(),
        appointments=repositories.get_appointment_repository(),
        practice=get_practice_block,
        tax_id=get_billing_tax_id_loader,
        license_for=profiles.get,
        timezone=lambda user_id: _practice_timezone(users, user_id),
        people=lambda user_id: people_words_for(user_id, users, profiles),
    )


def get_export_service(
    patient_repo: PatientRepository = Depends(get_patient_repository),
    session_repo: TherapySessionRepository = Depends(get_therapy_session_repository),
    notes_repo: NotesRepository = Depends(get_notes_repository),
    documents: PatientDocumentsService = Depends(get_patient_documents_service),
    intake_forms: IntakeFormFiles = Depends(get_intake_form_files),
    clinical: ClinicalRecordSource = Depends(get_clinical_record_source),
    billing: BillingRecordSource = Depends(get_billing_record_source),
    problems: PatientProblemRepository = Depends(get_problem_repository),
) -> ExportService:
    """Get export service instance, scoped to the tenant like its repositories."""
    db = get_db_session()
    clinician_profiles = _clinician_profile_repo_factory()

    def practitioner(user_id: str) -> Practitioner:
        return practitioner_from(load_billing_profile(db), clinician_profiles.get(user_id))

    return ExportService(
        patient_repo,
        session_repo,
        notes_repo,
        practitioner=practitioner,
        documents=documents,
        intake_forms=intake_forms,
        clinical_record=clinical.read,
        billing_record=billing.read,
        problems=problems.list_by_patient,
    )


@router.post("", status_code=status.HTTP_201_CREATED)
def create_patient(
    http_request: Request,
    request: CreatePatientRequest,
    user: User = Depends(require_baa_acceptance),
    repo: PatientRepository = Depends(get_patient_repository),
    audit: AuditService = Depends(get_audit_service),
) -> PatientResponse:
    """
    Create a new patient.

    - **first_name**: Patient's first name (required)
    - **last_name**: Patient's last name (required)
    - **email**: Patient's email (optional)
    - **phone**: Patient's phone number (optional)
    - **status**: Patient status - active, inactive, or on_hold (defaults to active)
    - **date_of_birth**: Date of birth in ISO format (optional)
    - **rate_cents**: Per-patient rate override, in cents (optional)
    - **sliding_scale_note**: Free-text note on a sliding-scale arrangement (optional)
    - **address_line1/address_line2/city/state/postal_code**: Mailing address (optional)
    - **sex**: Sex on insurance card, the X12 DMG03 code set - M, F, or U (optional)
    """
    refuse_diagnosis(request.diagnosis)
    now = utc_now()

    patient = Patient(
        id=str(uuid.uuid4()),
        first_name=request.first_name,
        last_name=request.last_name,
        email=request.email,
        phone=request.phone,
        status=request.status,
        date_of_birth=request.date_of_birth,
        rate_cents=request.rate_cents,
        sliding_scale_note=request.sliding_scale_note,
        superbill_includes_diagnosis=bool(request.superbill_includes_diagnosis),
        pays_without_insurance=request.pays_without_insurance,
        address_line1=request.address_line1,
        address_line2=request.address_line2,
        city=request.city,
        state=request.state,
        postal_code=request.postal_code,
        sex=request.sex,
        created_at=now,
        updated_at=now,
        session_count=0,
        last_session_date=None,
    )

    patient = repo.create(patient, user.id)
    audit.log_patient_action(AuditAction.PATIENT_CREATED, user, http_request, patient)
    return PatientResponse.from_patient(patient)


@router.get("")
def list_patients(
    request: Request,
    search: str | None = Query(
        None,
        description="Case-insensitive substring matched against first and last name",
    ),
    page: int = Query(1, ge=1, description="Page number (1-indexed)"),
    page_size: int = Query(20, ge=1, le=100, description="Items per page"),
    include_deleted: IncludeDeletedMode | None = Query(
        None,
        description=(
            "If 'recent', return archived (soft-deleted) patients instead of live "
            "ones, paginated. Default lists only live patients."
        ),
    ),
    include_archived: bool = Query(
        False, description="With a search, match archived patients too, each flagged archived"
    ),
    user: User = Depends(require_baa_acceptance),
    repo: PatientRepository = Depends(get_patient_repository),
    audit: AuditService = Depends(get_audit_service),
) -> PatientListResponse:
    """
    List patients for the current user with pagination.

    - **search**: Optional case-insensitive substring matched against
      both first and last name
    - **page**: Page number (default 1)
    - **page_size**: Items per page (default 20, max 100)
    - **include_deleted**: ``recent`` lists archived (soft-deleted)
      patients instead, paginated; search does not apply. Default lists
      only live patients.
    - **include_archived**: with a non-empty search, archived matches are
      listed alongside live ones; ignored without a search.

    Returns patients sorted by last name, then first name.
    next_session_date is denormalized on the patient document.
    """
    if include_deleted is IncludeDeletedMode.RECENT:
        deleted_pairs, total = repo.list_archived(user.id, page=page, page_size=page_size)
        shown = for_clients(user, [p.id for p, _stamp in deleted_pairs])
        responses = [_as_seen_by(p, shown[p.id], deleted_at=stamp) for p, stamp in deleted_pairs]
        audit.log_list_read(
            AuditAction.PATIENT_LISTED,
            user,
            request,
            screen="recently_deleted_clients",
            via=VIA_LIST,
            resource_type=ResourceType.PATIENT,
            records=[(p.id, p.id) for p, _stamp in deleted_pairs],
        )
        # Last query done and the response built: give the connection back
        # before serialization rather than holding it idle until teardown.
        release_db_connection()
        return PatientListResponse(
            data=responses,
            total=total,
            page=page,
            page_size=page_size,
        )

    pairs: list[tuple[Patient, datetime | None]]
    if include_archived and search:
        pairs, total = repo.search_with_archived(user.id, search, page=page, page_size=page_size)
    else:
        live, total = repo.list_by_user(user.id, search=search, page=page, page_size=page_size)
        pairs = [(p, None) for p in live]
    patients = [p for p, _stamp in pairs]

    shown = for_clients(user, [p.id for p in patients])
    responses = [_as_seen_by(p, shown[p.id], deleted_at=stamp) for p, stamp in pairs]
    # The page carries diagnosis and contact details for every client on it.
    # A search is the deliberate lookup the access review checks: one patient_viewed
    # per client, the action its rules read; via=search keeps a chart open's own row.
    if search:
        with audit.batched(via=VIA_SEARCH):
            for p in patients:
                audit.log_patient_action(
                    AuditAction.PATIENT_VIEWED, user, request, p, {"screen": "client_list"}
                )
    else:
        audit.log_list_read(
            AuditAction.PATIENT_LISTED,
            user,
            request,
            screen="client_list",
            via=VIA_LIST,
            resource_type=ResourceType.PATIENT,
            records=[(p.id, p.id) for p in patients],
        )

    # Last query done and the response built: give the connection back
    # before serialization rather than holding it idle until teardown.
    release_db_connection()
    return PatientListResponse(
        data=responses,
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{patient_id}", dependencies=[Depends(get_tenant_context)])
def get_patient(
    patient_id: str,
    request: Request,
    user: User = Depends(require_baa_acceptance),
    repo: PatientRepository = Depends(get_patient_repository),
    coverage: PatientCoverageRepository = Depends(_coverage_repo_factory),
    next_visit: NextVisit = Depends(get_next_visit),
    audit: AuditService = Depends(get_audit_service),
) -> PatientResponse:
    """
    Get patient details by ID.

    - **patient_id**: The patient's unique identifier

    Returns the patient if found and belongs to the current user.
    next_session_date is the earliest upcoming appointment, read now.
    """
    patient = repo.get(patient_id, user.id)

    if not patient:
        raise NotFoundError("Patient not found", not_found_details(patient_id))

    audit.log_patient_action(AuditAction.PATIENT_VIEWED, user, request, patient)
    permissions = for_client(user, patient.id)
    response = _as_seen_by(patient, permissions)
    response.abilities = [a.value for a in permissions.abilities()]
    # The chart asks for coverage only when there is some; a 404 there is not an error.
    response.has_active_coverage = coverage.get_active(patient.id) is not None
    # The stored date is recomputed only when a session is written, so it
    # can name a visit that has passed and misses a calendar booking.
    response.next_session_date = next_visit.at(patient.id, user.id)
    return response


@router.patch("/{patient_id}")
def update_patient(
    patient_id: str,
    http_request: Request,
    request: UpdatePatientRequest,
    user: User = Depends(require_baa_acceptance),
    repo: PatientRepository = Depends(get_patient_repository),
    audit: AuditService = Depends(get_audit_service),
) -> PatientResponse:
    """
    Update patient information.

    - **patient_id**: The patient's unique identifier
    - **first_name**: New first name (optional)
    - **last_name**: New last name (optional)
    - **email**: New email (optional)
    - **phone**: New phone number (optional)
    - **status**: New status - active, inactive, or on_hold (optional)
    - **date_of_birth**: New date of birth (optional)
    - **rate_cents**: New per-patient rate override, in cents (optional; ``null`` clears it)
    - **sliding_scale_note**: New sliding-scale note (optional; ``null`` clears it)
    - **superbill_includes_diagnosis**: Whether superbills print the diagnosis (optional)
    - **address_line1/address_line2/city/state/postal_code**: New mailing address (optional)
    - **sex**: New sex on insurance card, the X12 DMG03 code set - M, F, or U (optional)

    Only provided fields will be updated. ``diagnosis`` is refused: it is
    derived from the problem list (``/api/patients/{id}/problems``).
    """
    refuse_diagnosis(request.diagnosis)

    patient = repo.get(patient_id, user.id)

    if not patient:
        raise NotFoundError("Patient not found", {"patient_id": patient_id})

    # Track which fields changed for audit (names only — values would be PHI).
    # Every patchable field has the same name on the request and on the
    # Patient dataclass, so a single loop replaces one branch per field.
    changed_fields: list[str] = []
    for field in _PATCHABLE_FIELDS:
        value = getattr(request, field)
        cleared = field in _CLEARABLE_FIELDS and field in request.model_fields_set
        if value is not None or cleared:
            changed_fields.append(field)
            setattr(patient, field, value)

    permissions = for_client(user, patient.id)
    if set(changed_fields) & set(RATE_FIELDS):
        permissions.require(ClinicianAction.EDIT_RATES)
    patient = repo.update(patient)
    audit.log_patient_action(
        AuditAction.PATIENT_UPDATED,
        user,
        http_request,
        patient,
        changes={"changed_fields": changed_fields},
    )
    return _as_seen_by(patient, permissions)


@router.delete("/{patient_id}")
def delete_patient(
    patient_id: str,
    http_request: Request,
    body: DeletePatientRequest,
    user: User = Depends(require_baa_acceptance),
    repo: PatientRepository = Depends(get_patient_repository),
    audit: AuditService = Depends(get_audit_service),
) -> DeletePatientResponse:
    """
    Delete a patient and all associated sessions.

    - **patient_id**: The patient's unique identifier
    - **acknowledged_retention_obligation** (body, required): Must be
      ``true``. The user is attesting they have met their professional
      / state-law retention obligations for this record before
      destructive delete proceeds (THERAPY-9ig). The attestation is
      audit-logged.

    This operation cascades to soft-delete all sessions and notes for
    this patient.
    """
    # THERAPY-9ig: gate destructive delete on an explicit retention
    # attestation. Pydantic guarantees the field is present and a bool
    # (a missing field yields 422); we only need to enforce that the
    # user actually checked the box.
    if not body.acknowledged_retention_obligation:
        raise BadRequestError(
            "You must acknowledge your professional retention obligation "
            "before deleting this patient.",
            {"field": "acknowledged_retention_obligation"},
            code="RETENTION_ATTESTATION_REQUIRED",
        )

    patient = repo.get(patient_id, user.id)

    if not patient:
        raise NotFoundError("Patient not found", {"patient_id": patient_id})

    session_count = patient.session_count

    # Atomicity (THERAPY-nyb): both the soft-delete UPDATE and the audit
    # INSERT must commit together or not at all. The request-scoped
    # SQLAlchemy session in DatabaseSessionMiddleware wraps the whole
    # request in one transaction; an exception from either step rolls
    # both back. We do the delete first, then the audit — that way an
    # audit-write failure (raised from AuditService._persist) propagates
    # out of this handler, the middleware catches it, calls
    # session.rollback(), and the patient row's deleted_at goes back to
    # NULL. If we audited first and the delete then failed silently
    # (returning False), we'd commit an audit row referencing a still-
    # live patient — the split state we're explicitly avoiding.
    deleted = repo.delete(patient_id, user.id)
    if not deleted:
        raise ServerError("Failed to delete patient")

    # PHI-free attestation marker on the audit row (THERAPY-9ig). The
    # value is a boolean literal — no free text, no PHI. Per
    # AuditLogEntry.changes contract this is exactly the shape allowed.
    audit.log_patient_action(
        AuditAction.PATIENT_DELETED,
        user,
        http_request,
        patient,
        changes={"attestation": True},
    )

    session_word = "session" if session_count == 1 else "sessions"
    return DeletePatientResponse(
        message=f"Patient and {session_count} {session_word} deleted successfully"
    )


@router.post("/{patient_id}/restore")
def restore_patient(
    patient_id: str,
    request: Request,
    user: User = Depends(require_baa_acceptance),
    repo: PatientRepository = Depends(get_patient_repository),
    audit: AuditService = Depends(get_audit_service),
) -> PatientResponse:
    """Reactivate an archived (soft-deleted) patient, at any time before the hard purge.

    404 when the patient is not archived or not the caller's, the same status
    as a missing patient. The sessions and notes archived with the patient
    come back with it; ones deleted on their own earlier stay deleted, and
    session numbers are kept.
    """
    refuse_restore_if_merged(patient_id)
    restored = repo.restore(patient_id, user.id)
    if restored is None:
        raise NotFoundError("Patient not found", {"patient_id": patient_id})

    audit.log_patient_action(AuditAction.PATIENT_RESTORED, user, request, restored)
    return _as_seen_by(restored, for_client(user, restored.id))


def _discharging(repo: PatientRepository, patient_id: str, user: User) -> ClientPermissions:
    """404 for a client the caller can't see, 403 when their role may not close or reopen it."""
    if repo.get(patient_id, user.id) is None:
        raise NotFoundError("Patient not found", {"patient_id": patient_id})
    permissions = for_client(user, patient_id)
    permissions.require(ClinicianAction.DISCHARGE)
    return permissions


@router.post("/{patient_id}/close-chart")
def close_chart(
    patient_id: str,
    http_request: Request,
    body: CloseChartRequest,
    user: User = Depends(require_baa_acceptance),
    repo: PatientRepository = Depends(get_patient_repository),
    audit: AuditService = Depends(get_audit_service),
) -> PatientResponse:
    """
    Close a patient's chart (THERAPY-hek).

    Marks the patient's care episode as ended without removing the
    record. Closure is **orthogonal** to soft-delete: the row stays
    visible in list/get responses, and the day-30 hard-purge clock
    (THERAPY-cgy) is **not** advanced.

    - **patient_id**: The patient's unique identifier
    - **closure_reason** (body, optional): Free-form reason. Stored on
      the patient row but never copied into audit logs (free text could
      be PHI-adjacent).
    """
    permissions = _discharging(repo, patient_id, user)
    patient = repo.close_chart(patient_id, user.id, body.closure_reason)
    if patient is None:
        raise NotFoundError("Patient not found", {"patient_id": patient_id})

    # Audit changes payload is PHI-free: only flags whether a reason was
    # supplied, never the reason text itself.
    audit.log_patient_action(
        AuditAction.CHART_CLOSED,
        user,
        http_request,
        patient,
        changes={"closure_reason_provided": body.closure_reason is not None},
    )
    return _as_seen_by(patient, permissions)


@router.post("/{patient_id}/reopen-chart")
def reopen_chart(
    patient_id: str,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    repo: PatientRepository = Depends(get_patient_repository),
    audit: AuditService = Depends(get_audit_service),
) -> PatientResponse:
    """
    Reopen a previously-closed chart (THERAPY-hek).

    Clears ``chart_closed_at`` and ``chart_closure_reason``. Audit-only
    record of the transition.
    """
    permissions = _discharging(repo, patient_id, user)
    patient = repo.reopen_chart(patient_id, user.id)
    if patient is None:
        raise NotFoundError("Patient not found", {"patient_id": patient_id})

    audit.log_patient_action(
        AuditAction.CHART_REOPENED,
        user,
        http_request,
        patient,
    )
    return _as_seen_by(patient, permissions)


@router.get("/{patient_id}/export")
def export_patient_data(
    patient_id: str,
    request: Request,
    format: str = Query("json", description="Export format: zip, json or pdf"),
    include_transcripts: bool = Query(
        False, description="Add each session's transcript to the export"
    ),
    include_psychotherapy_notes: bool = Query(
        False, description="Add your own psychotherapy notes to the export"
    ),
    user: User = Depends(require_baa_acceptance),
    repo: PatientRepository = Depends(get_patient_repository),
    export_service: ExportService = Depends(get_export_service),
    audit: AuditService = Depends(get_audit_service),
) -> Response:
    """
    Export patient data for HIPAA Right to Access (§ 164.524).

    - **patient_id**: The patient's unique identifier
    - **format**: Export format - 'zip', 'json' or 'pdf' (defaults to 'json').
      'zip' is the export archive: the PDF, the chart as ``patient.json``,
      its ``schema.json``, a ``manifest.json`` with each file's SHA-256,
      and a README.
    - **include_transcripts**: Add session transcripts (defaults to false)
    - **include_psychotherapy_notes**: Add the caller's psychotherapy notes
      (defaults to false). The right of access does not reach them
      (164.524(a)(1)(i)); disclosing them needs its own authorization.

    Returns demographics, sessions with their notes, and notes written without
    a session; the PDF and the archive add appointments, outcome measures,
    messages, medications and diagnoses. Both choices are recorded on the
    audit row.
    """
    # Get patient for audit log
    patient = repo.get(patient_id, user.id)
    if not patient:
        raise NotFoundError("Patient not found", {"patient_id": patient_id})

    try:
        export_data = export_service.get_patient_export_data(
            patient_id,
            user.id,
            format,
            include_transcripts=include_transcripts,
            include_psychotherapy_notes=include_psychotherapy_notes,
        )
    except ValueError as e:
        logger.error("Patient export failed: %s", e)
        raise BadRequestError(
            "Invalid export request. Check the format parameter.",
            {"format": format},
            code="INVALID_REQUEST",
        ) from e

    audit.log_patient_action(
        AuditAction.PATIENT_EXPORTED,
        user,
        request,
        patient,
        changes={
            "export_format": format,
            "include_transcripts": include_transcripts,
            "include_psychotherapy_notes": include_psychotherapy_notes,
        },
    )
    record_exported_files(audit, user, request, patient, export_data)

    # The PDF and the archive are file downloads
    if format in ("pdf", "zip"):
        return Response(
            content=cast("bytes", export_data["content"]),
            media_type=cast("str", export_data["content_type"]),
            headers={"Content-Disposition": f'attachment; filename="{export_data["filename"]}"'},
        )

    # Return JSON directly. Through the encoder, not raw: the export dict
    # carries datetime objects straight off the models (patient timestamps,
    # session dates), and JSONResponse's plain json.dumps refuses them —
    # a 500 on the Right to Access endpoint. The unit tests didn't see it
    # because they mock the export service with pre-stringified dates.
    return JSONResponse(content=jsonable_encoder(export_data))
