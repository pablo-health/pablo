# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""How much of colleagues' calendars each clinician sees (``app.calendar_visibility``).

* ``GET /api/practice/calendar-visibility`` — every clinician of the practice
  and their level.
* ``PUT /api/practice/calendar-visibility/{user_id}`` — set one clinician's level.

Both are the practice owner's and its admins' (``_get_own_practice_as_admin``);
the practice is the caller's own. The owner and admins see the whole practice
whatever their level. A change is audited with the old and new level.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from ..api_errors import NotFoundError
from ..auth.service import require_active_subscription
from ..calendar_visibility import CalendarVisibility, levels, set_level
from ..db import get_db_session
from ..db.platform_models import PracticeRow  # noqa: TC001 — annotation used at runtime
from ..db.practice_owner import is_owner
from ..models import User  # noqa: TC001 — fastapi resolves the annotation at runtime
from ..models.audit import AuditAction, ResourceType
from ..portal.clinicians import practice_clinicians
from ..repositories import (
    PracticeAdminRepository,
    UserRepository,
    get_practice_admin_repository,
    get_user_repository,
)
from ..services import AuditService, get_audit_service
from ..utcnow import utc_now
from .users import _get_own_practice_as_admin

router = APIRouter(prefix="/api/practice/calendar-visibility", tags=["practice"])


class ClinicianCalendarVisibility(BaseModel):
    user_id: str
    name: str | None
    email: str
    level: CalendarVisibility
    #: The owner or an admin: sees every calendar whatever ``level`` says.
    sees_whole_practice: bool


class CalendarVisibilityResponse(BaseModel):
    clinicians: list[ClinicianCalendarVisibility]


class SetCalendarVisibilityRequest(BaseModel):
    level: CalendarVisibility


def _response(
    practice: PracticeRow, users: UserRepository, admins: PracticeAdminRepository
) -> CalendarVisibilityResponse:
    db = get_db_session()
    stored, admin_ids = levels(db), admins.list_admin_ids()
    found = []
    for user_id in practice_clinicians(db, practice.schema_name):
        member = users.get(user_id)
        if member is not None:
            found.append(
                ClinicianCalendarVisibility(
                    user_id=member.id,
                    name=member.name,
                    email=member.email,
                    level=stored.get(member.id, CalendarVisibility.AVAILABILITY),
                    sees_whole_practice=is_owner(practice, member) or member.id in admin_ids,
                )
            )
    found.sort(key=lambda c: (c.name or c.email).lower())
    return CalendarVisibilityResponse(clinicians=found)


@router.get("")
def list_calendar_visibility(
    user: User = Depends(require_active_subscription),
    users: UserRepository = Depends(get_user_repository),
    admins: PracticeAdminRepository = Depends(get_practice_admin_repository),
) -> CalendarVisibilityResponse:
    """Every clinician of the practice and how much of colleagues' calendars they see."""
    return _response(_get_own_practice_as_admin(user), users, admins)


@router.put("/{user_id}")
def set_calendar_visibility(
    user_id: str,
    body: SetCalendarVisibilityRequest,
    http_request: Request,
    user: User = Depends(require_active_subscription),
    users: UserRepository = Depends(get_user_repository),
    admins: PracticeAdminRepository = Depends(get_practice_admin_repository),
    audit: AuditService = Depends(get_audit_service),
) -> CalendarVisibilityResponse:
    """Set one clinician's level. Setting the level they already have changes nothing."""
    practice = _get_own_practice_as_admin(user)
    db = get_db_session()
    if user_id not in practice_clinicians(db, practice.schema_name):
        raise NotFoundError("No clinician with that id in this practice", code="NOT_A_CLINICIAN")
    old = set_level(db, user_id, body.level, by=user.id, at=utc_now())
    if old is not body.level:
        audit.log(
            AuditAction.CALENDAR_VISIBILITY_CHANGED,
            user,
            http_request,
            resource_type=ResourceType.PRACTICE,
            resource_id=practice.id,
            changes={"user_id": user_id, "old": old.value, "new": body.level.value},
        )
    return _response(practice, users, admins)
