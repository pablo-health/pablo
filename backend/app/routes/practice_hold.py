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
    HOLD_VERIFY_PATH,
    PRACTICE_HOLD_STATE,
    HoldConflictError,
    PracticeHold,
    PracticeHoldError,
    PracticeNotFoundError,
    active_hold,
    place_hold,
    release_hold,
)
from ..practice_hold_verification import (
    HoldVerificationError,
    hold_verifier,
    verify_and_release,
)
from ..services.platform_audit_service import PlatformAuditService, get_platform_audit_service

router = APIRouter(tags=["practice-hold"])


class HoldVerificationFieldOut(BaseModel):
    name: str
    label: str
    options: list[str] | None = None
    max_length: int


class PracticeHoldNotice(BaseModel):
    """What a signed-in member's practice hold says to them.

    ``verification`` lists the form's fields when they may release it themselves.
    """

    on_hold: bool
    message: str | None = None
    verification: list[HoldVerificationFieldOut] | None = None


class HoldVerifyRequest(BaseModel):
    values: dict[str, str] = Field(max_length=20)


class HoldVerifyResponse(BaseModel):
    released: bool
    message: str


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
    self_service: bool


class PlaceHoldRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)
    message: str | None = Field(default=None, min_length=1, max_length=2000)
    later_message: str | None = Field(default=None, min_length=1, max_length=2000)
    later_after_business_days: int | None = Field(default=None, ge=1, le=60)
    self_service: bool = False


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
        self_service=hold.self_service,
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
    hold: PracticeHold | None = getattr(request.state, PRACTICE_HOLD_STATE, None)
    if hold is None:
        return PracticeHoldNotice(on_hold=False)
    verifier = hold_verifier(hold)
    return PracticeHoldNotice(
        on_hold=True,
        message=hold.current_message(),
        verification=None
        if verifier is None
        else [
            HoldVerificationFieldOut(
                name=field.name,
                label=field.label,
                options=None if field.options is None else list(field.options),
                max_length=field.max_length,
            )
            for field in verifier.fields
        ],
    )


@router.post(HOLD_VERIFY_PATH, response_model=HoldVerifyResponse)
def verify_practice_hold(
    body: HoldVerifyRequest,
    request: Request,
    user: User = Depends(get_current_user_no_mfa),
    session: Session = Depends(get_db_session),
    audit: PlatformAuditService = Depends(get_platform_audit_service),
) -> HoldVerifyResponse:
    """The member's self-service step: a yes from the verifier releases the hold at once."""
    hold: PracticeHold | None = getattr(request.state, PRACTICE_HOLD_STATE, None)
    if hold is None:
        raise ConflictError("Your practice is not on hold.")
    try:
        result = verify_and_release(
            session, hold, user_id=user.id, values=body.values, audit=audit, request=request
        )
    except HoldVerificationError as exc:
        raise BadRequestError(str(exc)) from exc
    return HoldVerifyResponse(released=result.released, message=result.message)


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
            self_service=body.self_service,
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
