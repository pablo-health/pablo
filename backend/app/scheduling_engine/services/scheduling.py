# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Scheduling service — orchestrates appointment lifecycle."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta, tzinfo
from datetime import date as date_type
from typing import TYPE_CHECKING

from ...utcnow import utc_now
from ..exceptions import (
    AppointmentConflictError,
    AppointmentNotFoundError,
    InvalidAppointmentError,
    InvalidRecurrenceError,
    RuleViolationError,
)
from ..models.appointment import (
    Appointment,
    AppointmentStatus,
    CancellationActor,
    ChangeRecord,
    RecurrenceFrequency,
)
from ..models.availability import EnforcementLevel
from .recurrence import RecurrenceGenerator

if TYPE_CHECKING:
    from ...repositories.row import Row
    from ..models.conflict import Conflict
    from ..repositories.appointment import AppointmentRepository
    from .availability import AvailabilityEngine


def _now() -> datetime:
    return utc_now()


def _localize(dt: datetime, tz: tzinfo) -> datetime:
    """Attach ``tz`` to a naive datetime, reading it as local wall-clock.

    A caller that sends ``2026-08-27T15:00:00`` with no offset means three
    o'clock on the practice's own clock — the same thing the clinician means
    when they type "15:00" into an availability rule. Note this is
    deliberately ``replace``, not ``astimezone``: ``astimezone`` on a naive
    datetime assumes the *host's* timezone, which would make the same request
    resolve differently on a UTC container than on a developer's laptop.
    Already-aware input is an explicit instant and passes through untouched.
    """
    return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt


def _to_utc(iso_str: str, tz: tzinfo = UTC) -> str:
    """Normalize an ISO 8601 datetime string to UTC Z-suffix format.

    An offset-less string is read as wall-clock in ``tz`` (see ``_localize``).
    """
    dt = _localize(datetime.fromisoformat(iso_str), tz)
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _note_inputs(value: object) -> dict[str, str] | None:
    """The caller's note inputs, already validated against the note type."""
    if not isinstance(value, dict) or not value:
        return None
    return {str(k): str(v) for k, v in value.items()}


def _as_datetime(value: datetime | str, tz: tzinfo = UTC) -> datetime:
    parsed = (
        value
        if isinstance(value, datetime)
        else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    )
    return _localize(parsed, tz)


