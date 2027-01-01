# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A group session's notes, under ``/api/groups/{id}/sessions/{sid}/notes``.

* ``GET``: the shared summary and each member who came, with names found.
* ``PUT summary``; ``PUT members/{patient_id}``: the leader's lines for one member.
* ``POST members/{patient_id}/names``: replace a name found, or say it is someone else.
* ``POST sign {patient_ids}``: sign those members' notes and the summary together.

Leaders only, once the session has ended. Rules: :mod:`app.groups.notes`.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request

from ..auth.service import require_active_subscription
from ..groups.notes import GroupNotes, GroupNotesService, summary_of
from ..groups.service import GroupService  # noqa: TC001 — fastapi resolves the annotation
from ..models.audit import AuditAction, ResourceType
from ..models.groups import (
    GroupNotesView,
    GroupSummaryView,
    MemberLinesRequest,
    MemberNoteView,
    ResolveNameRequest,
    SignGroupNotesRequest,
    SummaryRequest,
)
from ..services import AuditService, get_audit_service
from ..services.group_note_hooks import GroupSummary, MemberLines
from ..services.note_service import NoteService  # noqa: TC001 — fastapi resolves it
from ..utcnow import utc_now
from .groups import audit_access, get_group_service
from .notes import get_note_service

if TYPE_CHECKING:
    from ..models import User

router = APIRouter(
    prefix="/api/groups", tags=["groups"], dependencies=[Depends(require_active_subscription)]
)

_NOTES = "/{group_id}/sessions/{session_id}/notes"


def get_group_notes(
    groups: GroupService = Depends(get_group_service),
    notes: NoteService = Depends(get_note_service),
) -> GroupNotesService:
    return GroupNotesService(groups, notes)


def _view(result: GroupNotes) -> GroupNotesView:
    summary = summary_of(result.session)
    return GroupNotesView(
        group_session_id=result.session.id,
        note_shape=result.shape,
        summary=GroupSummaryView(
            topics=summary.topics,
            exercises=summary.exercises,
            plan=summary.plan,
            status=result.session.summary_status,
            names_found=[h.name for h in result.summary_hits],
        ),
        members=[
            MemberNoteView(
                patient_id=m.patient_id,
                name=m.name,
                attendance=m.attendance,
                note_id=m.note.id if m.note else None,
                **m.fields,
                names_found=[h.name for h in m.hits],
                different_person=m.different_person,
                left_for_leader=m.left_for_leader,
                signed=m.signed,
            )
            for m in result.members
        ],
    )


def _log_notes_shown(
    audit: AuditService,
    user: User,
    request: Request,
    result: GroupNotes,
    recorded: frozenset[str] = frozenset(),
) -> None:
    """A viewed row on the record of each member whose note the response carries.

    *recorded* names members this request already audited on their note (saved, signed).
    """
    with audit.batched():
        for member in result.members:
            if member.note is None or member.patient_id in recorded:
                continue
            audit.log_note_action(
                action=AuditAction.SESSION_VIEWED,
                user=user,
                request=request,
                note_id=member.note.id,
                patient_id=member.patient_id,
                session_id=member.note.session_id,
                changes={"group_session_id": result.session.id},
            )


@router.get(_NOTES)
def get_group_notes_view(
    group_id: uuid.UUID,
    session_id: uuid.UUID,
    http_request: Request,
    service: GroupNotesService = Depends(get_group_notes),
    audit: AuditService = Depends(get_audit_service),
) -> GroupNotesView:
    result = service.review(str(group_id), str(session_id))
    view = _view(result)
    audit.log(
        AuditAction.GROUP_VIEWED,
        service.user,
        http_request,
        resource_type=ResourceType.GROUP,
        resource_id=str(group_id),
        changes={
            "group_session_id": view.group_session_id,
            "patient_ids": [m.patient_id for m in view.members],
            "notes": True,
        },
    )
    _log_notes_shown(audit, service.user, http_request, result)
    return view


