# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A visit's billing codes and any open billing question signing left on it.

The visit's own clinician sets them, answering the question or choosing other codes
by hand, and so does anyone who bills for the practice (``visit_codes_billed``).
Neither unlocks the note, and both carry codes, never note text.
"""

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, field_validator, model_validator

from ..api_errors import ConflictError, NotFoundError
from ..auth.service import require_active_subscription, require_baa_acceptance
from ..claims.visit_coding import (
    CHOSEN_FIELDS,
    VisitCodes,
    VisitCoding,
    get_visit_coding,
    read_visit_codes,
)
from ..models import User
from ..models.audit import AuditAction
from ..models.validators import normalize_service_code
from ..notes.mdm import ADD_ON_CODES, EM_CODES
from ..permissions.clinician_roles import ClinicianAction, for_client, require_visit_coding
from ..scheduling_engine.models.appointment import Appointment
from ..scheduling_engine.services.scheduling import AppointmentNotFoundError, SchedulingService
from ..services import AuditService, get_audit_service
from ..utcnow import utc_now
from .scheduling import get_scheduling_service
from .visit_codes_billed import VisitCodesResponse, colleague_visit_billed, set_billed_codes

router = APIRouter(tags=["scheduling"], dependencies=[Depends(require_active_subscription)])


class VisitCodesRequest(BaseModel):
    service_code: str = Field(min_length=1, max_length=10)
    add_on_code: str | None = None
    """A psychotherapy add-on, or ``None`` for no add-on."""

    @field_validator("service_code")
    @classmethod
    def _normalized(cls, v: str) -> str:
        code = normalize_service_code(v)
        if code is None:
            raise ValueError("Enter a service code")
        return code

    @model_validator(mode="after")
    def _add_on_rides_on_em(self) -> "VisitCodesRequest":
        if self.add_on_code is None:
            return self
        if self.add_on_code not in ADD_ON_CODES:
            raise ValueError("The add-on must be 90833, 90836 or 90838")
        if self.service_code not in EM_CODES:
            raise ValueError("A psychotherapy add-on is billed only with an E/M code")
        return self


def _seen(appointment_id: str, user: User, service: SchedulingService) -> Appointment | None:
    try:
        return service.get_appointment(appointment_id, user.id)
    except AppointmentNotFoundError:
        return None


def _visit(appointment_id: str, visit: Appointment | None) -> Appointment:
    if visit is None:
        raise NotFoundError(f"Appointment not found: {appointment_id}")
    return visit


def _codes(appointment_id: str) -> VisitCodes:
    codes = read_visit_codes(appointment_id)
    if codes is None:
        raise NotFoundError(f"Appointment not found: {appointment_id}")
    return codes


@router.get("/api/appointments/{appointment_id}/billing-codes")
def get_visit_codes(
    appointment_id: str,
    request: Request,
    user: User = Depends(require_baa_acceptance),
    service: SchedulingService = Depends(get_scheduling_service),
    audit: AuditService = Depends(get_audit_service),
) -> VisitCodesResponse:
    """The visit's codes and open question, for anyone who can see the visit or bills."""
    seen = _seen(appointment_id, user, service)
    if (seen is None or seen.user_id != user.id) and (
        billed := colleague_visit_billed(appointment_id, user)
    ):
        audit.log_appointment_action(
            AuditAction.APPOINTMENT_VIEWED, user, request, billed.id, patient_id=billed.patient_id
        )
        return VisitCodesResponse.of(billed.codes, may_choose=True)
    visit = _visit(appointment_id, seen)
    codes = _codes(appointment_id)
    audit.log_appointment_action(
        AuditAction.APPOINTMENT_VIEWED, user, request, visit.id, patient_id=visit.patient_id
    )
    own = visit.user_id == user.id
    may_code = own and for_client(user, visit.patient_id).may(ClinicianAction.CODE_VISIT)
    return VisitCodesResponse.of(codes, may_choose=may_code)


@router.put("/api/appointments/{appointment_id}/billing-codes")
def set_visit_codes(
    appointment_id: str,
    body: VisitCodesRequest,
    request: Request,
    user: User = Depends(require_baa_acceptance),
    service: SchedulingService = Depends(get_scheduling_service),
    visit_coding: VisitCoding = Depends(get_visit_coding),
    audit: AuditService = Depends(get_audit_service),
) -> VisitCodesResponse:
    """Set the visit's codes, closing any open question. Two saves at once: the last one wins."""
    seen = _seen(appointment_id, user, service)
    if (seen is None or seen.user_id != user.id) and (
        billed := colleague_visit_billed(appointment_id, user)
    ):
        return set_billed_codes(billed, body.service_code, body.add_on_code, user, request, audit)
    visit = _visit(appointment_id, seen)
    require_visit_coding(user, visit, {"service_code"})
    codes = visit_coding.write_chosen(visit.id, body.service_code, body.add_on_code, utc_now())
    if codes is None:
        raise ConflictError("The note is unlocked; sign it again first")
    audit.log_appointment_action(
        AuditAction.APPOINTMENT_UPDATED,
        user,
        request,
        visit.id,
        patient_id=visit.patient_id,
        changes={"changed_fields": sorted(CHOSEN_FIELDS)},
    )
    return VisitCodesResponse.of(codes, may_choose=True)
