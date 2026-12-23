# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Remove a clinician from the practice, handing their clients to colleagues.

* ``GET /api/practice/members/{user_id}/clients`` — the clients the clinician
  is primary for, the groups they lead alone, and who may take them.
* ``POST /api/practice/members/{user_id}/remove`` — hand each client and
  group over and end the clinician's access (:mod:`app.services.clinician_removal`).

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
from ..db.staff_guards import lock_members
from ..groups.service import GroupService
from ..models import User  # noqa: TC001 — fastapi resolves the annotation at runtime
from ..models.audit import AuditAction, ResourceType
from ..permissions import practice_roles
from ..repositories import (
    PracticeAdminRepository,
    UserRepository,
    get_practice_admin_repository,
    get_user_repository,
)
from ..services import AuditService, get_audit_service
from ..services import clinician_removal as removal
from ..utcnow import utc_now
from .groups import audit_access
from .users import _get_own_practice_as_admin

router = APIRouter(prefix="/api/practice/members", tags=["practice"])


class LeaverClient(BaseModel):
    patient_id: str
    first_name: str
    last_name: str


class Receiver(BaseModel):
    user_id: str
    name: str


class LeaverGroup(BaseModel):
    group_id: str
    name: str


class LeaverClientsResponse(BaseModel):
    clients: list[LeaverClient]
    #: Active groups nobody else leads; each needs a new leader.
    groups: list[LeaverGroup]
    #: Clinicians who may take the clients and lead the groups, by name.
    receivers: list[Receiver]


class RemoveMemberRequest(BaseModel):
    #: Takes every client not in ``overrides``. May be absent only when overrides cover them all.
    default_receiver_id: uuid.UUID | None = None
    overrides: dict[uuid.UUID, uuid.UUID] = {}
    #: group_id -> its new leader, for every active group the clinician leads alone.
    group_leaders: dict[uuid.UUID, uuid.UUID] = {}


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
        groups=[
            LeaverGroup(group_id=g.group_id, name=g.name)
            for g in removal.led_groups(session, practice.schema_name, leaver.user.id)
            if g.alone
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
    """Hand the clinician's clients and groups over and end their access, all or nothing.

    400 when a client or a group they lead alone would have nobody, or the target
    is the owner; 403 when an admin removes an admin; 422 for a receiver outside
    the practice or a group they don't lead alone; 409 when their clients changed
    since the plan was read.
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
    led = removal.led_groups(session, practice.schema_name, leaver.user.id)
    group_leaders = {str(gid): str(leader) for gid, leader in body.group_leaders.items()}
    removal.check_group_leaders(led, group_leaders, allowed)
    now = utc_now()
    with session.begin_nested():
        # Every member this touches, locked before the first write, in one order.
        members = {leaver.user.id, *plan.values(), *group_leaders.values()}
        lock_members(session, practice.schema_name, members)
        groups = GroupService(session, user, practice.schema_name)
        given = removal.hand_over_groups(groups, led, leaver.user.id, group_leaders, now)
        ended = removal.remove(session, leaver, plan, user.id, now)
        revoked, was_staff = practice_roles.clear_member(session, leaver.user.id)
        if leaver.is_admin and admins.revoke(leaver.user.id):
            revoked = ["admin", *revoked]
        audit.log(
            AuditAction.PRACTICE_MEMBER_REMOVED,
            user,
            http_request,
            resource_type=ResourceType.PRACTICE,
            resource_id=practice.id,
            changes={
                "user_id": leaver.user.id,
                "grants_ended": len(ended),
                "kind": "staff" if was_staff else "clinician",
            },
        )
        for role in revoked:
            audit.log(
                AuditAction.PRACTICE_ADMIN_REVOKED
                if role == "admin"
                else AuditAction.PRACTICE_ROLE_REVOKED,
                user,
                http_request,
                resource_type=ResourceType.PRACTICE,
                resource_id=practice.id,
                changes={"user_id": leaver.user.id}
                if role == "admin"
                else {"user_id": leaver.user.id, "role": role},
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
        for group_id, access in given.items():
            audit_access(audit, user, http_request, group_id, access)
    session.commit()
    notify_membership_change(practice.id, leaver.user.id, "left")
    return RemoveMemberResponse(clients_handed_over=len(plan))
