# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Supervision inside the practice (:mod:`app.supervision`).

* ``GET /api/practice/supervision`` — every pairing, for the owner or an admin.
* ``POST /api/practice/supervision`` — record one; the supervisor is granted
  read and co-sign on the supervisee's clients.
* ``POST /api/practice/supervision/{pairing_id}/end`` — end it now; the
  grants it gave end with it.
* ``GET /api/cosign-queue`` — the notes awaiting the caller's co-signature.
* ``GET /api/notes/{note_id}/cosign`` — where a note stands with the supervisor.
* ``POST /api/notes/{note_id}/cosign`` — co-sign it (the supervisor).
* ``POST /api/notes/{note_id}/cosign/return`` — send it back with a comment.
* ``POST /api/notes/{note_id}/cosign/resubmit`` — the author answers a return
  with an addendum, and the note goes back in the queue.

Every change is audited. A note the caller can't see is 404.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from .. import supervision
from ..api_errors import ForbiddenError, NotFoundError
from ..auth.service import require_active_subscription
from ..away.service import clinician_zone
from ..db import get_db_session
from ..db.platform_models import PracticeRow  # noqa: TC001 — annotation used at runtime
from ..db.supervision_models import NoteCosignRow, SupervisionPairingRow
from ..models import User  # noqa: TC001 — fastapi resolves the annotation at runtime
from ..models.audit import AuditAction, ResourceType
from ..models.audit_via import VIA_LIST
from ..models.note import Note  # noqa: TC001 — annotation used at runtime
from ..models.notes import NoteSignatureResponse, NoteSignerFields
from ..permissions.clinician_roles import ClinicianAction, for_client
from ..permissions.practice_roles import require_clinician
from ..portal.clinicians import clinician_name, practice_clinicians
from ..repositories.postgres.patient import _is_uuid
from ..services import AuditService, NoteService, get_audit_service
from ..utcnow import utc_now
from .notes import get_note_service
from .users import require_practice_admin

practice_router = APIRouter(prefix="/api/practice/supervision", tags=["practice"])
router = APIRouter(tags=["notes"])


class Pairing(BaseModel):
    id: str
    supervisor_user_id: str
    supervisor_name: str | None
    supervisee_user_id: str
    supervisee_name: str | None
    starts_on: date
    ends_on: date | None
    ended_at: datetime | None
    live: bool


class PairingsResponse(BaseModel):
    pairings: list[Pairing]


class CreatePairingRequest(BaseModel):
    supervisor_user_id: str
    supervisee_user_id: str
    starts_on: date
    ends_on: date | None = None


class QueuedNote(BaseModel):
    note_id: str
    patient_id: str
    note_type: str
    author_user_id: str | None
    author_name: str | None
    requested_at: datetime


class QueueResponse(BaseModel):
    notes: list[QueuedNote]


class CosignStatus(BaseModel):
    state: Literal["none", "awaiting", "returned", "cosigned"]
    supervisor_user_id: str | None = None
    comment: str | None = None
    cosignature: NoteSignatureResponse | None = None
    #: Whether the caller is the supervisor who may co-sign or return it now.
    can_cosign: bool = False


class ReturnRequest(BaseModel):
    comment: str = Field(min_length=1, max_length=5000)


class ResubmitRequest(NoteSignerFields):
    """The addendum that answers a return."""

    text: str = Field(max_length=20000)


def _pairing(row: SupervisionPairingRow, today: date) -> Pairing:
    db = get_db_session()
    return Pairing(
        id=row.id,
        supervisor_user_id=row.supervisor_user_id,
        supervisor_name=clinician_name(db, row.supervisor_user_id),
        supervisee_user_id=row.supervisee_user_id,
        supervisee_name=clinician_name(db, row.supervisee_user_id),
        starts_on=row.starts_on,
        ends_on=row.ends_on,
        ended_at=row.ended_at,
        live=supervision.is_live(row, today),
    )


def _pairing_changes(row: SupervisionPairingRow) -> dict[str, str | None]:
    return {
        "pairing_id": row.id,
        "supervisor_user_id": row.supervisor_user_id,
        "supervisee_user_id": row.supervisee_user_id,
        "starts_on": row.starts_on.isoformat(),
        "ends_on": row.ends_on.isoformat() if row.ends_on else None,
    }


@practice_router.get("", dependencies=[Depends(require_practice_admin)])
def list_pairings(
    user: User = Depends(require_active_subscription),
) -> PairingsResponse:
    """Every pairing in the practice, newest first."""
    today = utc_now().astimezone(clinician_zone(get_db_session(), user.id)).date()
    rows = supervision.list_pairings(get_db_session())
    return PairingsResponse(pairings=[_pairing(r, today) for r in rows])


