# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Supervision inside the practice: pairings, the supervisor's grants, and co-signing.

A pairing (recorded by the owner or an admin) gives the supervisor a
``supervisor`` grant on each of the supervisee's clients: read and co-sign,
never edit. A supervisor's grants are always the union over their live
pairings (:func:`sync_supervisor_grants`), so ending a pairing expires exactly
the grants no other pairing still gives.

A note whose type carries ``supervisor_cosignature_required``, signed by a
supervisee under a pairing that covers the visit's date, waits for the
supervisor. It is final while it waits: the supervisor co-signs it or returns
it with a comment, and the author answers a return with an addendum.
"""

from __future__ import annotations

import copy
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, not_, or_, select, update

from .api_errors import BadRequestError, ConflictError, NotFoundError
from .away.service import clinician_zone
from .db import get_db_session, read_once_as
from .db.models import PatientClinicianRow, TherapySessionRow
from .db.supervision_models import NoteCosignRow, SupervisionPairingRow
from .models.audit import AuditAction
from .models.enums import ClinicianRole
from .notes import get_default_registry
from .prescribing.integrity import content_digest
from .repositories.postgres._grants import grant_in_force
from .repositories.postgres.patient_clinicians import as_clinician, grant
from .utcnow import utc_now

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import tzinfo

    from fastapi import Request
    from sqlalchemy.orm import Session

    from .models import User
    from .models.note import Note
    from .models.note_signing import NoteAddendum, NoteSignature
    from .notes.registry import NoteSectionDef
    from .services import AuditService

#: The note-type field that marks a type as needing a supervisor's co-signature.
COSIGN_REQUIRED_FIELD = "supervisor_cosignature_required"
_SUPERVISOR_FIELDS = ("supervisor_signature", "supervisor_signed_at")
#: Roles that make a client the supervisee's own; a supervisor grant is not one.
_TREATING = (ClinicianRole.PRIMARY, ClinicianRole.CO_TREATING, ClinicianRole.COVERING)

AWAITING, RETURNED, COSIGNED = "awaiting", "returned", "cosigned"


def _today(tz: tzinfo, now: datetime) -> date:
    return now.astimezone(tz).date()


def _start_of(day: date, tz: tzinfo) -> datetime:
    return datetime.combine(day, time.min, tzinfo=tz).astimezone(UTC)


def is_live(pairing: SupervisionPairingRow, today: date) -> bool:
    """Not ended early, and not yet past its last day."""
    return pairing.ended_at is None and (pairing.ends_on is None or pairing.ends_on >= today)


def covers(pairing: SupervisionPairingRow, day: date) -> bool:
    return pairing.starts_on <= day and (pairing.ends_on is None or pairing.ends_on >= day)


def list_pairings(session: Session) -> list[SupervisionPairingRow]:
    return list(
        session.scalars(
            select(SupervisionPairingRow).order_by(
                SupervisionPairingRow.starts_on.desc(), SupervisionPairingRow.created_at.desc()
            )
        )
    )


def _treated_by(session: Session, clinician_id: str) -> dict[str, datetime | None]:
    """The clients *clinician_id* treats now, each with when that grant ends; read as them."""
    rows = read_once_as(
        session,
        principal="app.current_user_id",
        value=clinician_id,
        statement=select(PatientClinicianRow.patient_id, PatientClinicianRow.expires_at).where(
            PatientClinicianRow.user_id == clinician_id,
            PatientClinicianRow.role.in_([r.value for r in _TREATING]),
            grant_in_force(),
        ),
    )
    return {str(row[0]): row[1] for row in rows}


def _grant_window(pairing: SupervisionPairingRow, tz: tzinfo) -> tuple[datetime, datetime | None]:
    ends = None if pairing.ends_on is None else _start_of(pairing.ends_on + timedelta(days=1), tz)
    return _start_of(pairing.starts_on, tz), ends


def sync_supervisor_grants(
    session: Session, supervisor_id: str, *, by: str, now: datetime
) -> tuple[list[str], list[str]]:
    """Make *supervisor_id*'s supervisor grants the union over their live pairings.

    Returns (clients granted, clients whose grant ended). A client the
    supervisor already treats keeps that grant; nothing here replaces it.
    Each grant ends no later than the supervisee's own grant on that client.
    Each pairing's days are read on its supervisee's calendar.
    """
    windows: dict[str, list[tuple[datetime, datetime | None]]] = {}
    for pairing in session.scalars(
        select(SupervisionPairingRow).where(
            SupervisionPairingRow.supervisor_user_id == supervisor_id
        )
    ):
        tz = clinician_zone(session, pairing.supervisee_user_id)
        if not is_live(pairing, _today(tz, now)):
            continue
        starts, ends = _grant_window(pairing, tz)
        for patient_id, held_until in _treated_by(session, pairing.supervisee_user_id).items():
            # The supervisor's grant ends no later than the supervisee's own.
            capped = min((e for e in (ends, held_until) if e is not None), default=None)
            windows.setdefault(patient_id, []).append((starts, capped))
    replaceable = or_(
        PatientClinicianRow.role == ClinicianRole.SUPERVISOR.value, not_(grant_in_force())
    )
    # A client two pairings share takes the widest window; one write per window.
    by_window: dict[tuple[datetime, datetime | None], list[str]] = {}
    for patient_id, spans in windows.items():
        starts = min(s for s, _ in spans)
        ends = None if any(e is None for _, e in spans) else max(e for _, e in spans if e)
        by_window.setdefault((starts, ends), []).append(patient_id)
    granted: list[str] = []
    for (starts, ends), patient_ids in by_window.items():
        granted += grant(
            session,
            supervisor_id,
            patient_ids,
            ClinicianRole.SUPERVISOR,
            by,
            now,
            starts_at=starts,
            expires_at=ends,
            only_over=replaceable,
        )
    ended = _expire_supervisor_grants(session, supervisor_id, keep=set(windows), now=now)
    return granted, ended


def resync_supervisors_of(session: Session, clinician_id: str, *, now: datetime) -> None:
    """Re-sync each live supervisor of *clinician_id*; call it when one of their grants ends."""
    tz = clinician_zone(session, clinician_id)
    today = _today(tz, now)
    for pairing in session.scalars(
        select(SupervisionPairingRow).where(
            SupervisionPairingRow.supervisee_user_id == clinician_id
        )
    ):
        if is_live(pairing, today):
            sync_supervisor_grants(
                session, pairing.supervisor_user_id, by=pairing.created_by, now=now
            )


def _expire_supervisor_grants(
    session: Session, supervisor_id: str, *, keep: set[str], now: datetime
) -> list[str]:
    """End every supervisor grant *supervisor_id* holds outside *keep*, now."""
    statement = (
        update(PatientClinicianRow)
        .where(
            PatientClinicianRow.user_id == supervisor_id,
            PatientClinicianRow.role == ClinicianRole.SUPERVISOR.value,
            or_(PatientClinicianRow.expires_at.is_(None), PatientClinicianRow.expires_at > now),
            *([PatientClinicianRow.patient_id.not_in(keep)] if keep else []),
        )
        .values(expires_at=now)
        .returning(PatientClinicianRow.patient_id)
    )
    return [str(row[0]) for row in as_clinician(session, supervisor_id, statement)]


def create_pairing(  # noqa: PLR0913 — the row's fields
    session: Session,
    *,
    supervisor_id: str,
    supervisee_id: str,
    starts_on: date,
    ends_on: date | None,
    by: str,
    now: datetime,
    tz: tzinfo,
) -> tuple[SupervisionPairingRow, list[str]]:
    """Record a pairing and grant the supervisor. Returns it and the clients granted."""
    if supervisor_id == supervisee_id:
        raise BadRequestError("A clinician can't supervise themselves", code="SAME_CLINICIAN")
    if ends_on is not None and ends_on < starts_on:
        raise BadRequestError("The pairing ends before it starts", code="ENDS_BEFORE_START")
    today = _today(tz, now)
    if ends_on is not None and ends_on < today:
        raise BadRequestError("The pairing has already ended", code="ENDS_IN_PAST")
    for other in session.scalars(
        select(SupervisionPairingRow).where(
            SupervisionPairingRow.supervisee_user_id == supervisee_id
        )
    ):
        if is_live(other, today) and _overlap(other, starts_on, ends_on):
            raise ConflictError(
                "That clinician already has a supervisor for those dates",
                {"pairing_id": other.id},
                code="PAIRING_OVERLAPS",
            )
    pairing = SupervisionPairingRow(
        id=str(uuid.uuid4()),
        supervisor_user_id=supervisor_id,
        supervisee_user_id=supervisee_id,
        starts_on=starts_on,
        ends_on=ends_on,
        created_by=by,
        created_at=now,
    )
    session.add(pairing)
    session.flush()
    granted, _ = sync_supervisor_grants(session, supervisor_id, by=by, now=now)
    return pairing, granted


def _overlap(pairing: SupervisionPairingRow, starts_on: date, ends_on: date | None) -> bool:
    return (pairing.ends_on is None or pairing.ends_on >= starts_on) and (
        ends_on is None or ends_on >= pairing.starts_on
    )


def end_pairing(
    session: Session, pairing_id: str, *, by: str, now: datetime
) -> tuple[SupervisionPairingRow, list[str]]:
    """End a pairing now. Returns it and the clients whose supervisor grant ended."""
    pairing = session.get(SupervisionPairingRow, pairing_id)
    if pairing is None:
        raise NotFoundError("No supervision pairing with that id", code="PAIRING_NOT_FOUND")
    if pairing.ended_at is not None:
        return pairing, []
    pairing.ended_at, pairing.ended_by = now, by
    session.flush()
    _, ended = sync_supervisor_grants(session, pairing.supervisor_user_id, by=by, now=now)
    return pairing, ended


# --- co-signing ---


def needs_cosignature(note: Note) -> bool:
    """Whether the note's type carries the co-signature field."""
    try:
        definition = get_default_registry().get(note.note_type, note.note_type_version)
    except KeyError:
        return False
    return any(COSIGN_REQUIRED_FIELD in s.field_keys() for s in definition.sections)


