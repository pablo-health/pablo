# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The whole practice at a glance, for its owner and admins: every clinician's
calendar, and counts per clinician.

Visits, notes, claims and payments are read past the row policies through
``practice_calendar`` and ``practice_clinician_summary``
(``app.db.practice_directory``). Group meetings need no such read: their own
policy already shows them to the owner and admins. The caller must pass
``is_owner_or_admin`` first; these functions do not check it again.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlalchemy import select, text

from .claims.watchdog import OPEN_STATES
from .db.group_session_models import GroupLeaderRow, GroupRow, GroupSessionRow
from .db.platform_models import PlatformUserRow
from .db.practice_directory import CALENDAR_FUNCTION, SUMMARY_FUNCTION
from .models.enums import SessionStatus
from .notes.builtin import NEVER_SIGNED_NOTE_TYPES
from .payments.balance import COLLECTED_KINDS, MONEY_ARRIVED
from .portal.clinicians import practice_clinicians
from .scheduling_engine.models.appointment import AppointmentStatus

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

    from .db.platform_models import PracticeRow

#: A visit that happened or is booked to; pending, cancelled and no-show are not sessions.
_SESSION_STATUSES = frozenset({AppointmentStatus.CONFIRMED, AppointmentStatus.COMPLETED})
#: The grants that put a client on a clinician's caseload; covering and supervising do not.
_CASELOAD_ROLES = frozenset({"primary", "co_treating"})
_DENIED = "denied"


@dataclass(frozen=True)
class CalendarBlock:
    """One visit or group meeting, or a ``busy`` block standing for one.

    The client fields are set only for a client the caller holds a grant on.
    A busy block carries only who and when (``app.calendar_visibility``).
    """

    id: str | None
    kind: str
    clinician_ids: list[str]
    start_at: datetime
    end_at: datetime
    status: str | None
    patient_id: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    group_name: str | None = None
    #: The caller covers this visit's client, so may start its session.
    covered: bool = False


def read_calendar(db: Session, start: datetime, end: datetime) -> list[CalendarBlock]:
    """Every live visit and group meeting overlapping ``[start, end)``, by start time.

    A group meets as one block, whatever its size, with each of its leaders.
    """
    # nosemgrep: avoid-sqlalchemy-text -- a constant function name; values are bound
    statement = text(f"SELECT * FROM {CALENDAR_FUNCTION}(:start, :end)")  # noqa: S608 — a constant
    blocks = [
        CalendarBlock(
            id=str(row.appointment_id),
            kind="appointment",
            clinician_ids=[str(row.clinician_id)],
            start_at=row.start_at,
            end_at=row.end_at,
            status=row.status,
            patient_id=None if row.patient_id is None else str(row.patient_id),
            first_name=row.first_name,
            last_name=row.last_name,
        )
        for row in db.execute(statement, {"start": start, "end": end})
    ]
    leaders = _leaders(db)
    meetings = db.execute(
        select(GroupSessionRow, GroupRow.name)
        .join(GroupRow, GroupRow.id == GroupSessionRow.group_id)
        .where(
            GroupSessionRow.start_at < end,
            GroupSessionRow.end_at > start,
            GroupSessionRow.status != "cancelled",
        )
    )
    blocks.extend(
        CalendarBlock(
            id=meeting.id,
            kind="group",
            clinician_ids=leaders.get(meeting.group_id, []),
            start_at=meeting.start_at,
            end_at=meeting.end_at,
            status=meeting.status,
            group_name=name,
        )
        for meeting, name in meetings
    )
    return sorted(blocks, key=lambda b: (b.start_at, b.id))


def clinician_names(db: Session, ids: list[str]) -> dict[str, str | None]:
    """Each clinician's name, from the platform's users."""
    rows = db.execute(
        select(PlatformUserRow.id, PlatformUserRow.name).where(PlatformUserRow.id.in_(ids))
    )
    return dict(rows.tuples().all())


