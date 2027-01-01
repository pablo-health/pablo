# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Lookups that several routers share: the caller's practice, and a patient
the caller may act on.

Each one raises the error its routers already answer with, so a route that
moves onto these keeps its status code and its words.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import HTTPException, status

from ..api_errors import BadRequestError, ConflictError, NotFoundError
from ..auth.service import _resolve_practice
from ..db import get_db_session
from ..permissions.clinician_roles import for_client
from ..services.imported_notes import refuse_imported_note
from ..services.note_service import NoteNotFoundError
from ..services.note_signing import current_signature, require_signer
from ..settings import get_settings
from ..supervision import refuse_while_supervised
from .users import _resolve_practice_id_for

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import UploadFile

    from ..billing_access import BillingClient
    from ..models import Note, User
    from ..models.patient import Patient
    from ..repositories.note import NotesRepository
    from ..repositories.patient import PatientRepository
    from ..repositories.session import TherapySessionRepository
    from ..scheduling_engine.models.appointment import Appointment
    from ..scheduling_engine.repositories.appointment import AppointmentRepository
    from ..services.note_service import NoteService


def practice_id_or_409(user: User) -> str:
    """The caller's practice, or 409 when no practice is associated with them yet."""
    practice = _resolve_practice(user.id, user.email)
    if practice is None:
        raise ConflictError("No practice is associated with this account yet.")
    return practice[0]


def practice_id_or_404(user: User) -> str:
    """The caller's practice, or 404 ``NO_PRACTICE`` when there is no mapping."""
    practice_id = _resolve_practice_id_for(user)
    if practice_id is None:
        raise NotFoundError("No practice mapping for this account", code="NO_PRACTICE")
    return practice_id


def client_not_found(_patient_id: str) -> Exception:
    """404 ``Client not found.``, the billing routes' answer."""
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client not found.")


def visit_not_found(_appointment_id: str) -> Exception:
    """404 ``Visit not found.``, the billing routes' answer for a visit."""
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Visit not found.")


def patient_not_found(patient_id: str) -> Exception:
    """404 ``Patient not found`` naming the id, the chart routes' answer."""
    return NotFoundError("Patient not found", {"patient_id": patient_id})


def visible_patient(
    patients: PatientRepository,
    patient_id: str,
    user_id: str,
    not_found: Callable[[str], Exception],
) -> Patient:
    """The patient this clinician may act on, or ``not_found(patient_id)`` raised.

    Through the repository rather than a direct row read, so the clinician's
    access grant decides. A client in another practice's schema is absent from
    the tenant-scoped repository; one this clinician holds no grant on is
    filtered out by the row policy. Both collapse to "not found" on purpose: a
    403 would confirm the id exists.
    """
    patient = patients.get(patient_id, user_id)
    if patient is None:
        raise not_found(patient_id)
    return patient


def require_source_note(
    notes: NotesRepository, note_id: str | None, patient_id: str, user_id: str
) -> None:
    """404 ``Source note not found`` unless the caller may read the note and it is this patient's.

    The same answer for a colleague's note as for a made-up id, so it confirms nothing.
    """
    if note_id is None:
        return
    note = notes.get(note_id, user_id)
    if note is None or note.patient_id != patient_id:
        raise NotFoundError("Source note not found", {"source_note_id": note_id})


def visit_on_client(
    appointments: AppointmentRepository,
    appointment_id: str,
    patient_id: str,
    user_id: str,
    not_found: Callable[[str], Exception],
) -> Appointment:
    """The caller's visit on this patient, else ``not_found(appointment_id)``, as if unknown."""
    appointment = appointments.get(appointment_id, user_id)
    if appointment is None or appointment.patient_id != patient_id:
        raise not_found(appointment_id)
    return appointment


def fee_hidden(
    patient: BillingClient,
    appointment_id: str | None,
    user_id: str,
    appointments: AppointmentRepository,
) -> bool:
    """Whether the visit's rate falls to a type default ``user_id`` cannot read.

    A type is readable by its own clinician only, so to a colleague a priced
    type reads as no rate, though the visit has one.
    """
    if patient.rate_cents is not None or appointment_id is None:
        return False
    appointment = appointments.get(appointment_id, user_id)
    return (
        appointment is not None
        and appointment.appointment_type_id is not None
        and appointment.user_id != user_id
    )


def require_linked_visit(
    sessions: TherapySessionRepository,
    appointments: AppointmentRepository,
    session_id: str | None,
    appointment_id: str | None,
    patient_id: str,
    user_id: str,
) -> None:
    """404 unless each session or appointment the body names is the caller's and this patient's."""
    if session_id is not None:
        session = sessions.get(session_id, user_id)
        if session is None or session.patient_id != patient_id:
            raise NotFoundError("Session not found", {"session_id": session_id})
    if appointment_id is not None:
        visit_on_client(
            appointments,
            appointment_id,
            patient_id,
            user_id,
            lambda i: NotFoundError("Appointment not found", {"appointment_id": i}),
        )


def writable_note(note_id: str, user: User, note_service: NoteService) -> Note:
    """The note, 404 if the caller can't see it, 403 if their role may not write it."""
    try:
        note = note_service.get_note(note_id, user.id)
    except NoteNotFoundError as exc:
        raise NotFoundError("Note not found", {"note_id": note_id}) from exc
    for_client(user, note.patient_id).require_note_write(note)
    return note


def require_unlock(
    note_id: str, user: User, note_service: NoteService, sessions: TherapySessionRepository
) -> None:
    """Every refusal of POST /unlock bar a missing reason, so GET /signing's can_unlock agrees."""
    refuse_imported_note(writable_note(note_id, user, note_service), sessions, user.id)
    note, versions, _ = note_service.get_signing_record(note_id, user.id)
    require_signer(current_signature(note, versions), user.id)
    refuse_while_supervised(get_db_session(), note)


def require_session_note_write(session_id: str, user: User, note_service: NoteService) -> None:
    """403 when the caller's role may not write the session's note; no note, no check."""
    note = note_service.get_note_by_session_id(session_id, user.id)
    if note is not None:
        for_client(user, note.patient_id).require_note_write(note)


async def read_capped_upload(file: UploadFile, allowed_suffixes: frozenset[str]) -> bytes:
    """The uploaded file's bytes: 400 for a missing file or a wrong type, 413 past the cap.

    Read in chunks so an oversized upload is refused before it is all in memory.
    """
    if not file.filename:
        raise BadRequestError("No file provided")
    if Path(file.filename).suffix.lower() not in allowed_suffixes:
        raise BadRequestError(
            f"Unsupported file type. Allowed: {', '.join(sorted(allowed_suffixes))}"
        )
    max_mb = get_settings().max_upload_mb
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(64 * 1024):
        total += len(chunk)
        if total > max_mb * 1024 * 1024:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"File exceeds {max_mb} MB limit",
            )
        chunks.append(chunk)
    return b"".join(chunks)
