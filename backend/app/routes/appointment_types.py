# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Appointment type endpoints: the clinician's services, seeded on first read."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, status

from ..api_errors import ConflictError, NotFoundError
from ..auth.service import TenantContext, get_tenant_context, require_active_subscription
from ..models.appointment_types import (
    AppointmentTypeListResponse,
    AppointmentTypeResponse,
    CreateAppointmentTypeRequest,
    UpdateAppointmentTypeRequest,
)
from ..scheduling_engine.exceptions import AppointmentTypeNameTakenError
from ..scheduling_engine.models.appointment_type import AppointmentType
from ..utcnow import utc_now
from ._seed_appointment_types import ensure_default_appointment_types
from .scheduling import get_appointment_type_repository

if TYPE_CHECKING:
    from ..scheduling_engine.repositories.appointment_type import AppointmentTypeRepository

router = APIRouter(tags=["scheduling"], dependencies=[Depends(require_active_subscription)])


#: Shown on the settings page when a create or rename collides with a name
#: the clinician already uses.
APPOINTMENT_TYPE_NAME_TAKEN = "An appointment type with that name already exists."


def _appointment_type_to_response(appointment_type: AppointmentType) -> AppointmentTypeResponse:
    return AppointmentTypeResponse(
        id=appointment_type.id,
        user_id=appointment_type.user_id,
        name=appointment_type.name,
        default_fee_cents=appointment_type.default_fee_cents,
        duration_minutes=appointment_type.duration_minutes,
        cpt=appointment_type.cpt,
        audience=appointment_type.audience,
        min_notice_hours=appointment_type.min_notice_hours,
        earliest_offer_business_days=appointment_type.earliest_offer_business_days,
        horizon=appointment_type.horizon,
        horizon_unit=appointment_type.horizon_unit,
        self_bookable=appointment_type.self_bookable,
        offerable=appointment_type.offerable,
        where_offered=appointment_type.where_offered,
        modality=appointment_type.modality,
        created_at=appointment_type.created_at,
        updated_at=appointment_type.updated_at,
    )


@router.get("/api/appointment-types", response_model=AppointmentTypeListResponse)
def list_appointment_types(
    ctx: TenantContext = Depends(get_tenant_context),
    type_repo: AppointmentTypeRepository = Depends(get_appointment_type_repository),
) -> AppointmentTypeListResponse:
    """List all appointment types for the current user.

    Seeds the practice's default types on first read (see
    ``ensure_default_appointment_types``) so a brand-new practice, or one
    that only ever had its own hand-created types, sees Consultation and
    Intake without anyone having to click "Add a type" first.
    """
    types, migrated = ensure_default_appointment_types(type_repo, ctx.user_id)
    return AppointmentTypeListResponse(
        data=[_appointment_type_to_response(t) for t in types],
        total=len(types),
        migrated=migrated,
    )


@router.post(
    "/api/appointment-types",
    response_model=AppointmentTypeResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_appointment_type(
    request: CreateAppointmentTypeRequest,
    ctx: TenantContext = Depends(get_tenant_context),
    type_repo: AppointmentTypeRepository = Depends(get_appointment_type_repository),
) -> AppointmentTypeResponse:
    """Create a new appointment type.

    Unspecified scheduling fields take the request model's defaults, which
    describe a standard session, so a caller that only sends a name gets a
    usable type rather than one that can never be offered.
    """
    now = utc_now()
    appointment_type = AppointmentType(
        id=str(uuid.uuid4()),
        user_id=ctx.user_id,
        name=request.name,
        default_fee_cents=request.default_fee_cents,
        duration_minutes=request.duration_minutes,
        cpt=request.cpt,
        audience=request.audience,
        min_notice_hours=request.min_notice_hours,
        earliest_offer_business_days=request.earliest_offer_business_days,
        horizon=request.horizon,
        horizon_unit=request.horizon_unit,
        self_bookable=request.self_bookable,
        offerable=request.offerable,
        where_offered=request.where_offered,
        created_at=now,
        updated_at=now,
    )
    try:
        created = type_repo.create(appointment_type)
    except AppointmentTypeNameTakenError as e:
        raise ConflictError(APPOINTMENT_TYPE_NAME_TAKEN) from e
    return _appointment_type_to_response(created)


@router.patch(
    "/api/appointment-types/{appointment_type_id}",
    response_model=AppointmentTypeResponse,
)
def update_appointment_type(
    appointment_type_id: str,
    request: UpdateAppointmentTypeRequest,
    ctx: TenantContext = Depends(get_tenant_context),
    type_repo: AppointmentTypeRepository = Depends(get_appointment_type_repository),
) -> AppointmentTypeResponse:
    """Update an existing appointment type.

    Only fields the caller actually sent are touched. That distinction matters
    for ``min_notice_hours``, where ``null`` is a real value meaning "defer to
    the practice default" — an omitted field leaves it alone, an explicit null
    clears it. ``exclude_unset`` is what separates the two, so do not simplify
    this to an ``is not None`` check per field.
    """
    appointment_type = type_repo.get(appointment_type_id, ctx.user_id)
    if not appointment_type:
        raise NotFoundError(f"Appointment type not found: {appointment_type_id}")

    for name, value in request.model_dump(exclude_unset=True).items():
        setattr(appointment_type, name, value)

    appointment_type.updated_at = utc_now()
    try:
        updated = type_repo.update(appointment_type)
    except AppointmentTypeNameTakenError as e:
        raise ConflictError(APPOINTMENT_TYPE_NAME_TAKEN) from e
    return _appointment_type_to_response(updated)


@router.delete(
    "/api/appointment-types/{appointment_type_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_appointment_type(
    appointment_type_id: str,
    ctx: TenantContext = Depends(get_tenant_context),
    type_repo: AppointmentTypeRepository = Depends(get_appointment_type_repository),
) -> None:
    """Delete an appointment type."""
    deleted = type_repo.delete(appointment_type_id, ctx.user_id)
    if not deleted:
        raise NotFoundError(f"Appointment type not found: {appointment_type_id}")
