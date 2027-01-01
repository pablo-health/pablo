# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Every clinician's calendar, and a summary per clinician.

* ``GET /api/practice/calendar?start=&end=``: every visit and group meeting
  in the window. A client is named only where the caller holds a grant. The
  owner and admins see every block; any other clinician sees what their
  level allows (``app.calendar_visibility``), and gets 403 at ``off`` unless
  they are covering for a colleague.
* ``GET /api/practice/summary?start=&end=&note_days=``: counts and sums per
  clinician, with no client identifiers; the owner's and admins' alone.
* ``GET /api/practice/clients``: every live client's name, date of birth,
  email and phone, and who sees them, for whoever schedules for the practice.

Staff and anyone outside the practice, a removed clinician included, get 403.
A window is at most 62 days.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from ..api_errors import ForbiddenError, UnprocessableEntityError
from ..auth.service import require_baa_acceptance
from ..calendar_visibility import (
    CalendarVisibility,
    clinician_view,
    covered_colleagues,
    level_of,
    mark_covered,
)
from ..db import get_db_session
from ..db.platform_models import PracticeRow
from ..db.practice_owner import is_owner_or_admin
from ..models import User  # noqa: TC001 — fastapi resolves the annotation at runtime
from ..models.audit import AuditAction, ResourceType
from ..models.audit_via import VIA_CALENDAR, VIA_LIST
from ..permissions.practice_roles import is_staff_here
from ..portal.clinicians import practice_clinicians
from ..practice_overview import CalendarBlock, clinician_names, read_calendar, read_summary
from ..repositories import PatientRepository  # noqa: TC001 — fastapi resolves the annotation
from ..services import AuditService, get_audit_service
from ..utcnow import utc_now
from ._calendar_of import scheduling_practice
from .patients import get_patient_repository
from .users import _resolve_practice_id_for

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

router = APIRouter(prefix="/api/practice", tags=["practice"])

MAX_WINDOW = timedelta(days=62)

Start = Annotated[datetime, Query(description="Window start, with a UTC offset.")]
End = Annotated[datetime, Query(description="Window end (exclusive), with a UTC offset.")]


class CalendarBlockResponse(BaseModel):
    #: ``None`` on a busy block.
    id: str | None
    #: ``appointment``, ``group`` or ``busy``.
    kind: str
    clinician_ids: list[str]
    start_at: datetime
    end_at: datetime
    status: str | None
    #: Set only for a client the caller holds a grant on.
    patient_id: str | None
    first_name: str | None
    last_name: str | None
    group_name: str | None
    #: The caller covers this visit's client, so may start its session.
    covered: bool


class CalendarClinicianResponse(BaseModel):
    clinician_id: str
    name: str | None


class PracticeCalendarResponse(BaseModel):
    blocks: list[CalendarBlockResponse]
    #: The clinicians whose calendars the caller sees, in the practice's order.
    clinicians: list[CalendarClinicianResponse]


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


class PracticeClientResponse(BaseModel):
    id: str
    first_name: str
    last_name: str
    date_of_birth: date | None
    email: str | None
    phone: str | None
    #: The clinicians holding a grant on the client, so a booking names one of them.
    clinician_ids: list[str]


class PracticeClientsResponse(BaseModel):
    clients: list[PracticeClientResponse]


@router.get("/calendar")
def get_practice_calendar(
    request: Request,
    start: Start,
    end: End,
    user: User = Depends(require_baa_acceptance),
    audit: AuditService = Depends(get_audit_service),
) -> PracticeCalendarResponse:
    """Every visit and group meeting in ``[start, end)``, as the caller may see them."""
    db = get_db_session()
    practice = _practice_of(db, user)
    whole = practice is not None and is_owner_or_admin(practice, user)
    if practice is None or (not whole and is_staff_here(user.id)):
        raise _not_admin()
    _check_window(start, end)
    shown = practice_clinicians(db, practice.schema_name)
    if whole:
        blocks = mark_covered(read_calendar(db, start, end), user.id)
    else:
        blocks, shown = _colleagues_view(db, user.id, start, end, shown)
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
    names = clinician_names(db, shown)
    return PracticeCalendarResponse(
        blocks=[CalendarBlockResponse.model_validate(b, from_attributes=True) for b in blocks],
        clinicians=[CalendarClinicianResponse(clinician_id=c, name=names.get(c)) for c in shown],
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


@router.get("/clients")
def get_practice_clients(
    request: Request,
    user: User = Depends(require_baa_acceptance),
    patients: PatientRepository = Depends(get_patient_repository),
    audit: AuditService = Depends(get_audit_service),
) -> PracticeClientsResponse:
    """The practice's client directory, by last then first name; nothing from the chart."""
    scheduling_practice(user)
    clients = sorted(
        patients.practice_directory(), key=lambda c: (c.last_name.lower(), c.first_name.lower())
    )
    audit.log_list_read(
        AuditAction.PATIENT_LISTED,
        user,
        request,
        screen="practice_client_directory",
        via=VIA_LIST,
        resource_type=ResourceType.PATIENT,
        records=[(c.id, c.id) for c in clients],
    )
    return PracticeClientsResponse(
        clients=[PracticeClientResponse.model_validate(c, from_attributes=True) for c in clients]
    )


def _viewer(user: User) -> tuple[Session, PracticeRow]:
    """The request's session and ``user``'s practice, if they own it or are its admin."""
    db = get_db_session()
    practice = _practice_of(db, user)
    if practice is None or not is_owner_or_admin(practice, user):
        raise _not_admin()
    return db, practice


def _colleagues_view(
    db: Session, user_id: str, start: datetime, end: datetime, clinicians: list[str]
) -> tuple[list[CalendarBlock], list[str]]:
    """What a clinician who is neither owner nor admin sees, and whose calendars those are."""
    level = level_of(db, user_id)
    covered = covered_colleagues(db, user_id)
    if level is CalendarVisibility.OFF:
        if not covered:
            raise ForbiddenError(
                "Seeing colleagues' calendars is turned off for you", code="CALENDAR_OFF"
            )
        clinicians = [c for c in clinicians if c in covered]
    return clinician_view(read_calendar(db, start, end), user_id, level, covered), clinicians


def _practice_of(db: Session, user: User) -> PracticeRow | None:
    practice_id = _resolve_practice_id_for(user)
    return None if practice_id is None else db.get(PracticeRow, practice_id)


def _not_admin() -> ForbiddenError:
    return ForbiddenError(
        "Only the practice owner or a practice admin can see the whole practice",
        code="NOT_PRACTICE_ADMIN",
    )


def _window_id(start: datetime, end: datetime) -> str:
    return f"{start.isoformat()}..{end.isoformat()}"


def _check_window(start: datetime, end: datetime) -> None:
    if start.tzinfo is None or end.tzinfo is None:
        raise UnprocessableEntityError("Give the start and end with a UTC offset.")
    if end <= start:
        raise UnprocessableEntityError("The window ends before it starts.")
    if end - start > MAX_WINDOW:
        raise UnprocessableEntityError("The window is longer than 62 days.")
