# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Remove a clinician from the practice, handing their clients to colleagues.

* ``GET /api/practice/members/{user_id}/clients`` — the clients the clinician
  is primary for, and who may take them.
* ``POST /api/practice/members/{user_id}/remove`` — hand each client over and
  end the clinician's access (:mod:`app.services.clinician_removal`).

For the practice owner and its admins; only the owner removes an admin, and
nobody removes the owner. The practice is the caller's own.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from ..auth.service import require_baa_acceptance
from ..db import get_db_session
from ..db.practice_members import notify_membership_change
from ..models import User  # noqa: TC001 — fastapi resolves the annotation at runtime
from ..models.audit import AuditAction, ResourceType
from ..repositories import (
    PracticeAdminRepository,
    UserRepository,
    get_practice_admin_repository,
    get_user_repository,
)
from ..services import AuditService, get_audit_service
from ..services import clinician_removal as removal
from ..utcnow import utc_now
from .users import _get_own_practice_as_admin

router = APIRouter(prefix="/api/practice/members", tags=["practice"])


class LeaverClient(BaseModel):
    patient_id: str
    first_name: str
    last_name: str


class Receiver(BaseModel):
    user_id: str
    name: str


class LeaverClientsResponse(BaseModel):
    clients: list[LeaverClient]
    #: Clinicians who may take the clients, by name.
    receivers: list[Receiver]


class RemoveMemberRequest(BaseModel):
    #: Takes every client not in ``overrides``. May be absent only when overrides cover them all.
    default_receiver_id: uuid.UUID | None = None
    overrides: dict[uuid.UUID, uuid.UUID] = {}


class RemoveMemberResponse(BaseModel):
    clients_handed_over: int


@router.get("/{user_id}/clients")
def list_leaver_clients(
    user_id: uuid.UUID,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    users: UserRepository = Depends(get_user_repository),
    admins: PracticeAdminRepository = Depends(get_practice_admin_repository),
    audit: AuditService = Depends(get_audit_service),
) -> LeaverClientsResponse:
    """What removing this clinician would hand over, for the confirm dialog."""
    practice = _get_own_practice_as_admin(user)
    session = get_db_session()
    leaver = removal.check_leaver(session, practice, user, str(user_id), users, admins)
    charts = [c for c in removal.primary_charts(session, leaver.user.id) if not c.pending]
    audit.log(
        AuditAction.PRACTICE_MEMBER_CLIENTS_VIEWED,
        user,
        http_request,
        resource_type=ResourceType.PRACTICE,
        resource_id=practice.id,
        changes={"user_id": leaver.user.id, "patient_ids": [c.patient_id for c in charts]},
    )
    options = [
        Receiver(user_id=r.id, name=(r.name or "").strip() or r.email)
        for r in removal.receivers(session, practice, leaver.user.id, users)
    ]
    options.sort(key=lambda r: r.name.lower())
    return LeaverClientsResponse(
        clients=[
            LeaverClient(patient_id=c.patient_id, first_name=c.first_name, last_name=c.last_name)
            for c in charts
        ],
        receivers=options,
    )


@router.post("/{user_id}/remove")
def remove_member(
    user_id: uuid.UUID,
    body: RemoveMemberRequest,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    users: UserRepository = Depends(get_user_repository),
    admins: PracticeAdminRepository = Depends(get_practice_admin_repository),
    audit: AuditService = Depends(get_audit_service),
) -> RemoveMemberResponse:
    """Hand the clinician's clients over and end their access, all or nothing.

    400 when a client would have no receiver or the target is the owner; 403
    when an admin removes an admin; 422 for a receiver outside the practice.
    """
    practice = _get_own_practice_as_admin(user)
    session = get_db_session()
    leaver = removal.check_leaver(session, practice, user, str(user_id), users, admins)
    allowed = [r.id for r in removal.receivers(session, practice, leaver.user.id, users)]
    plan = removal.hand_over(
        removal.primary_charts(session, leaver.user.id),
        str(body.default_receiver_id) if body.default_receiver_id else None,
        {str(pid): str(receiver) for pid, receiver in body.overrides.items()},
        allowed,
        user.id,
    )
    now = utc_now()
    with session.begin_nested():
        ended = removal.remove(session, leaver, plan, user.id, now)
        if leaver.is_admin:
            admins.revoke(leaver.user.id)
        audit.log(
            AuditAction.PRACTICE_MEMBER_REMOVED,
            user,
            http_request,
            resource_type=ResourceType.PRACTICE,
            resource_id=practice.id,
            changes={"user_id": leaver.user.id, "grants_ended": len(ended)},
        )
        for patient_id, receiver in plan.items():
            audit.log(
                AuditAction.PATIENT_TRANSFERRED,
                user,
                http_request,
                resource_type=ResourceType.PATIENT,
                resource_id=patient_id,
                patient_id=patient_id,
                changes={
                    "from_user_id": leaver.user.id,
                    "to_user_id": receiver,
                    "reason": "clinician_removed",
                },
            )
    session.commit()
    notify_membership_change(practice.id, leaver.user.id, "left")
    return RemoveMemberResponse(clients_handed_over=len(plan))
