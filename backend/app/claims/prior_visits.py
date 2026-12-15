# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""When the practice last saw a client before a date of service.

"Seen" is a completed appointment or a signed note, held by any clinician in
the practice, in the three years before the date. It is read through the
caller's row policies, which admit every visit and session of a client the
caller holds a grant on, so a caller with no grant reads nothing.
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import TYPE_CHECKING

from sqlalchemy import func, select

from ..db.models import AppointmentRow, NoteRow, TherapySessionRow
from ..scheduling_engine.models.appointment import AppointmentStatus

if TYPE_CHECKING:
    from datetime import tzinfo

    from sqlalchemy.orm import Session

#: How far back a visit makes a client established with the practice.
LOOKBACK_YEARS = 3


def lookback_window(service_date: date, timezone: tzinfo) -> tuple[datetime, datetime]:
    """From the start of the same day three years earlier to the start of ``service_date``.

    Days are the practice's calendar days in ``timezone``; 29 February looks
    back to the 28th. A visit on the date of service is outside the window: it
    may be the visit being billed.
    """
    year = service_date.year - LOOKBACK_YEARS
    try:
        first = service_date.replace(year=year)
    except ValueError:
        first = service_date.replace(year=year, day=28)
    return (
        datetime.combine(first, time.min, timezone),
        datetime.combine(service_date, time.min, timezone),
    )


def last_seen_before(
    db: Session, patient_id: str, service_date: date, timezone: tzinfo
) -> date | None:
    """The latest day in :func:`lookback_window` the client was seen, or ``None``."""
    since, before = lookback_window(service_date, timezone)
    visit = select(func.max(AppointmentRow.start_at)).where(
        AppointmentRow.patient_id == patient_id,
        AppointmentRow.status == AppointmentStatus.COMPLETED.value,
        AppointmentRow.start_at >= since,
        AppointmentRow.start_at < before,
    )
    note_date = func.coalesce(TherapySessionRow.session_date, NoteRow.finalized_at)
    note = (
        select(func.max(note_date))
        .select_from(NoteRow)
        .outerjoin(TherapySessionRow, TherapySessionRow.id == NoteRow.session_id)
        .where(
            NoteRow.patient_id == patient_id,
            NoteRow.finalized_at.is_not(None),
            NoteRow.deleted_at.is_(None),
            NoteRow.session_id.is_(None) | TherapySessionRow.deleted_at.is_(None),
            note_date >= since,
            note_date < before,
        )
    )
    found = [when for when in (db.scalar(visit), db.scalar(note)) if when is not None]
    return max(found).astimezone(timezone).date() if found else None
