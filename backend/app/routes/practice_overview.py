# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Every clinician's calendar, and a summary per clinician, for the owner and admins.

* ``GET /api/practice/calendar?start=&end=``: every visit and group meeting
  in the window. A client is named only where the caller holds a grant.
* ``GET /api/practice/summary?start=&end=&note_days=``: counts and sums per
  clinician, with no client identifiers.

Anyone else, a clinician removed from the practice included, gets 403. A
window is at most 62 days.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from ..api_errors import ForbiddenError, UnprocessableEntityError
from ..auth.service import require_baa_acceptance
from ..db import get_db_session
from ..db.platform_models import PracticeRow
from ..db.practice_owner import is_owner_or_admin
from ..models import User  # noqa: TC001 — fastapi resolves the annotation at runtime
from ..models.audit import AuditAction, ResourceType
from ..models.audit_via import VIA_CALENDAR
from ..practice_overview import read_calendar, read_summary
from ..services import AuditService, get_audit_service
from ..utcnow import utc_now
from .users import _resolve_practice_id_for

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

router = APIRouter(prefix="/api/practice", tags=["practice"])

MAX_WINDOW = timedelta(days=62)

Start = Annotated[datetime, Query(description="Window start, with a UTC offset.")]
End = Annotated[datetime, Query(description="Window end (exclusive), with a UTC offset.")]


class CalendarBlockResponse(BaseModel):
    id: str
    #: ``appointment`` or ``group``.
    kind: str
    clinician_ids: list[str]
    start_at: datetime
    end_at: datetime
    status: str
    #: Set only for a client the caller holds a grant on.
    patient_id: str | None
    first_name: str | None
    last_name: str | None
    group_name: str | None


class PracticeCalendarResponse(BaseModel):
    blocks: list[CalendarBlockResponse]


class ClinicianSummaryResponse(BaseModel):
    clinician_id: str
    name: str | None
    active_clients: int
    sessions: int
    group_sessions: int
    unfinalized_notes: int
    open_claims: int
    denied_claims: int
    collected_cents: int
    insurance_paid_cents: int


class PracticeSummaryResponse(BaseModel):
    clinicians: list[ClinicianSummaryResponse]
    unattributed_collected_cents: int


@router.get("/calendar")
def get_practice_calendar(
    request: Request,
    start: Start,
    end: End,
    user: User = Depends(require_baa_acceptance),
    audit: AuditService = Depends(get_audit_service),
) -> PracticeCalendarResponse:
    """Every clinician's visits and group meetings in ``[start, end)``."""
    db, _practice = _viewer(user)
    _check_window(start, end)
    blocks = read_calendar(db, start, end)
    named = sorted({b.patient_id for b in blocks if b.patient_id is not None})
    audit.log(
        AuditAction.PRACTICE_OVERVIEW_VIEWED,
        user,
        request,
        resource_type=ResourceType.PRACTICE,
        resource_id=f"calendar:{_window_id(start, end)}",
        changes={"block_count": len(blocks), "named_patient_ids": named},
        via=VIA_CALENDAR,
    )
    return PracticeCalendarResponse(
        blocks=[CalendarBlockResponse.model_validate(b, from_attributes=True) for b in blocks]
    )


@router.get("/summary")
def get_practice_summary(
    request: Request,
    start: Start,
    end: End,
    note_days: Annotated[int, Query(ge=0, le=365)] = 3,
    user: User = Depends(require_baa_acceptance),
    audit: AuditService = Depends(get_audit_service),
) -> PracticeSummaryResponse:
    """Per clinician: caseload, sessions, notes unsigned after ``note_days``, claims, money."""
    db, practice = _viewer(user)
    _check_window(start, end)
    summary = read_summary(db, practice, start, end, utc_now() - timedelta(days=note_days))
    audit.log(
        AuditAction.PRACTICE_OVERVIEW_VIEWED,
        user,
        request,
        resource_type=ResourceType.PRACTICE,
        resource_id=f"summary:{_window_id(start, end)}",
        changes={"note_days": note_days},
    )
    return PracticeSummaryResponse.model_validate(summary, from_attributes=True)


def _viewer(user: User) -> tuple[Session, PracticeRow]:
    """The request's session and ``user``'s practice, if they own it or are its admin."""
    db = get_db_session()
    practice_id = _resolve_practice_id_for(user)
    practice = None if practice_id is None else db.get(PracticeRow, practice_id)
    if practice is None or not is_owner_or_admin(practice, user):
        raise ForbiddenError(
            "Only the practice owner or a practice admin can see the whole practice",
            code="NOT_PRACTICE_ADMIN",
        )
    return db, practice


def _window_id(start: datetime, end: datetime) -> str:
    return f"{start.isoformat()}..{end.isoformat()}"


def _check_window(start: datetime, end: datetime) -> None:
    if start.tzinfo is None or end.tzinfo is None:
        raise UnprocessableEntityError("Give the start and end with a UTC offset.")
    if end <= start:
        raise UnprocessableEntityError("The window ends before it starts.")
    if end - start > MAX_WINDOW:
        raise UnprocessableEntityError("The window is longer than 62 days.")
