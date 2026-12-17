# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Medications API routes.

Provides CRUD endpoints for patient medication records:

* ``medications_router`` — ``/api/patients/{patient_id}/medications`` (create, list).
* ``patient_medications_router`` — ``/api/patients/{patient_id}/medications/{medication_id}``
  (update, delete).

Patient access is enforced by :func:`require_baa_acceptance` (authentication
gate) plus a repository-layer check via ``has_patient_access`` — the same
two-layer pattern used by the notes and outcome_measures routers.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Query, Request, status

from ..api_errors import NotFoundError
from ..auth.service import TenantContext, get_tenant_context, require_baa_acceptance
from ..models import AuditAction, ResourceType
from ..repositories import get_medication_repository as _repo_factory
from ..routes._deps import patient_not_found, visible_patient
from ..routes.patients import get_patient_repository
from ..services import AuditService, get_audit_service
from .schemas import (
    CreateMedicationRequest,
    MedicationListResponse,
    MedicationResponse,
    UpdateMedicationRequest,
)
from .service import MedicationNotFoundError, MedicationService, PatientMedicationAccessError

if TYPE_CHECKING:
    from ..models import User
    from ..repositories.patient import PatientRepository
    from .repository import MedicationRepository

logger = logging.getLogger(__name__)

medications_router = APIRouter(
    prefix="/api/patients",
    tags=["medications"],
)


# ---------------------------------------------------------------------------
# Dependency factories
# ---------------------------------------------------------------------------


def get_medication_repository(
    _ctx: TenantContext = Depends(get_tenant_context),
) -> MedicationRepository:
    """Return a tenant-scoped medication repository."""
    return _repo_factory()  # type: ignore[no-any-return]  # the repo factory is an overridable hook typed as returning Any


def get_medication_service(
    repo: MedicationRepository = Depends(get_medication_repository),
) -> MedicationService:
    return MedicationService(repo)


# ---------------------------------------------------------------------------
# /api/patients/{patient_id}/medications endpoints
# ---------------------------------------------------------------------------


@medications_router.post(
    "/{patient_id}/medications",
    status_code=status.HTTP_201_CREATED,
    response_model=MedicationResponse,
)
def create_medication(
    patient_id: str,
    request: CreateMedicationRequest,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    service: MedicationService = Depends(get_medication_service),
    audit: AuditService = Depends(get_audit_service),
) -> MedicationResponse:
    """Add a medication record for a patient.

    Returns the created medication with all fields populated.  Access-denied
    writes surface as 404 (not 403) to avoid leaking patient existence.
    """
    try:
        row = service.create(patient_id, user.id, request)
    except PatientMedicationAccessError as exc:
        raise NotFoundError("Patient not found", {"patient_id": patient_id}) from exc
    med = MedicationService._build_response(row)
    audit.log(
        AuditAction.MEDICATION_ADDED,
        user,
        http_request,
        ResourceType.MEDICATION,
        med.id,
        patient_id=med.patient_id,
    )
    return med


@medications_router.get(
    "/{patient_id}/medications",
    response_model=MedicationListResponse,
)
def list_medications(
    patient_id: str,
    http_request: Request,
    status: str | None = Query(
        default=None,
        description="Filter by status (active, discontinued, on_hold)",
    ),
    user: User = Depends(require_baa_acceptance),
    service: MedicationService = Depends(get_medication_service),
    patient_repo: PatientRepository = Depends(get_patient_repository),
    audit: AuditService = Depends(get_audit_service),
) -> MedicationListResponse:
    """List medications for a patient.

    Returns active records first, then discontinued/on_hold, within each
    group ordered by ``started_at`` descending.  Use ``?status=active`` to
    filter to a specific status.  404 when the caller cannot see the patient.
    """
    patient = visible_patient(patient_repo, patient_id, user.id, patient_not_found)
    rows = service.list_by_patient(patient_id, user.id, status=status)
    meds = [MedicationService._build_response(r) for r in rows]
    audit.log_patient_action(AuditAction.MEDICATION_LISTED, user, http_request, patient)
    return MedicationListResponse(data=meds, total=len(meds))


@medications_router.patch(
    "/{patient_id}/medications/{medication_id}",
    response_model=MedicationResponse,
)
def update_medication(
    patient_id: str,
    medication_id: str,
    request: UpdateMedicationRequest,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    service: MedicationService = Depends(get_medication_service),
    audit: AuditService = Depends(get_audit_service),
) -> MedicationResponse:
    """Partially update a medication record.

    When ``status`` is changed to ``"discontinued"`` and ``stopped_at`` is
    not provided, today's date is set automatically.
    """
    try:
        row = service.update(medication_id, user.id, request)
    except MedicationNotFoundError as exc:
        raise NotFoundError("Medication not found", {"medication_id": medication_id}) from exc
    med = MedicationService._build_response(row)
    audit.log(
        AuditAction.MEDICATION_UPDATED,
        user,
        http_request,
        ResourceType.MEDICATION,
        med.id,
        patient_id=med.patient_id,
        changes={"changed_fields": sorted(request.model_fields_set)},
    )
    return med


@medications_router.delete(
    "/{patient_id}/medications/{medication_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_medication(
    patient_id: str,
    medication_id: str,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    service: MedicationService = Depends(get_medication_service),
    audit: AuditService = Depends(get_audit_service),
) -> None:
    """Soft-delete a medication record (sets ``deleted_at``; preserves the row)."""
    try:
        owner_id = service.soft_delete(medication_id, user.id)
    except MedicationNotFoundError as exc:
        raise NotFoundError("Medication not found", {"medication_id": medication_id}) from exc
    audit.log(
        AuditAction.MEDICATION_DELETED,
        user,
        http_request,
        ResourceType.MEDICATION,
        medication_id,
        patient_id=owner_id,
    )
