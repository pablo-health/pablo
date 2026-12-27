# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The new row a move books: the appointment at another time, or with another clinician."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from ..models.appointment import Appointment

if TYPE_CHECKING:
    from datetime import datetime


def moved_copy(
    original: Appointment, start_at: datetime, end_at: datetime, now: datetime
) -> Appointment:
    """*original* booked again, ``start_at`` to ``end_at``, as a new row for the caller to save."""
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
    return Appointment(
        id=str(uuid.uuid4()),
        user_id=original.user_id,
        patient_id=original.patient_id,
        title=original.title,
        start_at=start_at,
        end_at=end_at,
        duration_minutes=original.duration_minutes,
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
