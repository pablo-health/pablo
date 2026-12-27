# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A removed clinician's upcoming appointments, for whoever schedules for the practice.

Removal leaves them where they are. They are listed here, and a person
reassigns, reschedules or cancels each one. "Removed" is not stored: an
upcoming appointment is listed when its clinician is no longer one of the
practice's.

The appointments policy lets only an appointment's own clinician change it,
and the removed clinician holds no grant to read it by. So each write runs as
the row's clinician, and a reassignment books the new clinician's row as them,
then cancels the original as superseded, the way a move does. Who acted is
recorded on the cancellation. Nothing here writes to a calendar outside Pablo.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select, text

from ..api_errors import ConflictError, NotFoundError, UnprocessableEntityError
from ..db import read_once_as
from ..db.models import AppointmentRow, AppointmentTypeRow, PatientClinicianRow, PatientRow
from ..db.practice_directory import CALENDAR_FUNCTION
from ..db.practice_owner import is_owner_or_admin
from ..portal.clinicians import practice_clinicians
from ..repositories.postgres._grants import grant_in_force
from ..repositories.postgres.appointment import PostgresAppointmentRepository, _row_to_appointment
from ..repositories.postgres.patient_clinicians import acting_as
from ..scheduling_engine.exceptions import AppointmentConflictError, AppointmentNotFoundError
from ..scheduling_engine.models.appointment import Appointment, AppointmentStatus, ChangeRecord
from ..scheduling_engine.services.moves import moved_copy
from ..scheduling_engine.services.scheduling import SchedulingService

if TYPE_CHECKING:
    from sqlalchemy import Row
    from sqlalchemy.orm import Session

    from ..db.platform_models import PracticeRow
    from ..models import User

#: Booked or requested: what still has a client coming.
UPCOMING = (AppointmentStatus.PENDING.value, AppointmentStatus.CONFIRMED.value)
_NO_END = datetime(9999, 12, 31, tzinfo=UTC)
_NOT_FOUND = "No removed clinician's upcoming appointment with that id"


def can_schedule_for_practice(practice: PracticeRow, user: User) -> bool:
    """Whether ``user`` may book, move and cancel for any clinician of ``practice``.

    The one test of that capability. Today: the owner or an admin.
    """
    return is_owner_or_admin(practice, user)


@dataclass
class ClientHolders:
    """One client as the clinicians holding a live grant on them see it."""

    first_name: str
    last_name: str
    primary_id: str | None = None
    holder_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class RemovedAppointment:
    id: str
    clinician_id: str
    start_at: datetime
    end_at: datetime
    status: str
    patient_id: str
    type_name: str | None
    recurring: bool
    #: ``None`` when no current clinician holds a grant on the client: it can only be cancelled.
    client: ClientHolders | None


class _RemovedRows(PostgresAppointmentRepository):
    """A removed clinician's own upcoming rows, read by owner and locked.

    They hold no grant to read them by; a row another person already acted on reads as absent.
    """

    def get(self, appointment_id: str, user_id: str) -> Appointment | None:
        row = self._session.execute(
            select(AppointmentRow)
            .where(
                AppointmentRow.id == appointment_id,
                AppointmentRow.user_id == user_id,
                AppointmentRow.status.in_(UPCOMING),
                AppointmentRow.start_at >= datetime.now(UTC),
            )
            .with_for_update()
        ).scalar_one_or_none()
        return _row_to_appointment(row) if row else None


def removed_clinicians(session: Session, schema: str, now: datetime) -> list[str]:
    """Who holds an upcoming appointment here and is no longer one of the practice's clinicians."""
    # nosemgrep: avoid-sqlalchemy-text -- a constant function name; values are bound
    statement = text(
        f"SELECT DISTINCT clinician_id FROM {CALENDAR_FUNCTION}(:start, :end)"  # noqa: S608 — a constant
        " WHERE status = ANY(:upcoming)"
    )
    found = session.execute(statement, {"start": now, "end": _NO_END, "upcoming": list(UPCOMING)})
    current = set(practice_clinicians(session, schema))
    return sorted(str(row[0]) for row in found if str(row[0]) not in current)


def client_holders(
    session: Session, clinician_ids: list[str], patient_ids: set[str]
) -> dict[str, ClientHolders]:
    """Each client's name, primary and grant holders among *clinician_ids*, read as each in turn."""
    found: dict[str, ClientHolders] = {}
    for clinician_id in clinician_ids:
        rows = read_once_as(
            session,
            principal="app.current_user_id",
            value=clinician_id,
            statement=select(
                PatientClinicianRow.patient_id,
                PatientClinicianRow.role,
                PatientRow.first_name,
                PatientRow.last_name,
            )
            .join(PatientRow, PatientRow.id == PatientClinicianRow.patient_id)
            .where(
                PatientClinicianRow.user_id == clinician_id,
                PatientClinicianRow.patient_id.in_(patient_ids),
                grant_in_force(),
                PatientRow.deleted_at.is_(None),
            ),
        )
        for patient_id, role, first_name, last_name in rows:
            client = found.setdefault(str(patient_id), ClientHolders(first_name, last_name))
            client.holder_ids.append(clinician_id)
            if role == "primary":
                client.primary_id = clinician_id
    return found