def visit_day(session: Session, note: Note, tz: tzinfo) -> date:
    """The visit's date for a session note; the day it was written otherwise."""
    if note.session_id:
        when = session.scalar(
            select(TherapySessionRow.session_date).where(TherapySessionRow.id == note.session_id)
        )
        if when is not None:
            return when.astimezone(tz).date()
    return note.created_at.astimezone(tz).date()


def pairing_for(
    session: Session, supervisee_id: str, day: date, *, now: datetime, tz: tzinfo
) -> SupervisionPairingRow | None:
    """The live pairing that covers *day* for *supervisee_id*, if any."""
    today = _today(tz, now)
    for pairing in session.scalars(
        select(SupervisionPairingRow).where(
            SupervisionPairingRow.supervisee_user_id == supervisee_id
        )
    ):
        if is_live(pairing, today) and covers(pairing, day):
            return pairing
    return None


def cosign_of(session: Session, note_id: str) -> NoteCosignRow | None:
    return session.scalar(select(NoteCosignRow).where(NoteCosignRow.note_id == note_id))


def may_cosign(session: Session, user_id: str, note: Note, row: NoteCosignRow) -> bool:
    """The row's supervisor, under a live pairing covering the visit, with any grant on the client.

    The right rests on the pairing, not the grant's role: a supervisor who also
    treats the client holds that role instead of ``supervisor``.
    """
    pairing = session.get(SupervisionPairingRow, row.pairing_id)
    if row.supervisor_user_id != user_id or pairing is None:
        return False
    tz = clinician_zone(session, pairing.supervisee_user_id)
    return (
        is_live(pairing, _today(tz, utc_now()))
        and covers(pairing, visit_day(session, note, tz))
        and session.scalar(
            select(PatientClinicianRow.patient_id).where(
                PatientClinicianRow.user_id == user_id,
                PatientClinicianRow.patient_id == note.patient_id,
                grant_in_force(),
            )
        )
        is not None
    )