class SchedulingService:
    """Orchestrates appointment CRUD with validation.

    Database-independent: operates through the AppointmentRepository ABC.
    """

    def __init__(
        self,
        appointment_repo: AppointmentRepository,
        availability_engine: AvailabilityEngine | None = None,
    ) -> None:
        self._repo = appointment_repo
        self._availability_engine = availability_engine
        # Populated by the most recent create/update call — the caller reads
        # this right after, before making any further calls on this service,
        # to surface soft-rule warnings alongside the written appointment.
        self.rule_warnings: list[str] = []
        # Populated the same way, with the rules an explicit override pushed
        # past: {"rule_type", "enforcement"} per suppressed hard conflict, in
        # first-seen order and de-duplicated. Empty unless the caller asked
        # for an override AND a hard rule would otherwise have refused.
        self.overridden_rules: list[dict[str, str]] = []

    def _check_availability_rules(
        self,
        user_id: str,
        start_dt: datetime,
        end_dt: datetime,
        tz: tzinfo = UTC,
        *,
        rule_override: bool = False,
    ) -> list[str]:
        """Evaluate availability rules against a proposed booking window.

        ``tz`` is the zone rules are evaluated in — see
        ``AvailabilityEngine.check_conflicts``. Defaults to UTC so existing
        callers are unaffected.

        Skipped entirely when no engine was wired in (the ~35 tests that
        construct ``SchedulingService(repo)`` directly) or when the user has
        configured no rules. A hard-enforcement violation refuses the
        booking; soft violations are returned as warning messages for the
        caller to surface rather than silently vanishing.

        ``rule_override`` is the clinician saying, after being shown the
        conflicting rules, that they want this booking anyway. Nothing is
        refused: every conflict — hard as well as soft — comes back as a
        warning message, and the hard ones are also recorded on
        ``overridden_rules`` so the caller can note what was pushed past.
        """
        if self._availability_engine is None:
            return []
        result = self._availability_engine.check_conflicts(user_id, start_dt, end_dt, tz=tz)
        hard = [c for c in result.conflicts if c.enforcement == EnforcementLevel.HARD]
        if hard and not rule_override:
            raise RuleViolationError([c.message for c in hard])
        if rule_override:
            self._record_overrides(hard)
            return [c.message for c in result.conflicts]
        return [c.message for c in result.conflicts if c.enforcement == EnforcementLevel.SOFT]

    def _record_overrides(self, hard: list[Conflict]) -> None:
        """Note the hard rules an override pushed past, without duplicates.

        A recurring series checks every occurrence against the same rules, so
        without the de-duplication the same rule type would be recorded once
        per week of the series.
        """
        for conflict in hard:
            entry = {
                "rule_type": conflict.rule_type,
                "enforcement": str(conflict.enforcement),
            }
            if entry not in self.overridden_rules:
                self.overridden_rules.append(entry)

    def _reject_if_overlapping(
        self,
        user_id: str,
        start_dt: datetime,
        end_dt: datetime,
        *,
        exclude_appointment_id: str | None = None,
    ) -> None:
        """Raise if the proposed slot collides with an existing booking.

        Pure collision check against the calendar as it stands — no rules,
        no buffers. ``list_overlapping`` already excludes cancelled
        appointments and treats back-to-back as non-overlapping.
        """
        conflicts = self._repo.list_overlapping(
            user_id, start_dt, end_dt, exclude_appointment_id=exclude_appointment_id
        )
        if conflicts:
            conflicting = conflicts[0]
            raise AppointmentConflictError(
                f"Conflicts with an existing appointment at {conflicting.start_at.isoformat()}"
            )
        self._reject_if_leading(user_id, start_dt, end_dt)

    def _reject_if_leading(self, user_id: str, start_dt: datetime, end_dt: datetime) -> None:
        clash = self._repo.group_meeting_clash(user_id, start_dt, end_dt)
        if clash is not None:
            raise AppointmentConflictError(f"Conflicts with a group session at {clash.isoformat()}")

    def reject_if_taken(self, user_id: str, start_at: datetime, end_at: datetime) -> None:
        """Raise :class:`AppointmentConflictError` if anything booked overlaps.

        The same collision check every create runs, exposed for a caller that
        wants the answer before it writes anything else the booking would
        need. It is not a reservation: the create still runs it again.
        """
        self._reject_if_overlapping(user_id, _as_datetime(start_at), _as_datetime(end_at))

    def _reject_if_really_booked(
        self,
        user_id: str,
        start_dt: datetime,
        end_dt: datetime,
        *,
        exclude_appointment_id: str | None = None,
    ) -> None:
        """Raise if a genuinely committed appointment already occupies this slot.

        Unlike :meth:`_reject_if_overlapping`, ignores other PENDING requests.
        Two holds racing for the same slot both hold it as pending at once —
        that isn't a conflict to fail on, it's exactly the situation whichever
        confirms first is meant to resolve. The loser finds out at its own,
        later confirm attempt, once the winner has become a real, CONFIRMED
        appointment.
        """
        conflicts = [
            c
            for c in self._repo.list_overlapping(
                user_id, start_dt, end_dt, exclude_appointment_id=exclude_appointment_id
            )
            if c.status != AppointmentStatus.PENDING
        ]
        if conflicts:
            conflicting = conflicts[0]
            raise AppointmentConflictError(
                f"Conflicts with an existing appointment at {conflicting.start_at.isoformat()}"
            )
        self._reject_if_leading(user_id, start_dt, end_dt)

    def create_appointment(
        self,
        user_id: str,
        *,
        data: Row,
        tz: tzinfo = UTC,
        rule_override: bool = False,
    ) -> Appointment:
        """Create a single appointment.

        Required keys in data: patient_id, title, start_at, end_at and
        duration_minutes; every other key is optional.

        ``tz`` is the zone availability rules are evaluated in — see
        ``AvailabilityEngine.check_conflicts``. Defaults to UTC.
        """
        patient_id = data.get("patient_id", "")
        if not patient_id:
            raise InvalidAppointmentError("patient_id is required")
        start_at = data.get("start_at")
        end_at = data.get("end_at")
        if not start_at or not end_at:
            raise InvalidAppointmentError("start_at and end_at are required")
        if not isinstance(start_at, datetime | str) or not isinstance(end_at, datetime | str):
            raise InvalidAppointmentError("start_at and end_at must be datetimes")
        duration_minutes = data.get("duration_minutes", 0)
        if not isinstance(duration_minutes, int) or duration_minutes <= 0:
            raise InvalidAppointmentError("duration_minutes must be positive")

        start_dt = _as_datetime(start_at, tz)
        end_dt = _as_datetime(end_at, tz)

        # Request mode. A surface that cannot commit the diary on its own asks
        # for PENDING and supplies the instant the request stops holding its
        # slot; everything else gets the confirmed booking it always got, so no
        # existing caller changes behaviour by upgrading.
        status = self._requested_status(data.get("status"))
        pending_expires_at = self._pending_expiry(status, data.get("pending_expires_at"))

        self._reject_if_overlapping(user_id, start_dt, end_dt)
        self.overridden_rules = []
        self.rule_warnings = self._check_availability_rules(
            user_id, start_dt, end_dt, tz, rule_override=rule_override
        )

        now = _now()
        appointment = Appointment(
            id=str(uuid.uuid4()),
            user_id=user_id,
            patient_id=str(patient_id),
            title=str(data.get("title", "")),
            start_at=start_dt,
            end_at=end_dt,
            duration_minutes=duration_minutes,
            status=status,
            pending_expires_at=pending_expires_at,
            confirmation_token_hash=data.get("confirmation_token_hash"),
            manage_token_hash=data.get("manage_token_hash"),
            session_type=str(data.get("session_type", "individual")),
            appointment_type_id=data.get("appointment_type_id"),
            video_link=data.get("video_link"),
            video_platform=data.get("video_platform"),
            place_of_service=data.get("place_of_service"),
            notes=data.get("notes"),
            note_type=str(data.get("note_type") or "soap"),
            note_inputs=_note_inputs(data.get("note_inputs")),
            created_at=now,
            updated_at=now,
        )
        return self._repo.create(appointment)

    def get_appointment(self, appointment_id: str, user_id: str) -> Appointment:
        """Get a single appointment, raising if not found."""
        appointment = self._repo.get(appointment_id, user_id)
        if not appointment:
            raise AppointmentNotFoundError(appointment_id)
        return appointment

    def list_appointments(
        self, user_id: str, start: str, end: str, *, tz: tzinfo = UTC
    ) -> list[Appointment]:
        """List appointments in a date range.

        ``start``/``end`` without an offset are read as wall-clock in ``tz``,
        so "today" for a New York practice is that practice's midnight-to-
        midnight rather than UTC's. Defaults to UTC.
        """
        return self._repo.list_by_range(user_id, _to_utc(start, tz), _to_utc(end, tz))

    def update_appointment(
        self,
        appointment_id: str,
        user_id: str,
        *,
        tz: tzinfo = UTC,
        rule_override: bool = False,
        **updates: str | int | bool | datetime | None,
    ) -> Appointment:
        """Update fields on an existing appointment.

        ``tz`` is the zone availability rules are evaluated in — see
        ``AvailabilityEngine.check_conflicts``. Defaults to UTC.

        ``datetime`` is in the value type because the time fields genuinely
        take one — they are normalised through ``_as_datetime`` a few lines
        down, exactly as ``create_appointment``'s ``data`` mapping already
        declares. It was missing only because every existing caller forwards a
        ``**dict[str, Any]`` from ``model_dump``, which type-checks against
        anything; the first caller to pass a datetime by name found it.
        """
        appointment = self.get_appointment(appointment_id, user_id)

        allowed_fields = {
            "title",
            "start_at",
            "end_at",
            "duration_minutes",
            "patient_id",
            "appointment_type_id",
            "session_type",
            "video_link",
            "video_platform",
            "provider",
            "meeting_external_id",
            "notes",
            "note_type",
            "note_inputs",
            "status",
            "session_id",
            "google_event_id",
            "google_sync_status",
            "service_code",
            "modifiers",
            "unit_count",
            "place_of_service",
            "diagnosis_codes",
            "client_link_notice",
        }
        for field in updates:
            if field not in allowed_fields:
                raise InvalidAppointmentError(f"Cannot update field: {field}")

        # The calendar accepts or declines a request by setting its status, so
        # leaving PENDING here has to mean what confirm_appointment means. An
        # accept that also moves the time gets the stricter overlap check below
        # instead.
        leaves_pending = (
            appointment.status == AppointmentStatus.PENDING
            and "status" in updates
            and updates["status"] != AppointmentStatus.PENDING
        )
        moves_time = bool({"start_at", "end_at", "duration_minutes"} & updates.keys())
        if leaves_pending and updates["status"] == AppointmentStatus.CONFIRMED and not moves_time:
            self._reject_if_really_booked(
                user_id,
                _as_datetime(appointment.start_at),
                _as_datetime(appointment.end_at),
                exclude_appointment_id=appointment_id,
            )

        for field, value in updates.items():
            setattr(appointment, field, value)
        if leaves_pending:
            appointment.pending_expires_at = None

        # Only re-check collision and availability rules when a time field
        # actually moved — the internal start-session call attaches
        # session_id with no time fields at all and must never see a 409 or
        # 422 here.
        self.rule_warnings = []
        self.overridden_rules = []
        if moves_time:
            appointment.start_at = _as_datetime(appointment.start_at, tz)
            appointment.end_at = _as_datetime(appointment.end_at, tz)
            self._reject_if_overlapping(
                user_id,
                appointment.start_at,
                appointment.end_at,
                exclude_appointment_id=appointment_id,
            )
            self.rule_warnings = self._check_availability_rules(
                user_id,
                appointment.start_at,
                appointment.end_at,
                tz,
                rule_override=rule_override,
            )

        appointment.updated_at = _now()

        # If this appointment is part of a recurring series
        # and was individually edited, mark as exception
        if appointment.recurring_appointment_id:
            appointment.is_exception = True

        return self._repo.update(appointment)

    @staticmethod
    def _requested_status(raw: object) -> AppointmentStatus:
        """The status a create may ask for — confirmed (the default) or pending.

        Nothing else: an appointment cannot be born cancelled, completed or a
        no-show, and letting a caller say so would put the calendar into states
        the rest of the engine has no path to.
        """
        if raw is None:
            return AppointmentStatus.CONFIRMED
        creatable = {AppointmentStatus.CONFIRMED, AppointmentStatus.PENDING}
        try:
            status = AppointmentStatus(str(raw))
        except ValueError:
            raise InvalidAppointmentError(f"Unknown appointment status: {raw}") from None
        if status not in creatable:
            raise InvalidAppointmentError(f"Cannot create an appointment as {status}")
        return status

    @staticmethod
    def _pending_expiry(status: AppointmentStatus, raw: object) -> datetime | None:
        """When a pending request stops holding its slot.

        REQUIRED for a pending appointment, and refused for any other. A
        pending request occupies its slot exactly like a confirmed one, so one
        created without an expiry holds a therapist's hour until somebody
        notices — which, on a queue nobody is watching, is never. Making it
        mandatory here means the footgun cannot be loaded rather than being
        documented and then forgotten.
        """
        if status is not AppointmentStatus.PENDING:
            if raw is not None:
                raise InvalidAppointmentError(
                    "pending_expires_at is only meaningful for a pending appointment"
                )
            return None
        if raw is None:
            raise InvalidAppointmentError("A pending appointment must carry pending_expires_at")
        if isinstance(raw, datetime):
            return raw
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))

    def confirm_appointment(self, appointment_id: str, user_id: str) -> Appointment:
        """Accept a pending request: it becomes an ordinary booking.

        The expiry goes with it — once confirmed there is nothing left to
        expire, and leaving the timestamp behind would arm the sweep against a
        real appointment. Re-checks for a collision first: the slot a request
        held may have been double-booked by something else that landed while
        it sat pending, and confirming into that collision would silently
        double-book the calendar.
        """
        appointment = self.get_appointment(appointment_id, user_id)
        if appointment.status != AppointmentStatus.PENDING:
            raise InvalidAppointmentError(
                f"Only a pending appointment can be confirmed (this one is {appointment.status})"
            )
        self._reject_if_really_booked(
            user_id,
            _as_datetime(appointment.start_at),
            _as_datetime(appointment.end_at),
            exclude_appointment_id=appointment_id,
        )
        appointment.status = AppointmentStatus.CONFIRMED
        appointment.pending_expires_at = None
        appointment.updated_at = _now()
        return self._repo.update(appointment)

    def finalize_lapsed_hold(self, appointment_id: str, user_id: str) -> Appointment:
        """Revive a hold that expired before anyone confirmed it.

        Only a cancelled row that still carries its confirmation token
        qualifies — that is what distinguishes a lapsed hold (sweep-
        cancelled, hash intact) from a clinician-cancelled appointment
        (hash cleared on cancel) or an ordinary cancellation. Re-checks for
        a collision, same as :meth:`confirm_appointment`: the slot may have
        been taken by somebody else since it lapsed.
        """
        appointment = self.get_appointment(appointment_id, user_id)
        if (
            appointment.status != AppointmentStatus.CANCELLED
            or appointment.confirmation_token_hash is None
        ):
            raise InvalidAppointmentError(
                f"Appointment {appointment_id} is not a lapsed hold that can be revived"
            )
        self._reject_if_really_booked(
            user_id,
            _as_datetime(appointment.start_at),
            _as_datetime(appointment.end_at),
            exclude_appointment_id=appointment_id,
        )
        appointment.status = AppointmentStatus.CONFIRMED
        appointment.pending_expires_at = None
        appointment.updated_at = _now()
        return self._repo.update(appointment)

    def expire_pending_appointments(self, user_id: str) -> list[Appointment]:
        """Release the slots held by requests nobody answered in time.

        Cancels rather than deletes, so the request is still visible as
        something that was asked for and lapsed — which is what a patient who
        rings back to ask "did you get my request?" needs somebody to be able
        to see. Returns what it expired so the caller can tell whoever asked.
        """
        expired: list[Appointment] = []
        for appointment in self._repo.list_expired_pending(user_id, _now()):
            appointment.status = AppointmentStatus.CANCELLED
            appointment.pending_expires_at = None
            appointment.updated_at = _now()
            # A hold nobody answered is late by the clock and chargeable to
            # nobody. Saying so explicitly matters: left unset, a lapsed
            # request would be indistinguishable from a patient who cancelled
            # at the last minute, and the difference is a fee.
            appointment.cancelled_at = _now()
            appointment.cancelled_by = CancellationActor.SYSTEM
            appointment.cancelled_by_id = None
            appointment.late_cancellation = False
            expired.append(self._repo.update(appointment))
        return expired

    def reschedule_appointment(
        self,
        appointment_id: str,
        user_id: str,
        *,
        start_at: datetime,
        tz: tzinfo = UTC,
        record: ChangeRecord | None = None,
    ) -> Appointment:
        """Move an appointment to a new time, leaving two rows behind.

        A move is not an edit. One slot is given up and another is taken, and
        both of those happened — so the original is CANCELLED, carrying the
        full cancellation record, and a NEW appointment is created at the new
        time. ``superseded_by_id`` links them, which is what distinguishes a
        move from an outright cancellation: both are cancelled rows, and only
        one of them still has a patient coming.

        Updating ``start_at`` in place would be less code and worse history.
        The abandoned slot — the thing a late-change fee is charged for —
        would be overwritten, and a patient who moved the same appointment
        three times would leave one row that remembered only the last move.

        Returns the NEW appointment. Its id differs from the one passed in;
        callers holding the old id are holding a cancelled row.

        The new time is vetted BEFORE anything is written and the whole thing
        is one transaction, so a patient who gives up their Tuesday cannot
        discover that Thursday was gone all along and now they have neither.
        """
        original = self.get_appointment(appointment_id, user_id)
        duration = original.duration_minutes
        start_dt = _as_datetime(start_at, tz)
        end_dt = start_dt + timedelta(minutes=duration)

        # The original still occupies its own slot at this point, so exclude it
        # — otherwise a move that overlaps the old time collides with itself.
        self._reject_if_overlapping(
            user_id, start_dt, end_dt, exclude_appointment_id=appointment_id
        )
        self.overridden_rules = []
        self.rule_warnings = self._check_availability_rules(user_id, start_dt, end_dt, tz)

        now = _now()
        replacement = Appointment(
            id=str(uuid.uuid4()),
            user_id=original.user_id,
            patient_id=original.patient_id,
            title=original.title,
            start_at=start_dt,
            end_at=end_dt,
            duration_minutes=duration,
            # A moved request is still a request; a moved booking is still
            # booked. Rescheduling is not the moment to decide either.
            status=original.status,
            session_type=original.session_type,
            appointment_type_id=original.appointment_type_id,
            # A link with a vendor handle beside it was issued FOR the old
            # time and is about to be released, so it must not follow the
            # booking to the new one. A link with no handle is a standing room
            # — a permanent waiting room, a URL somebody pasted — and that
            # does follow, because it is where the practice meets people.
            video_link=None if original.meeting_external_id else original.video_link,
            video_platform=original.video_platform,
            # Which service, but not which meeting. The caller asks the
            # provider for a room at the new time.
            provider=original.provider,
            notes=original.notes,
            note_type=original.note_type,
            # Series membership travels, and a moved occurrence is by
            # definition no longer where the pattern put it.
            recurrence_rule=original.recurrence_rule,
            recurring_appointment_id=original.recurring_appointment_id,
            recurrence_index=original.recurrence_index,
            is_exception=True if original.recurring_appointment_id else original.is_exception,
            pending_expires_at=original.pending_expires_at,
            created_at=now,
            updated_at=now,
        )
        # Deliberately NOT carried across:
        #   meeting_external_id — the vendor's handle for the meeting at the
        #     OLD time, which the cancellation releases. Carrying it would
        #     point the new row at a meeting that is being deleted, and the
        #     patient at a room that refuses them.
        #   google_event_id / google_calendar_id / google_sync_status, ical_*,
        #     ehr_appointment_url — those identify the external event for the
        #     OLD time. Copying them would point two rows at one event and
        #     make the next sync delete or overwrite the wrong one.
        #   session_id — the clinical session, which belongs to the encounter
        #     that did or did not happen at the original time.
        #   confirmation_token_hash, manage_token_hash — the old hold's credentials.
        #   reminder_24h_sent / reminder_1h_sent — reminders for the new time
        #     have not been sent, and resetting them is the point.
        #   client_link_notice — the new time has not been sent to the client
        #     either, so the move sends it.
        #   service_code / modifiers / unit_count / place_of_service /
        #     diagnosis_codes — entered against a visit that has not occurred.
        created = self._repo.create(replacement)

        original.status = AppointmentStatus.CANCELLED
        original.pending_expires_at = None
        original.confirmation_token_hash = None
        original.superseded_by_id = created.id
        original.cancelled_at = now
        original.updated_at = now
        change = record or ChangeRecord()
        original.cancelled_by = change.by
        original.cancelled_by_id = change.by_id
        original.late_cancellation = change.late
        original.late_change_acknowledged = change.acknowledged
        self._repo.update(original)

        return created

    def cancel_appointment(
        self,
        appointment_id: str,
        user_id: str,
        *,
        record: ChangeRecord | None = None,
        skip: bool = False,
    ) -> Appointment:
        """Cancel a single appointment.

        ``skip`` marks a series occurrence as skipped: the client is not
        coming that week and the series carries on. Refused on an appointment
        that is not part of a series, where there is nothing to carry on.

        Clears any confirmation token along with it — once a clinician has
        cancelled a hold in-app, its link must stop working. This is the
        signal that tells the confirm endpoint a cancelled-with-a-hash row
        apart from this one is a lapsed hold rather than a killed one: the
        expiry sweep deliberately leaves the hash in place.

        Records WHO cancelled and WHEN, because a practice's notice period is
        a fee boundary rather than a permission one: anybody may cancel at any
        time, so the row is the only thing that can afterwards distinguish a
        chargeable late cancellation from a clinician rearranging their own
        week. ``late`` is decided by the caller, which is the layer that knows
        the practice's policy — and is frozen here rather than derived on read,
        since an editable policy would otherwise rewrite the past.

        Omitting ``record`` means the clinician cancelled with nothing else
        recorded, which is what every in-app cancel has always been. Callers
        acting for somebody else say so.
        """
        appointment = self.get_appointment(appointment_id, user_id)
        if skip and not appointment.recurring_appointment_id:
            raise InvalidAppointmentError(
                f"Appointment {appointment_id} is not part of a series, so it cannot be skipped"
            )
        appointment.status = AppointmentStatus.CANCELLED
        appointment.skipped = skip
        appointment.pending_expires_at = None
        appointment.confirmation_token_hash = None
        record = record or ChangeRecord()
        appointment.cancelled_at = _now()
        appointment.cancelled_by = record.by
        appointment.cancelled_by_id = record.by_id
        appointment.late_cancellation = record.late
        appointment.late_change_acknowledged = record.acknowledged
        appointment.updated_at = _now()
        return self._repo.update(appointment)

    def restore_appointment(self, appointment_id: str, user_id: str) -> Appointment:
        """Undo a cancellation, putting the appointment back where it was.

        Only an outright cancellation qualifies: a row a move left behind has
        its replacement already booked, and restoring it would book the
        patient twice. Re-checks for a collision first, because the slot may
        have been given to somebody else since.

        The cancellation record is cleared rather than kept. An undone
        cancellation did not happen as far as anybody downstream is
        concerned — left in place, a restored appointment would still read as
        cancelled late to the patient who was never told it was cancelled at
        all. The audit trail is where the round trip is remembered.
        """
        appointment = self.get_appointment(appointment_id, user_id)
        if appointment.status != AppointmentStatus.CANCELLED or appointment.superseded_by_id:
            raise InvalidAppointmentError(
                f"Appointment {appointment_id} is not a cancellation that can be undone"
            )
        self._reject_if_overlapping(
            user_id,
            _as_datetime(appointment.start_at),
            _as_datetime(appointment.end_at),
            exclude_appointment_id=appointment_id,
        )
        appointment.status = AppointmentStatus.CONFIRMED
        appointment.skipped = False
        appointment.cancelled_at = None
        appointment.cancelled_by = None
        appointment.cancelled_by_id = None
        appointment.late_cancellation = None
        appointment.late_change_acknowledged = None
        appointment.updated_at = _now()
        return self._repo.update(appointment)

    def list_patient_appointments(self, user_id: str, patient_id: str) -> list[Appointment]:
        """List all appointments for a specific patient."""
        return self._repo.list_by_patient(user_id, patient_id)

    # --- Recurring appointment operations ---

    def create_recurring(
        self,
        user_id: str,
        *,
        data: Row,
        recurrence: dict[str, str | int | None],
        tz: tzinfo = UTC,
        rule_override: bool = False,
    ) -> list[Appointment]:
        """Create a recurring appointment series using fan-out pattern.

        data: appointment fields (patient_id, title, start_at, end_at, etc.)
        recurrence: keys frequency, timezone, end_date (optional), count (optional)

        ``tz`` is the zone availability rules are evaluated in for each
        occurrence — see ``AvailabilityEngine.check_conflicts``. Independent
        of ``recurrence["timezone"]``, which drives occurrence expansion.
        Defaults to UTC.
        """
        frequency = str(recurrence.get("frequency", ""))
        timezone = str(recurrence.get("timezone", "UTC"))
        end_date = recurrence.get("end_date")
        count = recurrence.get("count")

        try:
            freq = RecurrenceFrequency(frequency)
        except ValueError as e:
            raise InvalidRecurrenceError(f"Invalid frequency: {frequency}") from e

        patient_id = data.get("patient_id", "")
        if not patient_id:
            raise InvalidAppointmentError("patient_id is required")
        start_at_str = data.get("start_at", "")
        end_at_str = data.get("end_at", "")
        if not start_at_str or not end_at_str:
            raise InvalidAppointmentError("start_at and end_at are required")
        duration_minutes = data.get("duration_minutes", 0)
        if not isinstance(duration_minutes, int) or duration_minutes <= 0:
            raise InvalidAppointmentError("duration_minutes must be positive")

        start_dt = datetime.fromisoformat(str(start_at_str).replace("Z", "+00:00"))
        end_dt = datetime.fromisoformat(str(end_at_str).replace("Z", "+00:00"))
        appt_duration = end_dt - start_dt

        parsed_end_date: date_type | None = None
        if end_date:
            parsed_end_date = date_type.fromisoformat(str(end_date))

        parsed_count: int | None = int(count) if count is not None else None

        occurrences = RecurrenceGenerator.generate(
            start_at=start_dt,
            frequency=freq,
            timezone=timezone,
            end_date=parsed_end_date,
            count=parsed_count,
        )

        master_id = str(uuid.uuid4())
        now = _now()
        rrule_str = f"FREQ={freq.value.upper()}"
        if freq == RecurrenceFrequency.BIWEEKLY:
            rrule_str = "FREQ=WEEKLY;INTERVAL=2"

        # One colliding occurrence fails the whole series rather than
        # silently dropping it: nothing is written via create_batch until
        # every occurrence has cleared the collision check, so a rejection
        # here leaves the calendar untouched instead of half-booked.
        appointments: list[Appointment] = []
        warnings: list[str] = []
        self.overridden_rules = []
        for idx, occ_start in enumerate(occurrences):
            occ_end = occ_start + appt_duration
            # RecurrenceGenerator returns naive-UTC datetimes; the repo's
            # overlap query and the rule check both compare them against
            # aware timestamps from the non-recurring create path, so they
            # need a UTC tzinfo to compare / localize.
            occ_start_aware = (
                occ_start.replace(tzinfo=UTC) if occ_start.tzinfo is None else occ_start
            )
            occ_end_aware = occ_end.replace(tzinfo=UTC) if occ_end.tzinfo is None else occ_end
            self._reject_if_overlapping(user_id, occ_start_aware, occ_end_aware)
            warnings.extend(
                self._check_availability_rules(
                    user_id,
                    occ_start_aware,
                    occ_end_aware,
                    tz,
                    rule_override=rule_override,
                )
            )
            appt = Appointment(
                id=master_id if idx == 0 else str(uuid.uuid4()),
                user_id=user_id,
                patient_id=str(patient_id),
                title=str(data.get("title", "")),
                start_at=occ_start_aware,
                end_at=occ_end_aware,
                duration_minutes=duration_minutes,
                status=AppointmentStatus.CONFIRMED,
                session_type=str(data.get("session_type", "individual")),
                video_link=data.get("video_link"),
                video_platform=data.get("video_platform"),
                notes=data.get("notes"),
                note_type=str(data.get("note_type") or "soap"),
                recurrence_rule=rrule_str,
                recurring_appointment_id=master_id,
                recurrence_index=idx,
                created_at=now,
                updated_at=now,
            )
            appointments.append(appt)

        self.rule_warnings = warnings
        return self._repo.create_batch(appointments)

    def edit_future_occurrences(
        self,
        appointment_id: str,
        user_id: str,
        **updates: str | int | bool | None,
    ) -> list[Appointment]:
        """Update all future occurrences in a recurring series."""
        appointment = self.get_appointment(appointment_id, user_id)
        if not appointment.recurring_appointment_id:
            raise InvalidAppointmentError("Appointment is not part of a recurring series")

        future = self._repo.list_by_recurring_id(
            user_id, appointment.recurring_appointment_id, after=appointment.start_at
        )
        now = _now()
        allowed_fields = {
            "title",
            "session_type",
            "video_link",
            "video_platform",
            "notes",
            "note_type",
        }
        for appt in future:
            for field, value in updates.items():
                if field in allowed_fields:
                    setattr(appt, field, value)
            appt.updated_at = now
        for appt in future:
            self._repo.update(appt)
        return future

    def cancel_future_occurrences(
        self,
        appointment_id: str,
        user_id: str,
    ) -> list[Appointment]:
        """Cancel all future occurrences in a recurring series."""
        appointment = self.get_appointment(appointment_id, user_id)
        if not appointment.recurring_appointment_id:
            raise InvalidAppointmentError("Appointment is not part of a recurring series")

        future = self._repo.list_by_recurring_id(
            user_id, appointment.recurring_appointment_id, after=appointment.start_at
        )
        now = _now()
        for appt in future:
            appt.status = AppointmentStatus.CANCELLED
            appt.updated_at = now
            self._repo.update(appt)
        return future
