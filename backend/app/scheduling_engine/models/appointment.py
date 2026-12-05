# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Appointment domain model."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any


class AppointmentStatus(StrEnum):
    # Requested, not yet agreed to by the practice. A booking surface that
    # cannot commit the diary on its own — a booking form, an assistant taking
    # a call — creates one of these and someone confirms it.
    #
    # A PENDING appointment OCCUPIES ITS SLOT. Availability treats everything
    # that is not cancelled as busy, so a requested time is not offered to
    # somebody else while it is being decided. That is the behaviour you want
    # and it is also why ``pending_expires_at`` exists: without an expiry, a
    # request nobody gets round to answering holds a slot for ever, and a queue
    # left unread quietly eats the calendar.
    PENDING = "pending"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    NO_SHOW = "no_show"
    COMPLETED = "completed"


class RecurrenceFrequency(StrEnum):
    WEEKLY = "weekly"
    BIWEEKLY = "biweekly"
    MONTHLY = "monthly"


class CancellationActor(StrEnum):
    """Who cancelled, which decides whether a late cancellation means anything.

    A practice's notice period is a fee boundary, not a permission one — anyone
    may cancel at any time — so the row has to carry enough to tell a
    chargeable cancellation from one that could never be. A clinician
    rearranging their own week and a hold nobody answered are both late by the
    clock and neither is the patient's doing.

    The values mirror ``models.audit.ACTOR_TYPE_*`` deliberately, and are
    restated rather than imported: this package talks to repository ABCs and
    knows nothing about the audit log, and a cross-layer import to save three
    strings would be the wrong trade.
    """

    PATIENT = "patient"
    CLINICIAN = "clinician"
    SYSTEM = "system"


@dataclass(frozen=True)
class ChangeRecord:
    """Who gave up a slot, and on what terms.

    The four facts always travel together and are only meaningful together —
    "late" says nothing useful without who, and an acknowledgement means
    nothing attached to a change that was not late. Passing them as one value
    keeps that grouping visible instead of spreading it across a parameter
    list where a caller can supply half of it.
    """

    by: str = CancellationActor.CLINICIAN
    by_id: str | None = None
    late: bool | None = None
    acknowledged: bool | None = None