@practice_router.post("", status_code=201)
def create_pairing(
    body: CreatePairingRequest,
    http_request: Request,
    user: User = Depends(require_active_subscription),
    practice: PracticeRow = Depends(require_practice_admin),
    audit: AuditService = Depends(get_audit_service),
) -> Pairing:
    """Record a pairing. Both people must be clinicians of the practice."""
    db = get_db_session()
    clinicians = practice_clinicians(db, practice.schema_name)
    for user_id in (body.supervisor_user_id, body.supervisee_user_id):
        if user_id not in clinicians:
            raise NotFoundError(
                "No clinician with that id in this practice",
                {"user_id": user_id},
                code="NOT_A_CLINICIAN",
            )
    now, tz = utc_now(), clinician_zone(db, body.supervisee_user_id)
    row, granted = supervision.create_pairing(
        db,
        supervisor_id=body.supervisor_user_id,
        supervisee_id=body.supervisee_user_id,
        starts_on=body.starts_on,
        ends_on=body.ends_on,
        by=user.id,
        now=now,
        tz=tz,
    )
    audit.log(
        AuditAction.SUPERVISION_PAIRING_CREATED,
        user,
        http_request,
        resource_type=ResourceType.PRACTICE,
        resource_id=practice.id,
        changes={**_pairing_changes(row), "clients_granted": len(granted)},
    )
    return _pairing(row, now.astimezone(tz).date())


@practice_router.post("/{pairing_id}/end")
def end_pairing(
    pairing_id: str,
    http_request: Request,
    user: User = Depends(require_active_subscription),
    practice: PracticeRow = Depends(require_practice_admin),
    audit: AuditService = Depends(get_audit_service),
) -> Pairing:
    """End a pairing now. Ending one already ended changes nothing."""
    db = get_db_session()
    existing = db.get(SupervisionPairingRow, pairing_id) if _is_uuid(pairing_id) else None
    if existing is None:
        raise NotFoundError("No supervision pairing with that id", code="PAIRING_NOT_FOUND")
    already = existing.ended_at is not None
    now, tz = utc_now(), clinician_zone(db, existing.supervisee_user_id)
    row, ended = supervision.end_pairing(db, pairing_id, by=user.id, now=now, tz=tz)
    if not already:
        audit.log(
            AuditAction.SUPERVISION_PAIRING_ENDED,
            user,
            http_request,
            resource_type=ResourceType.PRACTICE,
            resource_id=practice.id,
            changes={**_pairing_changes(row), "clients_ended": len(ended)},
        )
    return _pairing(row, now.astimezone(tz).date())


@router.get("/api/cosign-queue")
def cosign_queue(
    http_request: Request,
    user: User = Depends(require_clinician),
    note_service: NoteService = Depends(get_note_service),
    audit: AuditService = Depends(get_audit_service),
) -> QueueResponse:
    """The notes awaiting the caller's co-signature, oldest first."""
    db = get_db_session()
    queued: list[QueuedNote] = []
    for row in supervision.awaiting_for(db, user.id):
        note = note_service.get_note(row.note_id, user.id)
        queued.append(
            QueuedNote(
                note_id=note.id,
                patient_id=note.patient_id,
                note_type=note.note_type,
                author_user_id=note.author_user_id,
                author_name=clinician_name(db, note.author_user_id)
                if note.author_user_id
                else None,
                requested_at=row.requested_at,
            )
        )
    audit.log_list_read(
        AuditAction.NOTE_COSIGN_QUEUE_LISTED,
        user,
        http_request,
        screen="cosign_queue",
        via=VIA_LIST,
        resource_type=ResourceType.SESSION,
        records=[(q.note_id, q.patient_id) for q in queued],
    )
    return QueueResponse(notes=queued)


def _status(user: User, note: Note) -> CosignStatus:
    row = supervision.cosign_of(get_db_session(), note.id)
    if row is None:
        return CosignStatus(state="none")
    return CosignStatus(
        state=row.state,  # type: ignore[arg-type]  # the CHECK constraint's values
        supervisor_user_id=row.supervisor_user_id,
        comment=row.comment,
        can_cosign=row.state == supervision.AWAITING and _may_cosign(user, note, row),
    )


def _may_cosign(user: User, note: Note, row: NoteCosignRow) -> bool:
    return row.supervisor_user_id == user.id and for_client(user, note.patient_id).may(
        ClinicianAction.COSIGN_NOTE
    )


def _require_cosigner(user: User, note: Note, row: NoteCosignRow) -> None:
    if not _may_cosign(user, note, row):
        raise ForbiddenError(
            "Only the note's supervisor can co-sign or return it",
            {"action": ClinicianAction.COSIGN_NOTE.value},
            code="CLINICIAN_ROLE_FORBIDS",
        )


