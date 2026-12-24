# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The codes a visit's signed note gives its claim, and what stands in the way.

Once the clinician has chosen all three MDM levels on a note that offers the
review (:mod:`app.notes.mdm_review`) and signed it, the visit bills the codes
the note states, else the ones its review computes. A disagreement between the
two, or psychotherapy with no confirmed minutes, is a finding on the claim,
never a silent choice. Any other visit bills as its appointment says.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..notes import get_default_registry
from ..notes.mdm_review import offers_review, review_of_note
from .scrub import Finding

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..models import Note
    from ..models.claims import Claim
    from ..notes.mdm_review import MdmReview
    from ..repositories.note import NotesRepository
    from ..scheduling_engine.repositories.appointment import AppointmentRepository


@dataclass(frozen=True)
class ReviewedCodes:
    em_code: str
    add_on: str | None
    """``None`` when the note has no psychotherapy, under 16 minutes, or none confirmed."""


def _review(note: Note) -> MdmReview | None:
    try:
        definition = get_default_registry().get(note.note_type, note.note_type_version)
    except KeyError:
        return None
    if definition is None or not offers_review(definition):
        return None
    return review_of_note(definition, note)


def reviewed_codes(note: Note) -> ReviewedCodes | None:
    """The codes ``note`` gives; ``None`` until it is signed with all three levels chosen."""
    result = _review(note)
    if result is None or result.em_code is None or note.finalized_at is None:
        return None
    add_on = (result.dictated_add_on or result.add_on) if result.add_on_known else None
    return ReviewedCodes(em_code=result.dictated_em_code or result.em_code, add_on=add_on)


def review_findings(note: Note, *, billed_add_on: bool) -> list[Finding]:
    """What a claim from ``note`` must show: an unsigned note, a disagreement, unknown minutes."""
    result = _review(note)
    if result is None:
        return []
    if note.finalized_at is None:
        return [Finding("warning", "note_unsigned", _UNSIGNED)]
    if result.em_code is None:
        return []
    findings: list[Finding] = []
    if result.em_disagrees:
        findings.append(_disagrees(result.dictated_em_code, result.em_code, "lines[0]"))
    if result.add_on_disagrees:
        findings.append(
            _disagrees(result.dictated_add_on, result.add_on or "no add-on", "lines[1]")
        )
    if not result.add_on_known and not billed_add_on:
        findings.append(Finding("blocking", "add_on_minutes_unconfirmed", _UNCONFIRMED))
    return findings


_UNSIGNED = "The visit's note is not signed yet; the claim uses the appointment's code."
_UNCONFIRMED = "Confirm the psychotherapy minutes on the note to bill the add-on."


def _disagrees(stated: str | None, computed: str, line: str) -> Finding:
    # Names the line, not its cpt: the dialog offers the appointment's codes for a cpt finding.
    return Finding(
        "blocking",
        "note_code_disagrees",
        f"The note states {stated}; its MDM review gives {computed}. "
        "Correct the note or the review.",
        line,
    )


def _visit_note(
    appointments: AppointmentRepository, notes: NotesRepository, user_id: str, appointment_id: str
) -> Note | None:
    appointment = appointments.get(appointment_id, user_id)
    if appointment is None or appointment.session_id is None:
        return None
    return notes.get_by_session_id(appointment.session_id, user_id)


def reviewed_codes_reader(
    appointments: AppointmentRepository, notes: NotesRepository, user_id: str
) -> Callable[[str], ReviewedCodes | None]:
    """Reads a visit's reviewed codes through ``user_id``'s own grants."""

    def read(appointment_id: str) -> ReviewedCodes | None:
        note = _visit_note(appointments, notes, user_id, appointment_id)
        return reviewed_codes(note) if note is not None else None

    return read


def review_findings_reader(
    appointments: AppointmentRepository, notes: NotesRepository, user_id: str
) -> Callable[[Claim], list[Finding]]:
    """Reads a draft claim's :func:`review_findings` through ``user_id``'s own grants.

    A void restates its parent as filed, so it has none.
    """

    def read(claim: Claim) -> list[Finding]:
        visit = next((line for line in claim.lines if line.line_number == 1), None)
        if claim.state != "draft" or claim.frequency_code == "8" or visit is None:
            return []
        if visit.appointment_id is None:
            return []
        note = _visit_note(appointments, notes, user_id, visit.appointment_id)
        if note is None:
            return []
        return review_findings(note, billed_add_on=len(claim.lines) > 1)

    return read


__all__ = [
    "ReviewedCodes",
    "review_findings",
    "review_findings_reader",
    "reviewed_codes",
    "reviewed_codes_reader",
]
