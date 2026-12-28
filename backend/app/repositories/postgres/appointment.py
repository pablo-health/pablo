# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""PostgreSQL appointment repository implementation."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import String, Uuid, bindparam, func, select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError

from ...db.models import AppointmentRow, PatientClinicianRow
from ...db.practice_directory import OUTSIDE_APPOINTMENT_FUNCTION
from ...models.patient_facing import PatientAppointmentResponse
from ...scheduling_engine.exceptions import (
    AppointmentConflictError,
    OutsideEventAlreadyBookedError,
)
from ...scheduling_engine.models.appointment import Appointment, AppointmentStatus
from ...scheduling_engine.repositories.appointment import AppointmentRepository
from ...utcnow import utc_now
from ._grants import live_grant
from .patient import _is_uuid

if TYPE_CHECKING:
    from collections.abc import Collection

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session


#: One outside event is at most one live appointment: per calendar, or per
#: clinician for a feed. See the model and the revision that adds them.
_OUTSIDE_EVENT_INDEXES = frozenset(
    {
        "uq_appointments_outside_event_per_calendar",
        "uq_appointments_outside_event_per_clinician",
    }
)


#: No two live appointments on one calendar overlap — the backstop behind
#: ``SchedulingService._reject_if_overlapping``, which is a check-then-insert
#: and cannot stop two racing requests on its own. The exclusion constraint
#: covers every overlap; the older unique index covers the shared-start case
#: and still fires first on some of them. The loser of the race gets the same
#: error a slower loser gets from the check, whichever one Postgres reached.
_NO_OVERLAP_CONSTRAINTS = frozenset(
    {
        "ex_appointments_user_time_active",
        "uq_appointments_user_start_active",
    }
)


