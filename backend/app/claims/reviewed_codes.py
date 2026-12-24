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
from ..notes.mdm_review import confirmed_minutes, offers_review, review

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from typing import Any

    from ..models import Note
    from ..repositories.note import NotesRepository
    from ..scheduling_engine.repositories.appointment import AppointmentRepository


@dataclass(frozen=True)
class ReviewedCodes:
    em_code: str
    add_on: str | None
    """``None`` when the note has no psychotherapy, under 16 minutes, or none confirmed."""


ADD_ON_UNDECIDED = "add_on_undecided"
CODE_UNDECIDED = "code_undecided"


@dataclass(frozen=True)
class SignedCodes:
    """What signing writes onto the visit: the review's codes and any open question."""

    em_code: str
    add_on: str | None
    question: str | None
    """``add_on_undecided`` (therapy written, no minutes confirmed) or ``code_undecided``."""
    question_codes: tuple[str, ...] | None
    """For ``code_undecided``: the computed code, then the one the note states."""


def signed_codes(
    note_type: str,
    note_type_version: int | None,
    note_inputs: Mapping[str, str] | None,
    content: Mapping[str, Any] | None,
    psychotherapy_window: Mapping[str, Any] | None,
) -> SignedCodes | None:
    """The codes a note's review gives; ``None`` until all three levels are chosen.

    ``content`` is what the note shows: its edits, else its draft.
    """
    try:
        definition = get_default_registry().get(note_type, note_type_version)
    except KeyError:
        return None
    if definition is None or not offers_review(definition):
        return None
    result = review(definition, note_inputs or {}, content, confirmed_minutes(psychotherapy_window))
    if result.em_code is None:
        return None
    question: str | None = None
    question_codes: tuple[str, ...] | None = None
    if result.em_disagrees and result.dictated_em_code is not None:
        question, question_codes = CODE_UNDECIDED, (result.em_code, result.dictated_em_code)
    elif not result.add_on_known:
        question = ADD_ON_UNDECIDED
    return SignedCodes(result.em_code, result.add_on, question, question_codes)


def note_signed_codes(note: Note) -> SignedCodes | None:
    """:func:`signed_codes` for ``note``, read from what it shows: its edits, else its draft."""
    return signed_codes(
        note.note_type,
        note.note_type_version,
        note.note_inputs,
        note.content_edited or note.content,
        note.psychotherapy_window,
    )


def reviewed_codes(note: Note) -> ReviewedCodes | None:
    """The codes ``note``'s review gives; ``None`` until all three levels are chosen."""
    codes = note_signed_codes(note)
    return ReviewedCodes(em_code=codes.em_code, add_on=codes.add_on) if codes else None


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


__all__ = [
    "ADD_ON_UNDECIDED",
    "CODE_UNDECIDED",
    "ReviewedCodes",
    "SignedCodes",
    "note_signed_codes",
    "reviewed_codes",
    "reviewed_codes_reader",
    "signed_codes",
]