@dataclass
class ClinicianSummary:
    """One clinician's counts and sums. No client is named or identified."""

    clinician_id: str
    name: str | None
    active_clients: int = 0
    sessions: int = 0
    group_sessions: int = 0
    unfinalized_notes: int = 0
    open_claims: int = 0
    denied_claims: int = 0
    collected_cents: int = 0
    insurance_paid_cents: int = 0


@dataclass
class PracticeSummary:
    clinicians: list[ClinicianSummary] = field(default_factory=list)
    #: Client payments in the window that hang off no visit or claim.
    unattributed_collected_cents: int = 0


def read_summary(
    db: Session, practice: PracticeRow, start: datetime, end: datetime, stale_before: datetime
) -> PracticeSummary:
    """Per clinician in the practice, a row even when every count is zero.

    Sessions and money are those in ``[start, end)``. Active clients, open and
    denied claims are as they stand now. A note counts as unfinalized when its
    session is older than ``stale_before`` and it still awaits a signature.
    """
    ids = practice_clinicians(db, practice.schema_name)
    names = clinician_names(db, ids)
    rows = {i: ClinicianSummary(clinician_id=i, name=names.get(i)) for i in ids}
    summary = PracticeSummary(
        clinicians=sorted(rows.values(), key=lambda r: ((r.name or "").lower(), r.clinician_id))
    )

    # nosemgrep: avoid-sqlalchemy-text -- a constant function name; values are bound
    statement = text(f"SELECT * FROM {SUMMARY_FUNCTION}(:start, :end, :stale)")  # noqa: S608 — a constant
    for tally in db.execute(statement, {"start": start, "end": end, "stale": stale_before}):
        if tally.clinician_id is None:
            if _collected(tally.measure, tally.kind, tally.status):
                summary.unattributed_collected_cents += int(tally.amount)
        elif (row := rows.get(str(tally.clinician_id))) is not None:
            _add(row, tally.measure, tally.kind, tally.status, int(tally.amount))

    leaders = _leaders(db)
    led = db.execute(
        select(GroupSessionRow.group_id).where(
            GroupSessionRow.start_at >= start,
            GroupSessionRow.start_at < end,
            GroupSessionRow.status != "cancelled",
        )
    ).scalars()
    for group_id in led:
        for leader in leaders.get(group_id, []):
            if leader in rows:
                rows[leader].group_sessions += 1
    return summary


def _add(
    row: ClinicianSummary, measure: str, kind: str | None, status: str | None, amount: int
) -> None:
    """Fold one tally from ``practice_clinician_summary`` into ``row``."""
    if measure == "active_clients" and kind in _CASELOAD_ROLES:
        row.active_clients += amount
    elif measure == "sessions" and status in _SESSION_STATUSES:
        row.sessions += amount
    elif (
        measure == "unfinalized_notes"
        and kind not in NEVER_SIGNED_NOTE_TYPES
        and status != SessionStatus.IMPORTED
    ):
        row.unfinalized_notes += amount
    elif measure == "claims" and status == _DENIED:
        row.denied_claims += amount
    elif measure == "claims" and status in OPEN_STATES:
        row.open_claims += amount
    elif measure == "insurance_paid_cents":
        row.insurance_paid_cents += amount
    elif _collected(measure, kind, status):
        row.collected_cents += amount


def _collected(measure: str, kind: str | None, status: str | None) -> bool:
    """Money a client handed over, as the ledger counts it (``app.payments.balance``)."""
    return measure == "charges" and kind in COLLECTED_KINDS and status in MONEY_ARRIVED


def _leaders(db: Session) -> dict[str, list[str]]:
    """Each group's leaders, lead first."""
    leaders: dict[str, list[str]] = defaultdict(list)
    for group_id, user_id in db.execute(
        select(GroupLeaderRow.group_id, GroupLeaderRow.user_id).order_by(
            GroupLeaderRow.group_id, GroupLeaderRow.role.desc(), GroupLeaderRow.user_id
        )
    ):
        leaders[group_id].append(user_id)
    return leaders