def request_cosignature(
    session: Session, note: Note, author_id: str, *, now: datetime
) -> NoteCosignRow | None:
    """Put a just-signed note in the supervisor's queue when it needs co-signing."""
    if not needs_cosignature(note):
        return None
    tz = clinician_zone(session, author_id)
    pairing = pairing_for(session, author_id, visit_day(session, note, tz), now=now, tz=tz)
    if pairing is None:
        return None
    # A client the supervisee took on after the pairing began gets its grant now.
    sync_supervisor_grants(session, pairing.supervisor_user_id, by=pairing.created_by, now=now)
    row = cosign_of(session, note.id) or NoteCosignRow(id=str(uuid.uuid4()), note_id=note.id)
    row.pairing_id, row.supervisor_user_id = pairing.id, pairing.supervisor_user_id
    row.state, row.comment, row.requested_at, row.decided_at = AWAITING, None, now, None
    session.add(row)
    session.flush()
    return row


class NoteAwaitsSupervisorError(ConflictError):
    code = "NOTE_IN_SUPERVISION"


def refuse_while_supervised(session: Session, note: Note) -> None:
    """A note with a supervisor is final: it is never unlocked, only added to."""
    if needs_cosignature(note) and cosign_of(session, note.id) is not None:
        raise NoteAwaitsSupervisorError(
            "This note is with the supervisor; add an addendum instead", {"note_id": note.id}
        )


