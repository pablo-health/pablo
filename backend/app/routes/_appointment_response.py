# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""An appointment as its own clinician's calendar answers it: the whole record."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..models.scheduling import AppointmentResponse

if TYPE_CHECKING:
    from ..models.enums import SessionStatus
    from ..scheduling_engine.models.appointment import Appointment


def to_response(
    appt: Appointment,
    *,
    patient_name: str | None = None,
    session_status: SessionStatus | None = None,
    warnings: list[str] | None = None,
) -> AppointmentResponse:
    return AppointmentResponse(
        id=appt.id,
        user_id=appt.user_id,
        patient_id=appt.patient_id,
        title=appt.title,
        patient_name=patient_name,
        start_at=appt.start_at,
        end_at=appt.end_at,
        duration_minutes=appt.duration_minutes,
        status=appt.status,
        session_type=appt.session_type,
        pending_expires_at=appt.pending_expires_at,
        skipped=appt.skipped,
        video_link=appt.video_link,
        video_platform=appt.video_platform,
        provider=appt.provider,
        meeting_external_id=appt.meeting_external_id,
        notes=appt.notes,
        note_type=appt.note_type,
        note_inputs=appt.note_inputs,
        recurrence_rule=appt.recurrence_rule,
        recurring_appointment_id=appt.recurring_appointment_id,
        recurrence_index=appt.recurrence_index,
        is_exception=appt.is_exception,
        google_event_id=appt.google_event_id,
        google_sync_status=appt.google_sync_status,
        ical_uid=appt.ical_uid,
        ical_source=appt.ical_source,
        ical_sync_status=appt.ical_sync_status,
        ehr_appointment_url=appt.ehr_appointment_url,
        outside_source=appt.outside_source,
        outside_event_id=appt.outside_event_id,
        appointment_type_id=appt.appointment_type_id,
        session_id=appt.session_id,
        session_status=session_status,
        service_code=appt.service_code,
        modifiers=appt.modifiers,
        unit_count=appt.unit_count,
        place_of_service=appt.place_of_service,
        diagnosis_codes=appt.diagnosis_codes,
        created_at=appt.created_at,
        updated_at=appt.updated_at,
        warnings=warnings or [],
    )