@router.put(f"{_NOTES}/summary")
def save_group_summary(
    group_id: uuid.UUID,
    session_id: uuid.UUID,
    body: SummaryRequest,
    http_request: Request,
    service: GroupNotesService = Depends(get_group_notes),
    audit: AuditService = Depends(get_audit_service),
) -> GroupNotesView:
    """Saves the shared summary; ``summary.names_found`` lists members' names in it."""
    summary = GroupSummary(body.topics, body.exercises, body.plan)
    result = service.save_summary(str(group_id), str(session_id), summary)
    audit.log(
        AuditAction.GROUP_UPDATED,
        service.user,
        http_request,
        resource_type=ResourceType.GROUP,
        resource_id=str(group_id),
        changes={"group_session_id": str(session_id), "summary": "saved"},
    )
    _log_notes_shown(audit, service.user, http_request, result)
    return _view(result)


@router.put(f"{_NOTES}/members/{{patient_id}}")
def save_member_note(
    group_id: uuid.UUID,
    session_id: uuid.UUID,
    patient_id: uuid.UUID,
    body: MemberLinesRequest,
    http_request: Request,
    service: GroupNotesService = Depends(get_group_notes),
    audit: AuditService = Depends(get_audit_service),
) -> GroupNotesView:
    """Saves one member's lines as their draft note; the member's ``names_found`` lists hits."""
    lines = MemberLines(body.participation, body.response, body.plan)
    note, result = service.save_member(
        str(group_id), str(session_id), str(patient_id), lines, as_written=body.as_written
    )
    audit.log_note_action(
        action=AuditAction.GROUP_NOTE_SAVED,
        user=service.user,
        request=http_request,
        note_id=note.id,
        patient_id=note.patient_id,
        session_id=note.session_id,
        changes={"group_session_id": str(session_id), "lines": "saved"},
    )
    _log_notes_shown(audit, service.user, http_request, result, frozenset({str(patient_id)}))
    return _view(result)


@router.post(f"{_NOTES}/members/{{patient_id}}/names")
def resolve_member_name(
    group_id: uuid.UUID,
    session_id: uuid.UUID,
    patient_id: uuid.UUID,
    body: ResolveNameRequest,
    http_request: Request,
    service: GroupNotesService = Depends(get_group_notes),
    audit: AuditService = Depends(get_audit_service),
) -> GroupNotesView:
    note, result = service.resolve_name(
        str(group_id),
        str(session_id),
        str(patient_id),
        body.name,
        replace=body.resolution == "replace",
    )
    audit.log_note_action(
        action=AuditAction.GROUP_NOTE_SAVED,
        user=service.user,
        request=http_request,
        note_id=note.id,
        patient_id=note.patient_id,
        session_id=note.session_id,
        changes={"group_session_id": str(session_id), "name_resolution": body.resolution},
    )
    _log_notes_shown(audit, service.user, http_request, result, frozenset({str(patient_id)}))
    return _view(result)


@router.post(f"{_NOTES}/sign")
def sign_group_notes(
    group_id: uuid.UUID,
    session_id: uuid.UUID,
    body: SignGroupNotesRequest,
    http_request: Request,
    service: GroupNotesService = Depends(get_group_notes),
    audit: AuditService = Depends(get_audit_service),
) -> GroupNotesView:
    """Signs the listed members' notes and the summary; 422 names a note that cannot be signed."""
    signed = service.sign(
        str(group_id),
        str(session_id),
        [str(pid) for pid in body.patient_ids],
        signer_name=body.signer_name,
        signer_credentials=body.signer_credentials,
        now=utc_now(),
    )
    for note, signature in signed:
        audit.log_note_action(
            action=AuditAction.NOTE_SIGNED,
            user=service.user,
            request=http_request,
            note_id=note.id,
            patient_id=note.patient_id,
            session_id=note.session_id,
            changes={
                "signature_id": signature.id,
                "version": signature.version,
                "group_session_id": str(session_id),
            },
        )
    result = service.review(str(group_id), str(session_id))
    signed_ids = frozenset(str(pid) for pid in body.patient_ids)
    _log_notes_shown(audit, service.user, http_request, result, signed_ids)
    view = _view(result)
    access = service.release(str(group_id), str(session_id), utc_now())
    audit_access(audit, service.user, http_request, str(group_id), access)
    return view