@router.get("/api/notes/{note_id}/cosign")
def get_cosign_status(
    note_id: str,
    http_request: Request,
    user: User = Depends(require_clinician),
    note_service: NoteService = Depends(get_note_service),
    audit: AuditService = Depends(get_audit_service),
) -> CosignStatus:
    """Where the note stands with the supervisor, and the co-signature once there is one."""
    note, _, _ = note_service.get_signing_record(note_id, user.id)
    status = _status(user, note)
    cosigns = note_service.list_cosignatures(note, user.id)
    if cosigns:
        status.cosignature = NoteSignatureResponse.from_signature(cosigns[-1])
    audit.log_note_action(
        action=AuditAction.NOTE_COSIGN_VIEWED,
        user=user,
        request=http_request,
        note_id=note.id,
        patient_id=note.patient_id,
        session_id=note.session_id,
        changes={"state": status.state},
    )
    return status


@router.post("/api/notes/{note_id}/cosign")
def cosign_note(
    note_id: str,
    body: NoteSignerFields,
    http_request: Request,
    user: User = Depends(require_clinician),
    note_service: NoteService = Depends(get_note_service),
    audit: AuditService = Depends(get_audit_service),
) -> CosignStatus:
    """Co-sign the note and its addenda, as the supervisor it waits for."""
    db = get_db_session()
    note = note_service.get_note(note_id, user.id)
    row = supervision.require_state(
        supervision.cosign_of(db, note.id), supervision.AWAITING, note_id
    )
    _require_cosigner(user, note, row)
    note, cosign = note_service.cosign_note(
        note_id,
        signer_name=body.signer_name,
        signer_credentials=body.signer_credentials,
        user_id=user.id,
    )
    row.state, row.decided_at = supervision.COSIGNED, cosign.signed_at
    db.flush()
    audit.log_note_action(
        action=AuditAction.NOTE_COSIGNED,
        user=user,
        request=http_request,
        note_id=note.id,
        patient_id=note.patient_id,
        session_id=note.session_id,
        changes={"signature_id": cosign.id, "version": cosign.version},
    )
    status = _status(user, note)
    status.cosignature = NoteSignatureResponse.from_signature(cosign)
    return status


@router.post("/api/notes/{note_id}/cosign/return")
def return_note(
    note_id: str,
    body: ReturnRequest,
    http_request: Request,
    user: User = Depends(require_clinician),
    note_service: NoteService = Depends(get_note_service),
    audit: AuditService = Depends(get_audit_service),
) -> CosignStatus:
    """Send the note back to its author with a comment; they answer with an addendum."""
    db = get_db_session()
    note = note_service.get_note(note_id, user.id)
    row = supervision.require_state(
        supervision.cosign_of(db, note.id), supervision.AWAITING, note_id
    )
    _require_cosigner(user, note, row)
    row.state, row.comment, row.decided_at = supervision.RETURNED, body.comment.strip(), utc_now()
    db.flush()
    audit.log_note_action(
        action=AuditAction.NOTE_COSIGN_RETURNED,
        user=user,
        request=http_request,
        note_id=note.id,
        patient_id=note.patient_id,
        session_id=note.session_id,
    )
    return _status(user, note)


@router.post("/api/notes/{note_id}/cosign/resubmit")
def resubmit_note(
    note_id: str,
    body: ResubmitRequest,
    http_request: Request,
    user: User = Depends(require_clinician),
    note_service: NoteService = Depends(get_note_service),
    audit: AuditService = Depends(get_audit_service),
) -> CosignStatus:
    """Answer a return with a signed addendum and put the note back in the queue."""
    db = get_db_session()
    note = note_service.get_note(note_id, user.id)
    row = supervision.require_state(
        supervision.cosign_of(db, note.id), supervision.RETURNED, note_id
    )
    if note.author_user_id != user.id:
        raise ForbiddenError(
            "Only the note's author can answer a return",
            {"action": ClinicianAction.EDIT_OWN_NOTE.value},
            code="CLINICIAN_ROLE_FORBIDS",
        )
    note, addendum = note_service.add_addendum(
        note_id,
        text=body.text,
        signer_name=body.signer_name,
        signer_credentials=body.signer_credentials,
        user_id=user.id,
    )
    row.state, row.requested_at, row.decided_at = supervision.AWAITING, utc_now(), None
    db.flush()
    audit.log_note_action(
        action=AuditAction.NOTE_COSIGN_RESUBMITTED,
        user=user,
        request=http_request,
        note_id=note.id,
        patient_id=note.patient_id,
        session_id=note.session_id,
        changes={"addendum_id": addendum.id},
    )
    return _status(user, note)