def require_state(row: NoteCosignRow | None, state: str, note_id: str) -> NoteCosignRow:
    if row is None or row.state != state:
        raise ConflictError(
            f"This note is not {state}",
            {"note_id": note_id, "state": row.state if row else None},
            code="COSIGN_WRONG_STATE",
        )
    return row


def cosign_digest(
    signed: NoteSignature | None, addenda: Sequence[NoteAddendum], cosign: NoteSignature
) -> str:
    """Commit the co-signature to the signed version, every addendum, and who co-signed."""
    return content_digest(
        {
            "note_id": cosign.note_id,
            "signed_version": cosign.version,
            "signed_digest": signed.digest if signed else None,
            "addenda_head": addenda[-1].digest if addenda else None,
            "signed_by": cosign.signed_by,
            "signer_name": cosign.signer_name,
            "signer_credentials": cosign.signer_credentials,
            "signed_at": cosign.signed_at.astimezone(UTC).isoformat(),
        }
    )


def stamp_supervisor_fields(note: Note, cosign: NoteSignature) -> None:
    """Fill the type's supervisor signature fields from the co-signature."""
    signature = ", ".join(filter(None, (cosign.signer_name, cosign.signer_credentials)))
    values = dict(zip(_SUPERVISOR_FIELDS, (signature, cosign.signed_at.isoformat()), strict=True))
    try:
        definition = get_default_registry().get(note.note_type, note.note_type_version)
    except KeyError:
        return
    # New dicts, not edits in place: the ORM sees a JSONB change only on a new value.
    note.content, note.content_edited = (
        _with_fields(body, definition.sections, values)
        for body in (note.content, note.content_edited)
    )


def _with_fields(
    body: dict[str, Any] | None, sections: Sequence[NoteSectionDef], values: dict[str, str]
) -> dict[str, Any] | None:
    if not isinstance(body, dict):
        return body
    stamped = copy.deepcopy(body)
    for section in sections:
        keys = [k for k in _SUPERVISOR_FIELDS if k in section.field_keys()]
        fields = stamped.setdefault(section.key, {}) if keys else None
        if isinstance(fields, dict):
            fields.update({k: values[k] for k in keys})
    return stamped


def awaiting_for(session: Session, supervisor_id: str) -> list[NoteCosignRow]:
    """The supervisor's queue, oldest first; read as them, so only notes they can see."""
    return list(
        session.scalars(
            select(NoteCosignRow)
            .where(
                and_(
                    NoteCosignRow.supervisor_user_id == supervisor_id,
                    NoteCosignRow.state == AWAITING,
                )
            )
            .order_by(NoteCosignRow.requested_at)
        )
    )


class CosignOnSigning:
    """The sign route's hook: queue the note for the supervisor and audit it."""

    def signed(self, note: Note, user: User, request: Request, audit: AuditService) -> None:
        row = request_cosignature(get_db_session(), note, user.id, now=utc_now())
        if row is not None:
            audit.log_note_action(
                action=AuditAction.NOTE_COSIGN_REQUESTED,
                user=user,
                request=request,
                note_id=note.id,
                patient_id=note.patient_id,
                session_id=note.session_id,
                changes={
                    "pairing_id": row.pairing_id,
                    "supervisor_user_id": row.supervisor_user_id,
                },
            )


def get_cosign_on_signing() -> CosignOnSigning:
    return CosignOnSigning()
