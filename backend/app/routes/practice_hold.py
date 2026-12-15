# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Practice hold routes: a member's notice read, and an operator's hold and release."""

from datetime import datetime

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..api_errors import BadRequestError, ConflictError, NotFoundError
from ..auth.service import get_current_user_no_mfa, require_admin_hardware_key
from ..db import get_db_session
from ..models import User
from ..practice_hold import (
    HOLD_STATUS_PATH,
    PRACTICE_HOLD_STATE,
    HoldConflictError,
    PracticeHold,
    PracticeHoldError,
    PracticeNotFoundError,
    active_hold,
    place_hold,
    release_hold,
)
from ..services.platform_audit_service import PlatformAuditService, get_platform_audit_service

router = APIRouter(tags=["practice-hold"])


class PracticeHoldNotice(BaseModel):
    """What a signed-in member's practice hold says to them."""

    on_hold: bool
    message: str | None = None


class PracticeHoldResponse(BaseModel):
    """An operator's view of a hold."""

    id: str
    practice_id: str
    reason: str
    message: str
    later_message: str | None
    later_after_business_days: int | None
    current_message: str
    held_at: datetime
    held_by: str


class PlaceHoldRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)
    message: str | None = Field(default=None, min_length=1, max_length=2000)
    later_message: str | None = Field(default=None, min_length=1, max_length=2000)
    later_after_business_days: int | None = Field(default=None, ge=1, le=60)


class ReleaseHoldRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)


def _response(hold: PracticeHold) -> PracticeHoldResponse:
    return PracticeHoldResponse(
        id=hold.id,
        practice_id=hold.practice_id,
        reason=hold.reason,
        message=hold.message,
        later_message=hold.later_message,
        later_after_business_days=hold.later_after_business_days,
        current_message=hold.current_message(),
        held_at=hold.held_at,
        held_by=hold.held_by,
    )


def _api_error(exc: PracticeHoldError) -> Exception:
    if isinstance(exc, PracticeNotFoundError):
        return NotFoundError(str(exc))
    if isinstance(exc, HoldConflictError):
        return ConflictError(str(exc))
    return BadRequestError(str(exc))


@router.get(
    HOLD_STATUS_PATH,
    response_model=PracticeHoldNotice,
    dependencies=[Depends(get_current_user_no_mfa)],
)
def get_practice_hold_notice(request: Request) -> PracticeHoldNotice:
    """Whether the caller's practice is on hold, and the message to show them.

    Read from what the request middleware found for this request's practice,
    so it answers the same as the 403 every other route gives.
    """
    message: str | None = getattr(request.state, PRACTICE_HOLD_STATE, None)
    return PracticeHoldNotice(on_hold=message is not None, message=message)


@router.get(
    "/api/admin/practices/{practice_id}/hold",
    response_model=PracticeHoldResponse,
    dependencies=[Depends(require_admin_hardware_key)],
)
def get_practice_hold(
    practice_id: str, session: Session = Depends(get_db_session)
) -> PracticeHoldResponse:
    """The practice's active hold; 404 when it has none."""
    hold = active_hold(session, practice_id)
    if hold is None:
        raise NotFoundError(f"Practice {practice_id} is not on hold.")
    return _response(hold)


@router.post(
    "/api/admin/practices/{practice_id}/hold",
    response_model=PracticeHoldResponse,
    status_code=status.HTTP_201_CREATED,
)
def hold_practice(
    practice_id: str,
    body: PlaceHoldRequest,
    request: Request,
    admin: User = Depends(require_admin_hardware_key),
    session: Session = Depends(get_db_session),
    audit: PlatformAuditService = Depends(get_platform_audit_service),
) -> PracticeHoldResponse:
    """Hold the practice: its members see the message instead of the app."""
    try:
        hold = place_hold(
            session,
            practice_id,
            reason=body.reason,
            by=admin.id,
            audit=audit,
            message=body.message,
            later_message=body.later_message,
            later_after_business_days=body.later_after_business_days,
            request=request,
        )
    except PracticeHoldError as exc:
        raise _api_error(exc) from exc
    return _response(hold)


@router.post("/api/admin/practices/{practice_id}/hold/release", response_model=PracticeHoldResponse)
def release_practice_hold(
    practice_id: str,
    body: ReleaseHoldRequest,
    request: Request,
    admin: User = Depends(require_admin_hardware_key),
    session: Session = Depends(get_db_session),
    audit: PlatformAuditService = Depends(get_platform_audit_service),
) -> PracticeHoldResponse:
    """Release the practice's hold; its members have the app back at once."""
    try:
        hold = release_hold(
            session, practice_id, reason=body.reason, by=admin.id, audit=audit, request=request
        )
    except PracticeHoldError as exc:
        raise _api_error(exc) from exc
    return _response(hold)