def _constraint_name(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


def _translate_integrity_error(exc: IntegrityError, *, outside_event_taken: bool = False) -> None:
    """Raise the domain error for a constraint the scheduling engine knows about.

    Any other constraint — a type or patient that does not exist — is a real
    fault, and reporting it as a booking conflict would hide it; it is left
    for the caller to re-raise.

    An outside event booked a second time on one calendar also overlaps its
    first booking, and Postgres names whichever constraint it checked first.
    ``outside_event_taken`` says the event already has a live booking; then
    the outside-event error wins, because that is the one callers act on —
    they link to the booking that is already there.
    """
    name = _constraint_name(exc)
    if name in _OUTSIDE_EVENT_INDEXES or (name in _NO_OVERLAP_CONSTRAINTS and outside_event_taken):
        raise OutsideEventAlreadyBookedError("That outside event is already booked") from exc
    if name in _NO_OVERLAP_CONSTRAINTS:
        raise AppointmentConflictError("Conflicts with an existing appointment") from exc


#: SQLSTATE deadlock_detected.
_DEADLOCK_DETECTED = "40P01"


def _translate_deadlock(exc: OperationalError, *, outside_event_taken: bool = False) -> None:
    """Raise the overlap error when two racing writes deadlocked on the calendar.

    The exclusion constraint makes a write wait on any uncommitted row it
    overlaps. Two overlapping bookings that each insert before the other
    commits can wait on each other, and Postgres breaks the cycle by aborting
    one with deadlock_detected instead of an exclusion violation. The aborted
    one lost the same race, so it gets the same error. A cycle through a
    member's advisory lock (:mod:`app.db.staff_guards`) is a lock-order bug,
    not a lost slot, so it is left, like anything else, for the caller to
    re-raise.
    """
    diag = getattr(exc.orig, "diag", None)
    if getattr(diag, "sqlstate", None) != _DEADLOCK_DETECTED:
        return
    if "advisory lock" in (getattr(diag, "message_detail", None) or ""):
        return
    if outside_event_taken:
        raise OutsideEventAlreadyBookedError("That outside event is already booked") from exc
    raise AppointmentConflictError("Conflicts with an existing appointment") from exc


_HAS_PATIENT_ACCESS_SQL = text("SELECT has_patient_access(:pid, :uid)").bindparams(
    bindparam("pid", type_=Uuid(as_uuid=False)),
    bindparam("uid", type_=String()),
)

#: What :meth:`PostgresAppointmentRepository.list_for_patient_principal`
#: selects. Named columns rather than the mapped class, so a column added to
#: ``appointments`` later is not read by a patient-facing query by default —
#: which is the whole control, since row-level security cannot express it.
PATIENT_FACING_COLUMNS = (
    AppointmentRow.id,
    AppointmentRow.start_at,
    AppointmentRow.end_at,
    AppointmentRow.duration_minutes,
    AppointmentRow.status,
    AppointmentRow.session_type,
    AppointmentRow.video_link,
    AppointmentRow.video_platform,
    AppointmentRow.provider,
    AppointmentRow.recurrence_rule,
    AppointmentRow.recurring_appointment_id,
    AppointmentRow.late_cancellation,
)


class PostgresAppointmentRepository(AppointmentRepository):
    """Appointment access model — hybrid of calendar-ownership and patient-access.

    * ``user_id`` on ``appointments`` stays as "the clinician on whose
      calendar this slot lives." Used by ``list_by_range`` (the "my
      calendar" view), ``list_by_recurring_id``, and
      ``list_by_ical_source`` — these are intrinsically clinician-
      personal slices.

    * Patient-scoped reads (``get``, ``list_by_patient``) authorize
      via ``has_patient_access`` so a covering / co-treating /
      supervisor clinician can see appointments for a patient they're
      authorized to treat, regardless of which clinician owns the
      calendar slot. Closes the matching gap to therapy_sessions.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, appointment_id: str, user_id: str) -> Appointment | None:
        if not _is_uuid(appointment_id):
            return None
        row = self._session.execute(
            select(AppointmentRow)
            .join(
                PatientClinicianRow,
                PatientClinicianRow.patient_id == AppointmentRow.patient_id,
            )
            .where(
                AppointmentRow.id == appointment_id,
                *live_grant(user_id),
            )
        ).scalar_one_or_none()
        return _row_to_appointment(row) if row else None

    def list_by_range(
        self, user_id: str, start: str | datetime, end: str | datetime
    ) -> list[Appointment]:
        """List appointments on ``user_id``'s calendar in the date range.

        This is the "my calendar" slice — filters on the appointment's
        own ``user_id`` (the calendar owner), not via ``patient_clinicians``.
        Multi-clinician practices don't merge calendars by default; if a
        coverage clinician needs to see the primary's calendar, that's a
        future per-call elevation, not the default view.
        """
        rows = (
            self._session.execute(
                select(AppointmentRow)
                .where(
                    AppointmentRow.user_id == user_id,
                    AppointmentRow.start_at >= start,
                    AppointmentRow.start_at < end,
                )
                .order_by(AppointmentRow.start_at)
            )
            .scalars()
            .all()
        )
        return [_row_to_appointment(r) for r in rows]

    def list_overlapping(
        self,
        user_id: str,
        start: str | datetime,
        end: str | datetime,
        *,
        exclude_appointment_id: str | None = None,
    ) -> list[Appointment]:
        """List non-cancelled appointments on ``user_id``'s calendar that
        overlap ``[start, end)`` — the "my calendar" slice, matching
        :meth:`list_by_range`'s ownership filter rather than
        ``patient_clinicians``.
        """
        query = select(AppointmentRow).where(
            AppointmentRow.user_id == user_id,
            AppointmentRow.status != "cancelled",
            AppointmentRow.start_at < end,
            AppointmentRow.end_at > start,
        )
        if exclude_appointment_id is not None:
            query = query.where(AppointmentRow.id != exclude_appointment_id)
        rows = self._session.execute(query.order_by(AppointmentRow.start_at)).scalars().all()
        return [_row_to_appointment(r) for r in rows]

    def group_meeting_clash(self, user_id: str, start: datetime, end: datetime) -> datetime | None:
        from ...groups.service import meeting_led_by  # noqa: PLC0415 — groups imports this package

        return meeting_led_by(self._session, user_id, start, end)

    def list_by_patient(self, user_id: str, patient_id: str) -> list[Appointment]:
        """List all appointments for a patient that ``user_id`` can see.

        Patient-scoped — returns all appointments for the patient
        regardless of which clinician owns the calendar slot, gated by
        ``has_patient_access``.
        """
        if not self._has_patient_access(patient_id, user_id):
            return []
        rows = (
            self._session.execute(
                select(AppointmentRow)
                .where(
                    AppointmentRow.patient_id == patient_id,
                )
                .order_by(AppointmentRow.start_at)
            )
            .scalars()
            .all()
        )
        return [_row_to_appointment(r) for r in rows]

    def clinician_for_patient_principal(self, appointment_id: str, patient_id: str) -> str | None:
        """Whose diary holds the patient's own appointment, read as the patient; else ``None``."""
        user_id = self._session.execute(
            select(AppointmentRow.user_id).where(
                AppointmentRow.id == appointment_id, AppointmentRow.patient_id == patient_id
            )
        ).scalar_one_or_none()
        return None if user_id is None else str(user_id)

    def list_for_patient_principal(self, patient_id: str) -> list[PatientAppointmentResponse]:
        """A patient's own appointments, read as the patient.

        The ``patient_id`` predicate here is the primary isolation, not a
        convenience. Row-level security backs it up only where per-practice
        schemas exist — in a single-practice deployment the tables carry no
        row policies at all, so a route that leaned on RLS alone would be
        unscoped there. The caller passes an id that came from the
        authenticated principal, never from the request.

        Columns, not the row. RLS is row-level and cannot withhold the visit
        coding, the clinician's note or the sync internals from a principal
        entitled to the row, so this is the only place they are kept back. The
        list is :data:`PATIENT_FACING_COLUMNS`, which
        ``test_patient_facing_columns.py`` pins to the decisions recorded in
        ``app.models.patient_facing``.
        """
        rows = self._session.execute(
            select(*PATIENT_FACING_COLUMNS)
            .where(AppointmentRow.patient_id == patient_id)
            .order_by(AppointmentRow.start_at)
        ).all()
        return [
            PatientAppointmentResponse(
                id=row.id,
                start_at=row.start_at,
                end_at=row.end_at,
                duration_minutes=row.duration_minutes,
                status=row.status,
                session_type=row.session_type,
                video_link=row.video_link,
                video_platform=row.video_platform,
                provider=row.provider,
                recurrence_rule=row.recurrence_rule,
                recurring_appointment_id=row.recurring_appointment_id,
                late_cancellation=row.late_cancellation,
            )
            for row in rows
        ]

    def get_by_session_ids(self, session_ids: list[str], user_id: str) -> dict[str, Appointment]:
        if not session_ids:
            return {}
        rows = (
            self._session.execute(
                select(AppointmentRow)
                .join(
                    PatientClinicianRow,
                    PatientClinicianRow.patient_id == AppointmentRow.patient_id,
                )
                .where(
                    AppointmentRow.session_id.in_(session_ids),
                    *live_grant(user_id),
                )
            )
            .scalars()
            .all()
        )
        return {row.session_id: _row_to_appointment(row) for row in rows if row.session_id}

    def count_by_range(self, user_id: str, start: str | datetime, end: str | datetime) -> int:
        """Aggregate variant of :meth:`list_by_range` — one COUNT, no rows
        materialised, valid under column-scoped grants.

        ``user_id`` may be an audit actor id as recorded, which need not be
        a uuid; such an actor owns no appointments, so the count is 0."""
        if not _is_uuid(user_id):
            return 0
        return (
            self._session.scalar(
                select(func.count())
                .select_from(AppointmentRow)
                .where(
                    AppointmentRow.user_id == user_id,
                    AppointmentRow.start_at >= start,
                    AppointmentRow.start_at < end,
                )
            )
            or 0
        )

    def start_times_by_patient(self, user_id: str, patient_id: str) -> list[datetime]:
        """Timestamp-only variant of :meth:`list_by_patient`."""
        if not self._has_patient_access(patient_id, user_id):
            return []
        rows = self._session.execute(
            select(AppointmentRow.start_at)
            .where(AppointmentRow.patient_id == patient_id)
            .order_by(AppointmentRow.start_at)
        ).all()
        return [r[0] for r in rows]

    def next_confirmed_start(
        self, user_id: str, patient_id: str, *, after: datetime
    ) -> datetime | None:
        next_start: datetime | None = self._session.scalar(
            select(func.min(AppointmentRow.start_at))
            .join(
                PatientClinicianRow,
                PatientClinicianRow.patient_id == AppointmentRow.patient_id,
            )
            .where(
                AppointmentRow.patient_id == patient_id,
                AppointmentRow.status == AppointmentStatus.CONFIRMED,
                AppointmentRow.start_at > after,
                *live_grant(user_id),
            )
        )
        return next_start

    def _has_patient_access(self, patient_id: str, user_id: str) -> bool:
        result = self._session.execute(
            _HAS_PATIENT_ACCESS_SQL,
            {"pid": patient_id, "uid": user_id},
        ).scalar()
        return bool(result)

    def list_by_recurring_id(
        self, user_id: str, recurring_appointment_id: str, after: str | datetime | None = None
    ) -> list[Appointment]:
        query = select(AppointmentRow).where(
            AppointmentRow.user_id == user_id,
            AppointmentRow.recurring_appointment_id == recurring_appointment_id,
        )
        if after:
            query = query.where(AppointmentRow.start_at >= after)
        rows = self._session.execute(query.order_by(AppointmentRow.start_at)).scalars().all()
        return [_row_to_appointment(r) for r in rows]

    def list_by_ical_source(self, user_id: str, ehr_system: str) -> list[Appointment]:
        rows = (
            self._session.execute(
                select(AppointmentRow)
                .where(
                    AppointmentRow.user_id == user_id,
                    AppointmentRow.ical_source == ehr_system,
                )
                .order_by(AppointmentRow.start_at)
            )
            .scalars()
            .all()
        )
        return [_row_to_appointment(r) for r in rows]

    def list_by_google_sync_status(
        self, user_id: str, statuses: Collection[str], *, starting_after: datetime
    ) -> list[Appointment]:
        rows = (
            self._session.execute(
                select(AppointmentRow)
                .where(
                    AppointmentRow.user_id == user_id,
                    AppointmentRow.google_sync_status.in_(list(statuses)),
                    AppointmentRow.start_at > starting_after,
                )
                .order_by(AppointmentRow.start_at)
            )
            .scalars()
            .all()
        )
        return [_row_to_appointment(r) for r in rows]

    def get_by_google_event_id(
        self,
        user_id: str,
        google_event_id: str,
    ) -> Appointment | None:
        row = self._session.execute(
            select(AppointmentRow).where(
                AppointmentRow.user_id == user_id,
                AppointmentRow.google_event_id == google_event_id,
            )
        ).scalar_one_or_none()
        return _row_to_appointment(row) if row else None

    def get_by_outside_event(
        self,
        user_id: str,
        source: str,
        event_id: str,
    ) -> Appointment | None:
        row = (
            self._session.execute(
                select(AppointmentRow)
                .where(
                    AppointmentRow.user_id == user_id,
                    AppointmentRow.outside_source == source,
                    AppointmentRow.outside_event_id == event_id,
                )
                .order_by(AppointmentRow.created_at.desc())
            )
            .scalars()
            .first()
        )
        return _row_to_appointment(row) if row else None

    def list_expired_pending(self, user_id: str, now: datetime) -> list[Appointment]:
        """Pending requests on ``user_id``'s calendar whose expiry has passed.

        The calendar-owner slice, like ``list_by_range`` — expiring a stale
        request is housekeeping on your own diary, not a patient query.
        """
        rows = (
            self._session.execute(
                select(AppointmentRow)
                .where(
                    AppointmentRow.user_id == user_id,
                    AppointmentRow.status == AppointmentStatus.PENDING,
                    AppointmentRow.pending_expires_at.is_not(None),
                    AppointmentRow.pending_expires_at <= now,
                )
                .order_by(AppointmentRow.pending_expires_at)
            )
            .scalars()
            .all()
        )
        return [_row_to_appointment(r) for r in rows]

    def get_by_confirmation_token_hash(self, user_id: str, token_hash: str) -> Appointment | None:
        row = self._session.execute(
            select(AppointmentRow).where(
                AppointmentRow.user_id == user_id,
                AppointmentRow.confirmation_token_hash == token_hash,
            )
        ).scalar_one_or_none()
        return _row_to_appointment(row) if row else None

    def get_by_manage_token_hash(self, user_id: str, token_hash: str) -> Appointment | None:
        row = self._session.execute(
            select(AppointmentRow).where(
                AppointmentRow.user_id == user_id,
                AppointmentRow.manage_token_hash == token_hash,
            )
        ).scalar_one_or_none()
        return _row_to_appointment(row) if row else None

    def outside_appointment_id(
        self, source: str, calendar_id: str | None, event_id: str, user_id: str
    ) -> str | None:
        if calendar_id is None:
            found = self._session.execute(
                select(AppointmentRow.id)
                .where(
                    AppointmentRow.user_id == user_id,
                    AppointmentRow.outside_source == source,
                    AppointmentRow.outside_calendar_id.is_(None),
                    AppointmentRow.outside_event_id == event_id,
                    AppointmentRow.status != AppointmentStatus.CANCELLED,
                )
                .order_by(AppointmentRow.created_at, AppointmentRow.id)
                .limit(1)
            ).scalar()
            return str(found) if found else None
        # The practice's answer, past this clinician's row policy: see
        # ``app.db.practice_directory``.
        found = self._session.execute(
            # nosemgrep: avoid-sqlalchemy-text -- a constant function name; values are bound
            text(f"SELECT {OUTSIDE_APPOINTMENT_FUNCTION}(:source, :calendar_id, :event_id)"),
            {"source": source, "calendar_id": calendar_id, "event_id": event_id},
        ).scalar()
        return str(found) if found else None

    def create(self, appointment: Appointment) -> Appointment:
        row = AppointmentRow()
        _appointment_to_row(appointment, row)
        # SAVEPOINT, not a bare flush: a slot collision (unique active-slot
        # index) must undo this INSERT and nothing else, leaving the caller's
        # session usable to translate the error rather than stuck aborted.
        try:
            with self._session.begin_nested():
                self._session.add(row)
                self._session.flush()
        except IntegrityError as exc:
            _translate_integrity_error(
                exc, outside_event_taken=self._outside_event_taken(appointment)
            )
            raise
        except OperationalError as exc:
            _translate_deadlock(exc, outside_event_taken=self._outside_event_taken(appointment))
            raise
        return appointment

    def _outside_event_taken(self, appointment: Appointment) -> bool:
        """Whether another live appointment already books this one's outside event."""
        if appointment.outside_source is None or appointment.outside_event_id is None:
            return False
        booked = self.outside_appointment_id(
            appointment.outside_source,
            appointment.outside_calendar_id,
            appointment.outside_event_id,
            appointment.user_id,
        )
        return booked is not None and booked != appointment.id

    def create_batch(self, appointments: list[Appointment]) -> list[Appointment]:
        # Same SAVEPOINT as ``create``: one occurrence of a series colliding
        # undoes the whole batch and nothing else.
        try:
            with self._session.begin_nested():
                for appt in appointments:
                    row = AppointmentRow()
                    _appointment_to_row(appt, row)
                    self._session.add(row)
                self._session.flush()
        except IntegrityError as exc:
            _translate_integrity_error(exc)
            raise
        except OperationalError as exc:
            _translate_deadlock(exc)
            raise
        return appointments

    def update(self, appointment: Appointment) -> Appointment:
        # In a SAVEPOINT for the same reason as ``create``: a change that would
        # double-book an outside event undoes itself and nothing else.
        try:
            with self._session.begin_nested():
                row = self._session.get(AppointmentRow, appointment.id)
                if row is None:
                    row = AppointmentRow()
                    self._session.add(row)
                _appointment_to_row(appointment, row)
                self._session.flush()
        except IntegrityError as exc:
            _translate_integrity_error(
                exc, outside_event_taken=self._outside_event_taken(appointment)
            )
            raise
        except OperationalError as exc:
            _translate_deadlock(exc, outside_event_taken=self._outside_event_taken(appointment))
            raise
        return appointment

    def bulk_set_patient(self, appointment_ids: list[str], patient_id: str) -> int:
        if not appointment_ids:
            return 0
        result = cast(
            "CursorResult[Any]",
            self._session.execute(
                update(AppointmentRow)
                .where(AppointmentRow.id.in_(appointment_ids))
                .values(patient_id=patient_id, updated_at=utc_now())
            ),
        )
        self._session.flush()
        return result.rowcount or 0

    def delete(self, appointment_id: str, user_id: str) -> bool:
        """Delete an appointment.

        Gated by ``has_patient_access`` (not appointment ownership) so a
        covering clinician can cancel an appointment for their patient
        even if the original calendar slot was owned by the primary.
        """
        row = self._session.get(AppointmentRow, appointment_id)
        if row is None:
            return False
        if not self._has_patient_access(row.patient_id, user_id):
            return False
        self._session.delete(row)
        self._session.flush()
        return True


def _row_to_appointment(row: AppointmentRow) -> Appointment:
    return Appointment(
        id=row.id,
        user_id=row.user_id,
        patient_id=row.patient_id,
        title=row.title,
        start_at=row.start_at,
        end_at=row.end_at,
        duration_minutes=row.duration_minutes,
        status=row.status,
        session_type=row.session_type,
        appointment_type_id=row.appointment_type_id,
        video_link=row.video_link,
        video_platform=row.video_platform,
        provider=row.provider,
        meeting_external_id=row.meeting_external_id,
        telehealth_checked_in_at=row.telehealth_checked_in_at,
        telehealth_started_at=row.telehealth_started_at,
        telehealth_ended_at=row.telehealth_ended_at,
        notes=row.notes,
        note_type=row.note_type,
        note_inputs=row.note_inputs,
        recurrence_rule=row.recurrence_rule,
        recurring_appointment_id=row.recurring_appointment_id,
        recurrence_index=row.recurrence_index,
        is_exception=row.is_exception,
        google_event_id=row.google_event_id,
        google_calendar_id=row.google_calendar_id,
        google_sync_status=row.google_sync_status,
        ical_uid=row.ical_uid,
        ical_source=row.ical_source,
        ical_sync_status=row.ical_sync_status,
        ehr_appointment_url=row.ehr_appointment_url,
        outside_source=row.outside_source,
        outside_event_id=row.outside_event_id,
        outside_calendar_id=row.outside_calendar_id,
        auto_booked_at=row.auto_booked_at,
        auto_booked_acknowledged_at=row.auto_booked_acknowledged_at,
        session_id=row.session_id,
        service_code=row.service_code,
        modifiers=row.modifiers,
        unit_count=row.unit_count,
        place_of_service=row.place_of_service,
        diagnosis_codes=row.diagnosis_codes,
        reminder_24h_sent=row.reminder_24h_sent,
        reminder_1h_sent=row.reminder_1h_sent,
        client_link_notice=row.client_link_notice,
        pending_expires_at=row.pending_expires_at,
        confirmation_token_hash=row.confirmation_token_hash,
        manage_token_hash=row.manage_token_hash,
        cancelled_at=row.cancelled_at,
        cancelled_by=row.cancelled_by,
        cancelled_by_id=row.cancelled_by_id,
        late_cancellation=row.late_cancellation,
        superseded_by_id=row.superseded_by_id,
        skipped=row.skipped,
        late_change_acknowledged=row.late_change_acknowledged,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _appointment_to_row(appt: Appointment, row: AppointmentRow) -> None:
    row.id = appt.id
    row.user_id = appt.user_id
    row.patient_id = appt.patient_id
    row.title = appt.title
    row.start_at = appt.start_at
    row.end_at = appt.end_at
    row.duration_minutes = appt.duration_minutes
    row.status = appt.status
    row.session_type = appt.session_type
    row.appointment_type_id = appt.appointment_type_id
    row.video_link = appt.video_link
    row.video_platform = appt.video_platform
    row.provider = appt.provider
    row.meeting_external_id = appt.meeting_external_id
    row.telehealth_checked_in_at = appt.telehealth_checked_in_at
    row.telehealth_started_at = appt.telehealth_started_at
    row.telehealth_ended_at = appt.telehealth_ended_at
    row.notes = appt.notes
    row.note_type = appt.note_type
    row.note_inputs = appt.note_inputs
    row.recurrence_rule = appt.recurrence_rule
    row.recurring_appointment_id = appt.recurring_appointment_id
    row.recurrence_index = appt.recurrence_index
    row.is_exception = appt.is_exception
    row.google_event_id = appt.google_event_id
    row.google_calendar_id = appt.google_calendar_id
    row.google_sync_status = appt.google_sync_status
    row.ical_uid = appt.ical_uid
    row.ical_source = appt.ical_source
    row.ical_sync_status = appt.ical_sync_status
    row.ehr_appointment_url = appt.ehr_appointment_url
    # Everything about the outside event the session follows, together.
    (
        row.outside_source,
        row.outside_event_id,
        row.outside_calendar_id,
        row.auto_booked_at,
        row.auto_booked_acknowledged_at,
    ) = (
        appt.outside_source,
        appt.outside_event_id,
        appt.outside_calendar_id,
        appt.auto_booked_at,
        appt.auto_booked_acknowledged_at,
    )
    row.session_id = appt.session_id
    row.service_code = appt.service_code
    row.modifiers = appt.modifiers
    row.unit_count = appt.unit_count
    row.place_of_service = appt.place_of_service
    row.diagnosis_codes = appt.diagnosis_codes
    row.reminder_24h_sent = appt.reminder_24h_sent
    row.reminder_1h_sent = appt.reminder_1h_sent
    row.client_link_notice = appt.client_link_notice
    row.pending_expires_at = appt.pending_expires_at
    row.confirmation_token_hash = appt.confirmation_token_hash
    row.manage_token_hash = appt.manage_token_hash
    # The cancellation record, together: set as one and cleared as one.
    (
        row.cancelled_at,
        row.cancelled_by,
        row.cancelled_by_id,
        row.late_cancellation,
        row.superseded_by_id,
        row.skipped,
        row.late_change_acknowledged,
    ) = (
        appt.cancelled_at,
        appt.cancelled_by,
        appt.cancelled_by_id,
        appt.late_cancellation,
        appt.superseded_by_id,
        appt.skipped,
        appt.late_change_acknowledged,
    )
    row.created_at = appt.created_at
    row.updated_at = appt.updated_at