def list_removed(
    session: Session, schema: str, active_ids: list[str], now: datetime
) -> list[RemovedAppointment]:
    """Every upcoming appointment of a removed clinician, soonest first.

    *active_ids* are the clinicians who may take one over.
    """
    rows: list[Row[Any]] = []
    for leaver in removed_clinicians(session, schema, now):
        rows += read_once_as(
            session,
            principal="app.current_user_id",
            value=leaver,
            statement=select(
                AppointmentRow.id,
                AppointmentRow.user_id,
                AppointmentRow.start_at,
                AppointmentRow.end_at,
                AppointmentRow.status,
                AppointmentRow.patient_id,
                AppointmentTypeRow.name,
                AppointmentRow.recurring_appointment_id,
            )
            .outerjoin(
                AppointmentTypeRow, AppointmentRow.appointment_type_id == AppointmentTypeRow.id
            )
            .where(
                AppointmentRow.user_id == leaver,
                AppointmentRow.status.in_(UPCOMING),
                AppointmentRow.start_at >= now,
            ),
        )
    clients = client_holders(session, active_ids, {str(row.patient_id) for row in rows})
    listed = [
        RemovedAppointment(
            id=str(row.id),
            clinician_id=str(row.user_id),
            start_at=row.start_at,
            end_at=row.end_at,
            status=row.status,
            patient_id=str(row.patient_id),
            type_name=row.name,
            recurring=row.recurring_appointment_id is not None,
            client=clients.get(str(row.patient_id)),
        )
        for row in rows
    ]
    return sorted(listed, key=lambda a: (a.start_at, a.id))


def _leaver_of(session: Session, schema: str, appointment_id: str, now: datetime) -> str:
    """The removed clinician holding this upcoming appointment; 404 for anything else."""
    # nosemgrep: avoid-sqlalchemy-text -- a constant function name; values are bound
    statement = text(
        f"SELECT clinician_id FROM {CALENDAR_FUNCTION}(:start, :end)"  # noqa: S608 — a constant
        " WHERE appointment_id = CAST(:id AS uuid) AND status = ANY(:upcoming)"
    )
    found = session.execute(
        statement, {"start": now, "end": _NO_END, "id": appointment_id, "upcoming": list(UPCOMING)}
    ).scalar_one_or_none()
    if found is None or str(found) in practice_clinicians(session, schema):
        raise NotFoundError(_NOT_FOUND)
    return str(found)


def reassign(
    session: Session,
    schema: str,
    appointment_id: str,
    to_clinician_id: str,
    active_ids: list[str],
    actor_id: str,
    now: datetime,
) -> tuple[Appointment, Appointment]:
    """Book the appointment with *to_clinician_id* and cancel the removed clinician's row.

    422 unless they are an active clinician of the practice holding a grant on
    the client; 409 when their calendar is taken then. Returns (cancelled, new).
    """
    leaver = _leaver_of(session, schema, appointment_id, now)
    with acting_as(session, leaver):
        original = _RemovedRows(session).get(appointment_id, leaver)
    if original is None:
        raise NotFoundError(_NOT_FOUND)
    if to_clinician_id not in active_ids or not client_holders(
        session, [to_clinician_id], {original.patient_id}
    ):
        raise UnprocessableEntityError(
            "Choose a clinician in this practice who sees this client", code="NOT_A_RECEIVER"
        )
    start_at, end_at = original.start_at, original.end_at
    with acting_as(session, to_clinician_id):
        repo = PostgresAppointmentRepository(session)
        try:
            SchedulingService(repo).reject_if_taken(to_clinician_id, start_at, end_at)
        except AppointmentConflictError as e:
            raise ConflictError(str(e)) from e
        created = repo.create(
            replace(moved_copy(original, start_at, end_at, now), user_id=to_clinician_id)
        )
    with acting_as(session, leaver):
        rows = _RemovedRows(session)
        cancelled = SchedulingService(rows).cancel_appointment(
            appointment_id, leaver, record=ChangeRecord(by_id=actor_id)
        )
        cancelled.superseded_by_id = created.id
        rows.update(cancelled)
    return cancelled, created


def reschedule(
    session: Session, schema: str, appointment_id: str, start_at: datetime, actor_id: str
) -> Appointment:
    """Move the appointment to *start_at*, still the removed clinician's; returns the new row."""
    leaver = _leaver_of(session, schema, appointment_id, datetime.now(UTC))
    with acting_as(session, leaver):
        try:
            return SchedulingService(_RemovedRows(session)).reschedule_appointment(
                appointment_id, leaver, start_at=start_at, record=ChangeRecord(by_id=actor_id)
            )
        except AppointmentNotFoundError as e:
            raise NotFoundError(_NOT_FOUND) from e
        except AppointmentConflictError as e:
            raise ConflictError(str(e)) from e


def cancel(session: Session, schema: str, appointment_id: str, actor_id: str) -> Appointment:
    """Cancel the appointment, recording who did."""
    leaver = _leaver_of(session, schema, appointment_id, datetime.now(UTC))
    with acting_as(session, leaver):
        try:
            return SchedulingService(_RemovedRows(session)).cancel_appointment(
                appointment_id, leaver, record=ChangeRecord(by_id=actor_id)
            )
        except AppointmentNotFoundError as e:
            raise NotFoundError(_NOT_FOUND) from e


def upcoming_count(session: Session, clinician_id: str, now: datetime) -> int:
    """How many upcoming appointments *clinician_id* holds, read as them."""
    rows = read_once_as(
        session,
        principal="app.current_user_id",
        value=clinician_id,
        statement=select(func.count()).where(
            AppointmentRow.user_id == clinician_id,
            AppointmentRow.status.in_(UPCOMING),
            AppointmentRow.start_at >= now,
        ),
    )
    return int(rows[0][0])
