# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Outcome measures API routes.

Two routers are registered in ``main.py``:

* ``outcome_measures_router`` — ``/api/outcome-measures/{id}`` (get, delete).
* ``patient_outcome_measures_router`` — ``/api/patients/{patient_id}/outcome-measures``
  (create, list).

Patient access is enforced by :func:`require_baa_acceptance` (authentication
gate) plus a repository-layer check via ``has_patient_access`` — the same
two-layer pattern used by the notes router.  No separate RLS policy is
created; schema-per-tenant isolation plus the app-layer check is sufficient,
matching the notes table design.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Query, Request, status

from ..api_errors import BadRequestError, NotFoundError
from ..auth.service import TenantContext, get_tenant_context, require_baa_acceptance
from ..models import AuditAction, ResourceType
from ..repositories import get_outcome_measure_repository as _repo_factory
from ..routes._deps import patient_not_found, require_linked_visit, visible_patient
from ..routes.patients import get_patient_repository, get_therapy_session_repository
from ..routes.scheduling import get_appointment_repository
from ..services import AuditService, get_audit_service
from .instruments import InstrumentValidationError
from .schemas import CreateOutcomeMeasureRequest, OutcomeMeasureListResponse, OutcomeMeasureResponse
from .service import OutcomeMeasureNotFoundError, OutcomeMeasureService, UnknownInstrumentError

if TYPE_CHECKING:
    from ..models import User
    from ..repositories.outcome_measure import OutcomeMeasureRepository
    from ..repositories.patient import PatientRepository
    from ..repositories.session import TherapySessionRepository
    from ..scheduling_engine.repositories.appointment import AppointmentRepository

logger = logging.getLogger(__name__)

outcome_measures_router = APIRouter(
    prefix="/api/outcome-measures",
    tags=["outcome-measures"],
)
patient_outcome_measures_router = APIRouter(
    prefix="/api/patients",
    tags=["outcome-measures"],
)


# ---------------------------------------------------------------------------
# Dependency factories
# ---------------------------------------------------------------------------


def get_outcome_measure_repository(
    _ctx: TenantContext = Depends(get_tenant_context),
) -> OutcomeMeasureRepository:
    """Return a tenant-scoped outcome measure repository."""
    return _repo_factory()  # type: ignore[no-any-return]  # factory is no-untyped-def for ruff compat


def get_outcome_measure_service(
    repo: OutcomeMeasureRepository = Depends(get_outcome_measure_repository),
) -> OutcomeMeasureService:
    return OutcomeMeasureService(repo)


# ---------------------------------------------------------------------------
# /api/outcome-measures endpoints
# ---------------------------------------------------------------------------


@outcome_measures_router.get(
    "/{measure_id}",
    response_model=OutcomeMeasureResponse,
)
def get_outcome_measure(
    measure_id: str,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    service: OutcomeMeasureService = Depends(get_outcome_measure_service),
    audit: AuditService = Depends(get_audit_service),
) -> OutcomeMeasureResponse:
    """Fetch a single outcome measure by id."""
    try:
        measure = service.get(measure_id, user.id)
    except OutcomeMeasureNotFoundError as exc:
        raise NotFoundError("Outcome measure not found", {"measure_id": measure_id}) from exc
    audit.log(
        AuditAction.OUTCOME_MEASURE_VIEWED,
        user,
        http_request,
        ResourceType.OUTCOME_MEASURE,
        measure.id,
        patient_id=measure.patient_id,
    )
    return measure


@outcome_measures_router.delete(
    "/{measure_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_outcome_measure(
    measure_id: str,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    service: OutcomeMeasureService = Depends(get_outcome_measure_service),
    audit: AuditService = Depends(get_audit_service),
) -> None:
    """Soft-delete an outcome measure (sets deleted_at; preserves the audit row)."""
    try:
        owner_id = service.soft_delete(measure_id, user.id)
    except OutcomeMeasureNotFoundError as exc:
        raise NotFoundError("Outcome measure not found", {"measure_id": measure_id}) from exc
    audit.log(
        AuditAction.OUTCOME_MEASURE_DELETED,
        user,
        http_request,
        ResourceType.OUTCOME_MEASURE,
        measure_id,
        patient_id=owner_id,
    )


# ---------------------------------------------------------------------------
# /api/patients/{patient_id}/outcome-measures endpoints
# ---------------------------------------------------------------------------


@patient_outcome_measures_router.post(
    "/{patient_id}/outcome-measures",
    status_code=status.HTTP_201_CREATED,
    response_model=OutcomeMeasureResponse,
)
def create_outcome_measure(
    patient_id: str,
    request: CreateOutcomeMeasureRequest,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    service: OutcomeMeasureService = Depends(get_outcome_measure_service),
    sessions: TherapySessionRepository = Depends(get_therapy_session_repository),
    appointments: AppointmentRepository = Depends(get_appointment_repository),
    audit: AuditService = Depends(get_audit_service),
) -> OutcomeMeasureResponse:
    """Record a scored clinical instrument result for a patient.

    Validates the instrument + item_scores via the instrument registry when
    item_scores are provided.  Computes ``total_score``, ``is_complete``, and
    the severity label automatically.  Accepts an explicit ``total_score``
    when item-level detail is unavailable.
    """
    require_linked_visit(
        sessions, appointments, request.session_id, request.appointment_id, patient_id, user.id
    )
    try:
        measure = service.create(patient_id, request, user.id)
    except OutcomeMeasureNotFoundError as exc:
        # Denied write to a patient the caller can't access. Surface as 404
        # (not 403) to avoid leaking patient existence — mirrors reads.
        raise NotFoundError("Patient not found", {"patient_id": patient_id}) from exc
    except UnknownInstrumentError as exc:
        raise BadRequestError(
            str(exc),
            {"instrument": request.instrument},
            code="UNKNOWN_INSTRUMENT",
        ) from exc
    except InstrumentValidationError as exc:
        raise BadRequestError(
            str(exc),
            {"instrument": request.instrument},
            code="INVALID_ITEM_SCORES",
        ) from exc
    except ValueError as exc:
        raise BadRequestError(str(exc), {}, code="INVALID_REQUEST") from exc
    audit.log(
        AuditAction.OUTCOME_MEASURE_RECORDED,
        user,
        http_request,
        ResourceType.OUTCOME_MEASURE,
        measure.id,
        patient_id=measure.patient_id,
    )
    return measure


@patient_outcome_measures_router.get(
    "/{patient_id}/outcome-measures",
    response_model=OutcomeMeasureListResponse,
)
def list_outcome_measures(
    patient_id: str,
    http_request: Request,
    instrument: str | None = Query(default=None, description="Filter by instrument code"),
    user: User = Depends(require_baa_acceptance),
    service: OutcomeMeasureService = Depends(get_outcome_measure_service),
    patient_repo: PatientRepository = Depends(get_patient_repository),
    audit: AuditService = Depends(get_audit_service),
) -> OutcomeMeasureListResponse:
    """List outcome measures for a patient, ordered by administered_at ascending.

    Use ``?instrument=phq9`` to filter to a single instrument (e.g. for a
    trend chart).  404 when the caller cannot see the patient, as the notes
    list does.
    """
    patient = visible_patient(patient_repo, patient_id, user.id, patient_not_found)
    measures = service.list_for_patient(patient_id, user.id, instrument=instrument)
    audit.log_patient_action(AuditAction.OUTCOME_MEASURE_LISTED, user, http_request, patient)
    return OutcomeMeasureListResponse(data=measures, total=len(measures))
