# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The appointment type a scheduling request names, checked as the caller's own.

A colleague's type and a made-up id get the same 404, so the answer confirms nothing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..api_errors import NotFoundError

if TYPE_CHECKING:
    from ..scheduling_engine.models.appointment_type import AppointmentType
    from ..scheduling_engine.repositories.appointment_type import AppointmentTypeRepository


def own_appointment_type(
    type_repo: AppointmentTypeRepository, appointment_type_id: str, user_id: str
) -> AppointmentType:
    """The caller's appointment type, or 404 ``Appointment type not found``."""
    appointment_type = type_repo.get(appointment_type_id, user_id)
    if appointment_type is None:
        raise NotFoundError(f"Appointment type not found: {appointment_type_id}")
    return appointment_type


def apply_appointment_type(
    data: dict[str, object],
    *,
    user_id: str,
    type_repo: AppointmentTypeRepository,
    requested_provider: str | None = None,
) -> None:
    """Let a chosen appointment type speak for the appointment's label.

    When the caller names a type, that type is authoritative: ``session_type``
    is overwritten with its name so the id and the label cannot drift apart.
    The caller still sends its own duration, because a clinician may
    legitimately book a longer-than-usual session of a type.

    Where the visit happens is the one other thing a type supplies, and only
    when the booking says nothing about it: no place of service, no video
    service asked for, no link. Then the exact place of service the type was
    last booked with is used (11, 02 or 10, the clinician's own code, never
    translated), so a type last booked by video books by video again. A type
    never booked with one leaves it unset.

    Mutates ``data`` in place. Raises ``NotFoundError`` for a type that is not
    this clinician's, which also stops one clinician booking against another's
    type inside a shared practice.
    """
    appointment_type_id = data.get("appointment_type_id")
    if not appointment_type_id:
        return
    appointment_type = own_appointment_type(type_repo, str(appointment_type_id), user_id)
    data["session_type"] = appointment_type.name
    says_where = data.get("place_of_service") or data.get("video_link") or requested_provider
    if not says_where and appointment_type.last_place_of_service is not None:
        data["place_of_service"] = appointment_type.last_place_of_service
