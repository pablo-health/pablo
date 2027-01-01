# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Working on another clinician's calendar, for whoever schedules for the practice.

A read or write of a colleague's calendar runs as that colleague
(:func:`acting_as`), so their availability rules, visit types and calendar
connection apply as if they had made it. The caller stays the actor in the
audit log, which the route must write after the block: the audit row's policy
admits only the armed user as its actor. What comes back for a colleague is
:class:`ColleagueAppointment`, never the whole record, which carries the chart.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel

from ..api_errors import ForbiddenError, NotFoundError
from ..db import get_db_session
from ..db.platform_models import PracticeRow
from ..portal.clinicians import practice_clinicians
from ..repositories.postgres.patient_clinicians import acting_as
from ..services.removed_appointments import can_schedule_for_practice
from ._appointment_response import to_response
from ._deps import practice_id_or_404

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ..models import User
    from ..models.scheduling import AppointmentResponse
    from ..repositories import UserRepository
    from ..scheduling_engine.models.appointment import Appointment


def scheduling_practice(user: User) -> PracticeRow:
    """The caller's practice, 403 unless they schedule for every clinician of it."""
    practice = get_db_session().get(PracticeRow, practice_id_or_404(user))
    if practice is None:
        raise NotFoundError("Practice not found", code="NO_PRACTICE")
    if not can_schedule_for_practice(practice, user):
        raise ForbiddenError(
            "Only someone who schedules for the practice can do this", code="NOT_PRACTICE_ADMIN"
        )
    return practice


def practice_clinician(clinician_id: str, user: User, users: UserRepository) -> User:
    """The practice's clinician *clinician_id*, for a caller who schedules for the practice.

    403 when the caller does not; 404 for anyone who is not one of its clinicians.
    """
    practice = scheduling_practice(user)
    clinician = users.get(clinician_id)
    if clinician is None or clinician_id not in practice_clinicians(
        get_db_session(), practice.schema_name
    ):
        raise NotFoundError("No clinician of this practice with that id", code="NO_CLINICIAN")
    return clinician


#: What a visit's clinician alone sets: what the note is drafted from, and how the visit went.
CLINICIAN_ONLY_FIELDS = frozenset({"notes", "note_type", "note_inputs", "status"})


def refuse_clinician_only_fields(updates: dict[str, object], clinician: User, user: User) -> None:
    """403 when an edit of a colleague's visit sets a field only its clinician sets."""
    if clinician is not user and not CLINICIAN_ONLY_FIELDS.isdisjoint(updates):
        raise ForbiddenError(
            "A visit's note and status are set by its clinician", code="NOT_YOUR_VISIT_FIELD"
        )


@contextmanager
def calendar_of(clinician_id: str | None, user: User, users: UserRepository) -> Iterator[User]:
    """The clinician whose calendar the block works on, the block running as them.

    No ``clinician_id``, or the caller's own, is the caller's calendar, as before.
    """
    if clinician_id is None or clinician_id == user.id:
        yield user
        return
    clinician = practice_clinician(clinician_id, user, users)
    with acting_as(get_db_session(), clinician.id):
        yield clinician


class ColleagueAppointment(BaseModel):
    """An appointment on a colleague's calendar: when, with whom and how, no chart."""

    id: str
    user_id: str
    patient_id: str
    patient_name: str | None
    title: str
    start_at: datetime
    end_at: datetime
    duration_minutes: int
    status: str
    session_type: str
    appointment_type_id: str | None
    pending_expires_at: datetime | None
    skipped: bool
    recurring_appointment_id: str | None
    video_link: str | None
    video_platform: str | None
    #: Set when the time comes from another calendar, so it is not moved in Pablo.
    outside_source: str | None
    warnings: list[str]


class ColleagueCalendar(BaseModel):
    data: list[ColleagueAppointment]
    total: int


def colleague_appointment(
    appt: Appointment, *, patient_name: str | None, warnings: list[str] | None = None
) -> ColleagueAppointment:
    return ColleagueAppointment(
        id=appt.id,
        user_id=appt.user_id,
        patient_id=appt.patient_id,
        patient_name=patient_name,
        title=appt.title,
        start_at=appt.start_at,
        end_at=appt.end_at,
        duration_minutes=appt.duration_minutes,
        status=appt.status,
        session_type=appt.session_type,
        appointment_type_id=appt.appointment_type_id,
        pending_expires_at=appt.pending_expires_at,
        skipped=appt.skipped,
        recurring_appointment_id=appt.recurring_appointment_id,
        video_link=appt.video_link,
        video_platform=appt.video_platform,
        outside_source=appt.outside_source,
        warnings=warnings or [],
    )


def calendar_answer(
    appt: Appointment,
    clinician: User,
    user: User,
    *,
    patient_name: str | None,
    warnings: list[str] | None = None,
) -> AppointmentResponse | ColleagueAppointment:
    """The whole record on the caller's own calendar, :class:`ColleagueAppointment` on another's."""
    if clinician.id == user.id:
        return to_response(appt, patient_name=patient_name, warnings=warnings)
    return colleague_appointment(appt, patient_name=patient_name, warnings=warnings)
