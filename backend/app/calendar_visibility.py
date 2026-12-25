# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""How much of colleagues' calendars a clinician sees, set by the owner or an admin.

``off``, ``availability`` (busy blocks; no row reads as this) or ``full``. Full
names a client only where the viewer already holds a grant. A live covering
grant names that client at any level, and at ``off`` shows the covered
colleague's calendar alone. The owner and admins see the whole practice
regardless (``app.routes.practice_overview``).
"""

from __future__ import annotations

from dataclasses import replace
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import select

from .db.calendar_visibility_models import ClinicianCalendarVisibilityRow
from .db.models import ClinicianAwayPeriodRow, PatientClinicianRow
from .permissions.clinician_roles import ClinicianRole, roles_held
from .practice_overview import CalendarBlock
from .repositories.postgres._grants import grant_in_force

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session


class CalendarVisibility(StrEnum):
    OFF = "off"
    AVAILABILITY = "availability"
    FULL = "full"


def levels(session: Session) -> dict[str, CalendarVisibility]:
    """Every clinician with a stored level; anyone missing is ``availability``."""
    rows = session.execute(
        select(ClinicianCalendarVisibilityRow.user_id, ClinicianCalendarVisibilityRow.level)
    )
    return {str(user_id): CalendarVisibility(level) for user_id, level in rows}


def level_of(session: Session, user_id: str) -> CalendarVisibility:
    row = session.get(ClinicianCalendarVisibilityRow, user_id)
    return CalendarVisibility.AVAILABILITY if row is None else CalendarVisibility(row.level)


def set_level(
    session: Session, user_id: str, level: CalendarVisibility, *, by: str, at: datetime
) -> CalendarVisibility:
    """Store ``level`` for ``user_id``; returns the level it replaced."""
    row = session.get(ClinicianCalendarVisibilityRow, user_id)
    old = CalendarVisibility.AVAILABILITY if row is None else CalendarVisibility(row.level)
    if row is None:
        session.add(
            ClinicianCalendarVisibilityRow(
                user_id=user_id, level=level.value, granted_by=by, granted_at=at
            )
        )
    else:
        row.level, row.granted_by, row.granted_at = level.value, by, at
    session.flush()
    return old


def covered_colleagues(session: Session, user_id: str) -> set[str]:
    """The clinicians whose away period ``user_id`` covers now, by a grant in force."""
    rows = session.execute(
        select(ClinicianAwayPeriodRow.user_id)
        .join(PatientClinicianRow, PatientClinicianRow.away_period_id == ClinicianAwayPeriodRow.id)
        .where(
            PatientClinicianRow.user_id == user_id,
            PatientClinicianRow.role == ClinicianRole.COVERING.value,
            grant_in_force(),
        )
        .distinct()
    )
    return {str(colleague) for colleague in rows.scalars()}


def busy(block: CalendarBlock) -> CalendarBlock:
    """The block as a time someone is taken: who and when, nothing else."""
    return CalendarBlock(
        id=None,
        kind="busy",
        clinician_ids=block.clinician_ids,
        start_at=block.start_at,
        end_at=block.end_at,
        status=None,
    )


def mark_covered(blocks: list[CalendarBlock], viewer_id: str) -> list[CalendarBlock]:
    """``blocks``, with ``covered`` set on each whose client the viewer covers now."""
    held = roles_held(viewer_id, {b.patient_id for b in blocks if b.patient_id is not None})
    covering = {pid for pid, role in held.items() if role is ClinicianRole.COVERING}
    return [replace(b, covered=True) if b.patient_id in covering else b for b in blocks]


def clinician_view(
    blocks: list[CalendarBlock],
    viewer_id: str,
    level: CalendarVisibility,
    covered: set[str],
) -> list[CalendarBlock]:
    """What a clinician who is neither owner nor admin sees of the practice calendar.

    Their own blocks as they are; a colleague's block named only for a client
    the viewer covers, or at ``full`` where the read already named it; every
    other block busy. At ``off`` only the colleagues in ``covered``.
    """
    full, off = level is CalendarVisibility.FULL, level is CalendarVisibility.OFF
    shown: list[CalendarBlock] = []
    for block in mark_covered(blocks, viewer_id):
        if off and not covered.intersection(block.clinician_ids):
            continue
        own = not off and viewer_id in block.clinician_ids
        named = block.patient_id is not None and (full or block.covered)
        shown.append(block if own or named else busy(block))
    return shown
