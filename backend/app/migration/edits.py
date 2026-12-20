# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Whether a row an import landed has been edited here since.

Undo keeps such a row unless asked, and a preview marks a record changed in
the source and here as a conflict rather than overwrite it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from ..db.models import (
    AppointmentRow,
    NoteRow,
    OutcomeMeasureRow,
    PatientProblemRow,
    PatientRow,
    TherapySessionRow,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_EDITABLE_TABLES: dict[str, Any] = {
    "patient_problems": PatientProblemRow,
    "notes": NoteRow,
    "patients": PatientRow,
    "therapy_sessions": TherapySessionRow,
    "appointments": AppointmentRow,
    "outcome_measures": OutcomeMeasureRow,
}


#: Seconds after the line within which a row's own ``updated_at`` is the
#: landing itself, not a later edit.
_EDIT_GRACE_SECONDS = 5


def edited_since(session: Session, table: str, target_id: str, line: datetime) -> bool:
    """Whether a landed row was changed here after ``line``."""
    model = _EDITABLE_TABLES.get(table)
    if model is None:
        return False
    updated: datetime | None = session.execute(
        select(model.updated_at).where(model.id == target_id)
    ).scalar_one_or_none()
    if updated is None:
        return False
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=UTC)
    if line.tzinfo is None:
        line = line.replace(tzinfo=UTC)
    # The landing's own write sits a moment before ``line``; only an edit
    # beyond this grace counts as the clinician's.
    return (updated - line).total_seconds() > _EDIT_GRACE_SECONDS


__all__ = ["edited_since"]
