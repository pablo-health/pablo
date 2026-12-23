# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The codes a visit's note gives its claim, from the note's MDM review.

Once the clinician has chosen all three MDM levels on a note that offers the
review (:mod:`app.notes.mdm_review`), the visit bills that E/M code, plus the
psychotherapy add-on its confirmed minutes give. A visit whose note has no
such review bills as its appointment says.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..notes import get_default_registry
from ..notes.mdm_review import offers_review, review_of_note

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..models import Note
    from ..repositories.note import NotesRepository
    from ..scheduling_engine.repositories.appointment import AppointmentRepository


@dataclass(frozen=True)
class ReviewedCodes:
    em_code: str
    add_on: str | None
    """``None`` when the note has no psychotherapy, under 16 minutes, or none confirmed."""


def reviewed_codes(note: Note) -> ReviewedCodes | None:
    """The codes ``note``'s review gives; ``None`` until all three levels are chosen."""
    try:
        definition = get_default_registry().get(note.note_type, note.note_type_version)
    except KeyError:
        return None
    if definition is None or not offers_review(definition):
        return None
    result = review_of_note(definition, note)
    if result.em_code is None:
        return None
    return ReviewedCodes(em_code=result.em_code, add_on=result.add_on)


def reviewed_codes_reader(
    appointments: AppointmentRepository, notes: NotesRepository, user_id: str
) -> Callable[[str], ReviewedCodes | None]:
    """Reads a visit's reviewed codes through ``user_id``'s own grants."""

    def read(appointment_id: str) -> ReviewedCodes | None:
        appointment = appointments.get(appointment_id, user_id)
        if appointment is None or appointment.session_id is None:
            return None
        note = notes.get_by_session_id(appointment.session_id, user_id)
        return reviewed_codes(note) if note is not None else None

    return read


__all__ = ["ReviewedCodes", "reviewed_codes", "reviewed_codes_reader"]
