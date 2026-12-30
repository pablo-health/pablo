# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Working on another clinician's calendar, for whoever schedules for the practice.

A read or write of a colleague's calendar runs as that colleague
(:func:`acting_as`), so their availability rules, visit types and calendar
connection apply as if they had made it. The caller stays the actor in the
audit log, which the route must write after the block: the audit row's policy
admits only the armed user as its actor.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from ..api_errors import ForbiddenError, NotFoundError
from ..db import get_db_session
from ..db.platform_models import PracticeRow
from ..portal.clinicians import practice_clinicians
from ..repositories.postgres.patient_clinicians import acting_as
from ..services.removed_appointments import can_schedule_for_practice
from ._deps import practice_id_or_404

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ..models import User
    from ..repositories import UserRepository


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