@dataclass
class Appointment:
    """A scheduled appointment between a therapist and patient.

    Represents a single time slot. For recurring series, each occurrence
    is a separate Appointment sharing the same recurring_appointment_id.
    """

    id: str
    user_id: str
    patient_id: str
    title: str
    start_at: datetime
    end_at: datetime
    duration_minutes: int
    status: str  # AppointmentStatus value
    session_type: str  # the type's name as booked; see appointment_type_id
    #: Which ``appointment_types`` row this is an instance of.
    #:
    #: None when the type was deleted, or when a legacy row's ``session_type``
    #: matched no type at backfill time. Both mean "we cannot tell which type
    #: this was", which is worth surfacing rather than guessing.
    appointment_type_id: str | None = None
    video_link: str | None = None
    video_platform: str | None = None
    #: Which meeting provider made the link, normalised — ``google_meet``,
    #: ``zoom``, ``doxy_me`` or ``manual``.
    #:
    #: NOT the same as ``video_platform``, which is a free label a clinician
    #: chose from a list and which nothing acts on. This is the registry key,
    #: so it decides who cancels the meeting when the appointment is cancelled
    #: and who is asked for a new one when it moves. None on an in-person
    #: appointment and on every row booked before providers existed.
    provider: str | None = None
    #: The vendor's own handle for the meeting, where the vendor issues one.
    #: Never a patient identifier.
    meeting_external_id: str | None = None
    #: What a verified vendor webhook said about the call. All None unless the
    #: practice runs one, which most do not.
    telehealth_checked_in_at: datetime | None = None
    telehealth_started_at: datetime | None = None
    telehealth_ended_at: datetime | None = None
    notes: str | None = None
    # Registry key for the note generated when a session is started from this
    # appointment. Defaults to SOAP, mirroring notes.note_type.
    note_type: str = "soap"
    # Values for the note type's declared inputs, copied onto the note when
    # the session starts.
    note_inputs: dict[str, str] | None = None

    # Recurrence
    recurrence_rule: str | None = None
    recurring_appointment_id: str | None = None
    recurrence_index: int | None = None
    is_exception: bool = False

    # External sync — Google Calendar
    google_event_id: str | None = None
    google_calendar_id: str | None = None
    google_sync_status: str | None = None

    # External sync — EHR iCal feed
    ical_uid: str | None = None
    ical_source: str | None = None  # "simplepractice" | "sessions_health"
    ical_sync_status: str | None = None  # "synced" | "deleted"
    ehr_appointment_url: str | None = None

    # Followed from someone else's calendar — see outside_sessions. Where the
    # event lives ("google_calendar", "ical:<source>") and its id there; the
    # time comes from that event, and nothing is ever pushed back to it.
    outside_source: str | None = None
    outside_event_id: str | None = None
    # The followed calendar that event is on; None for a feed.
    outside_calendar_id: str | None = None
    # When this was booked without asking because the event's title named the
    # client; set once, never cleared. And when the clinician acknowledged it.
    # See ``outside_sessions``.
    auto_booked_at: datetime | None = None
    auto_booked_acknowledged_at: datetime | None = None

    # Clinical link
    session_id: str | None = None

    # Billing codes for the visit — CPT service code, up to four modifiers,
    # unit count, place of service, and an ordered ICD-10 diagnosis list
    # (first code is primary). Every field is clinician-entered; nothing
    # here is inferred or defaulted from duration, note content, or
    # anything else.
    service_code: str | None = None
    modifiers: list[str] | None = None
    unit_count: int | None = None
    place_of_service: str | None = None
    diagnosis_codes: list[str] | None = None

    # Reminders
    reminder_24h_sent: bool = False
    reminder_1h_sent: bool = False
    #: Which time and link the client was last sent the video link for, as a
    #: digest; None when nothing has been sent. Lets a re-save send nothing.
    #: See :mod:`app.services.client_video_link_notice`.
    client_link_notice: str | None = None

    # When a PENDING request stops holding its slot. None for every other
    # status. Whoever creates the request decides the instant — the rules that
    # determine it (how much notice a practice wants, how long it is willing to
    # sit on a request) belong to the surface that took the booking, not here.
    pending_expires_at: datetime | None = None

    # SHA-256 of the confirmation token mailed to the booker on a hold
    # created through a booking link that requires email confirmation.
    # Set only while status is 'pending'; the raw token itself is never
    # stored. None for every appointment that never went through that path.
    confirmation_token_hash: str | None = None
    # SHA-256 of the hold's manage token, the one returned to whoever booked
    # it: it views and cancels the booking, and never confirms it.
    manage_token_hash: str | None = None

    # --- Cancellation record ------------------------------------------------
    #
    # Set together, only when the status becomes cancelled, and never cleared.
    # ``updated_at`` cannot stand in for ``cancelled_at``: any later edit moves
    # it, so by the time a fee is worked out the timestamp may say nothing
    # about when the slot was actually given up.
    #
    # All three are None on a row cancelled before this was recorded, which is
    # honestly "not known" rather than a claim that it was early, by nobody, or
    # on time.
    cancelled_at: datetime | None = None
    cancelled_by: str | None = None  # CancellationActor value
    cancelled_by_id: str | None = None  # None for SYSTEM, which is nobody

    # The appointment that replaced this one when it was rescheduled.
    #
    # A move is not an edit. It is one slot given up and another taken, so it
    # leaves two rows: this one CANCELLED and carrying the full cancellation
    # record above, and a new one at the new time. The link is what separates
    # "they moved" from "they cancelled outright" — both are cancelled rows,
    # and only one of them still has a patient coming.
    #
    # Keeping both rows is also what makes a move history exist at all. Moving
    # a row in place overwrites ``start_at``, so the abandoned slot — the thing
    # a late-change fee is actually charged for — stops existing, and only the
    # most recent move could ever be reconstructed.
    superseded_by_id: str | None = None

    # A cancelled occurrence of a series that the series carries on past: the
    # client is not coming that week and nothing else changes. Set with the
    # cancellation, only on a series occurrence, and cleared when the
    # cancellation is undone. False on every other row.
    skipped: bool = False

    # Whether the person was told the change fell inside the notice period and
    # went ahead anyway. Set only alongside a late change.
    #
    # Worth being precise about what this proves: it is an attestation made by
    # the caller, not evidence that a human read a dialog. It is worth
    # recording because the API REFUSES a late change that does not carry it —
    # so a client cannot reach this state without having been handed the
    # warning to show. That is the same standing as any click-through consent:
    # good evidence, not proof.
    late_change_acknowledged: bool | None = None

    # Whether the notice given fell short of the practice's cancellation
    # window. Frozen here at the moment of cancelling rather than derived on
    # read, because the policy is editable: recomputing later would silently
    # rewrite whether a past cancellation was chargeable every time a practice
    # changed its mind about the notice period.
    late_cancellation: bool | None = None

    created_at: datetime | None = None
    updated_at: datetime | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Appointment:
        """Create Appointment from dictionary."""
        return cls(
            id=data["id"],
            user_id=data["user_id"],
            patient_id=data["patient_id"],
            title=data["title"],
            start_at=data["start_at"],
            end_at=data["end_at"],
            duration_minutes=data["duration_minutes"],
            status=data["status"],
            session_type=data["session_type"],
            appointment_type_id=data.get("appointment_type_id"),
            video_link=data.get("video_link"),
            video_platform=data.get("video_platform"),
            provider=data.get("provider"),
            meeting_external_id=data.get("meeting_external_id"),
            telehealth_checked_in_at=data.get("telehealth_checked_in_at"),
            telehealth_started_at=data.get("telehealth_started_at"),
            telehealth_ended_at=data.get("telehealth_ended_at"),
            notes=data.get("notes"),
            note_type=data.get("note_type") or "soap",
            note_inputs=data.get("note_inputs"),
            recurrence_rule=data.get("recurrence_rule"),
            recurring_appointment_id=data.get("recurring_appointment_id"),
            recurrence_index=data.get("recurrence_index"),
            is_exception=data.get("is_exception", False),
            google_event_id=data.get("google_event_id"),
            google_calendar_id=data.get("google_calendar_id"),
            google_sync_status=data.get("google_sync_status"),
            ical_uid=data.get("ical_uid"),
            ical_source=data.get("ical_source"),
            ical_sync_status=data.get("ical_sync_status"),
            ehr_appointment_url=data.get("ehr_appointment_url"),
            outside_source=data.get("outside_source"),
            outside_event_id=data.get("outside_event_id"),
            outside_calendar_id=data.get("outside_calendar_id"),
            auto_booked_at=data.get("auto_booked_at"),
            auto_booked_acknowledged_at=data.get("auto_booked_acknowledged_at"),
            session_id=data.get("session_id"),
            service_code=data.get("service_code"),
            modifiers=data.get("modifiers"),
            unit_count=data.get("unit_count"),
            place_of_service=data.get("place_of_service"),
            diagnosis_codes=data.get("diagnosis_codes"),
            reminder_24h_sent=data.get("reminder_24h_sent", False),
            reminder_1h_sent=data.get("reminder_1h_sent", False),
            client_link_notice=data.get("client_link_notice"),
            pending_expires_at=data.get("pending_expires_at"),
            confirmation_token_hash=data.get("confirmation_token_hash"),
            manage_token_hash=data.get("manage_token_hash"),
            cancelled_at=data.get("cancelled_at"),
            cancelled_by=data.get("cancelled_by"),
            cancelled_by_id=data.get("cancelled_by_id"),
            late_cancellation=data.get("late_cancellation"),
            superseded_by_id=data.get("superseded_by_id"),
            skipped=bool(data.get("skipped", False)),
            late_change_acknowledged=data.get("late_change_acknowledged"),
            created_at=data.get("created_at"),
            updated_at=data.get("updated_at"),
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for storage."""
        return {
            "id": self.id,
            "user_id": self.user_id,
            "patient_id": self.patient_id,
            "title": self.title,
            "start_at": self.start_at,
            "end_at": self.end_at,
            "duration_minutes": self.duration_minutes,
            "status": self.status,
            "session_type": self.session_type,
            "appointment_type_id": self.appointment_type_id,
            "video_link": self.video_link,
            "video_platform": self.video_platform,
            "provider": self.provider,
            "meeting_external_id": self.meeting_external_id,
            "telehealth_checked_in_at": self.telehealth_checked_in_at,
            "telehealth_started_at": self.telehealth_started_at,
            "telehealth_ended_at": self.telehealth_ended_at,
            "notes": self.notes,
            "note_type": self.note_type,
            "note_inputs": self.note_inputs,
            "recurrence_rule": self.recurrence_rule,
            "recurring_appointment_id": self.recurring_appointment_id,
            "recurrence_index": self.recurrence_index,
            "is_exception": self.is_exception,
            "google_event_id": self.google_event_id,
            "google_calendar_id": self.google_calendar_id,
            "google_sync_status": self.google_sync_status,
            "ical_uid": self.ical_uid,
            "ical_source": self.ical_source,
            "ical_sync_status": self.ical_sync_status,
            "ehr_appointment_url": self.ehr_appointment_url,
            "outside_source": self.outside_source,
            "outside_event_id": self.outside_event_id,
            "outside_calendar_id": self.outside_calendar_id,
            "auto_booked_at": self.auto_booked_at,
            "auto_booked_acknowledged_at": self.auto_booked_acknowledged_at,
            "session_id": self.session_id,
            "service_code": self.service_code,
            "modifiers": self.modifiers,
            "unit_count": self.unit_count,
            "place_of_service": self.place_of_service,
            "diagnosis_codes": self.diagnosis_codes,
            "pending_expires_at": self.pending_expires_at,
            "confirmation_token_hash": self.confirmation_token_hash,
            "manage_token_hash": self.manage_token_hash,
            "reminder_24h_sent": self.reminder_24h_sent,
            "reminder_1h_sent": self.reminder_1h_sent,
            "client_link_notice": self.client_link_notice,
            "cancelled_at": self.cancelled_at,
            "cancelled_by": self.cancelled_by,
            "cancelled_by_id": self.cancelled_by_id,
            "late_cancellation": self.late_cancellation,
            "superseded_by_id": self.superseded_by_id,
            "skipped": self.skipped,
            "late_change_acknowledged": self.late_change_acknowledged,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
