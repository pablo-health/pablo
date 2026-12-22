# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Each member's kind (clinician or staff) and per-practice roles.

* ``GET /api/practice/roles`` — every member with their kind, roles and admin
  flag, and the roles this deployment grants. Any member may read it.
* ``PUT`` / ``DELETE /api/practice/roles/{user_id}/{role}`` — grant or revoke a role.
* ``PUT /api/practice/roles/{user_id}/kind`` — make a member staff or a clinician.

Changes are the owner's or an admin's (:func:`app.db.practice_owner.is_owner_or_admin`,
which never treats a blank owner address as everyone). The owner needs no role
and is always a clinician. Each change that wrote a row is audited; one that
changed nothing is not.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.exc import DBAPIError

from ..api_errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from ..auth.service import require_active_subscription
from ..db import get_db_session
from ..db.platform_models import PracticeRow
from ..db.practice_members import notify_membership_change
from ..db.practice_owner import is_owner, is_owner_or_admin
from ..db.staff_guards import HOLDS_CLIENTS
from ..models import User  # noqa: TC001 — fastapi resolves the annotation at runtime
from ..models.audit import AuditAction, ResourceType
from ..permissions import practice_roles as roles
from ..portal.clinicians import practice_members
from ..repositories import (
    PracticeAdminRepository,
    UserRepository,
    get_practice_admin_repository,
    get_user_repository,
)
from ..services import AuditService, get_audit_service
from ..utcnow import utc_now
from .users import _resolve_practice_id_for

router = APIRouter(prefix="/api/practice/roles", tags=["practice"])


class RoleOption(BaseModel):
    key: str
    label: str


class PracticeMember(BaseModel):
    user_id: str
    name: str | None
    email: str
    kind: roles.MemberKind
    #: Registered roles only, sorted.
    roles: list[str]
    is_admin: bool
    is_owner: bool


class PracticeMembersResponse(BaseModel):
    members: list[PracticeMember]
    #: Every role this deployment grants.
    roles: list[RoleOption]


class SetKindRequest(BaseModel):
    kind: roles.MemberKind


def _own_practice(user: User) -> PracticeRow:
    practice_id = _resolve_practice_id_for(user)
    practice = get_db_session().get(PracticeRow, practice_id) if practice_id else None
    if practice is None:
        raise NotFoundError("No practice mapping for this account", code="NO_PRACTICE")
    return practice


def _as_manager(user: User) -> PracticeRow:
    practice = _own_practice(user)
    if not is_owner_or_admin(practice, user):
        raise ForbiddenError(
            "Only the practice owner or a practice admin can change roles",
            code="NOT_PRACTICE_ADMIN",
        )
    return practice


def _target(practice: PracticeRow, user_id: uuid.UUID, users: UserRepository) -> User:
    """The member a change is about; never the owner."""
    member = users.get(str(user_id))
    if member is None or member.id not in practice_members(get_db_session(), practice.schema_name):
        raise NotFoundError("No member with that id in this practice", code="NOT_A_MEMBER")
    if is_owner(practice, member):
        raise BadRequestError(
            "The practice owner is always a clinician and needs no role", code="PRACTICE_OWNER"
        )
    return member


def _known(role: str) -> str:
    if role not in roles.registered_roles():
        raise BadRequestError("No such role", code="UNKNOWN_ROLE")
    return role


def _response(
    practice: PracticeRow, users: UserRepository, admins: PracticeAdminRepository
) -> PracticeMembersResponse:
    session = get_db_session()
    admin_ids = admins.list_admin_ids()
    members = []
    for user_id in practice_members(session, practice.schema_name):
        member = users.get(user_id)
        if member is None:
            continue
        owner = is_owner(practice, member)
        members.append(
            PracticeMember(
                user_id=member.id,
                name=member.name,
                email=member.email,
                kind=roles.kind_of(session, member.id),
                roles=roles.roles_of(session, member.id),
                is_admin=owner or member.id in admin_ids,
                is_owner=owner,
            )
        )
    members.sort(key=lambda m: (not m.is_owner, (m.name or m.email).lower()))
    return PracticeMembersResponse(
        members=members,
        roles=[RoleOption(key=k, label=v) for k, v in sorted(roles.registered_roles().items())],
    )


@router.get("")
def list_practice_roles(
    user: User = Depends(require_active_subscription),
    users: UserRepository = Depends(get_user_repository),
    admins: PracticeAdminRepository = Depends(get_practice_admin_repository),
) -> PracticeMembersResponse:
    """Every member of the caller's practice, with kind, roles and admin flag."""
    return _response(_own_practice(user), users, admins)


@router.put("/{user_id}/kind")
def set_member_kind(
    user_id: uuid.UUID,
    body: SetKindRequest,
    http_request: Request,
    user: User = Depends(require_active_subscription),
    users: UserRepository = Depends(get_user_repository),
    admins: PracticeAdminRepository = Depends(get_practice_admin_repository),
    audit: AuditService = Depends(get_audit_service),
) -> PracticeMembersResponse:
    """Make a member staff or a clinician.

    409 ``HOLDS_CLIENTS`` while they hold a client or a future visit.
    """
    practice = _as_manager(user)
    member = _target(practice, user_id, users)
    session = get_db_session()
    before = roles.kind_of(session, member.id)
    try:
        with session.begin_nested():
            changed = roles.set_kind(session, member.id, body.kind, by=user.id, at=utc_now())
    except DBAPIError as exc:
        if HOLDS_CLIENTS not in str(exc.orig):
            raise
        raise ConflictError(
            "Hand this member's clients and future visits to a colleague first",
            code=HOLDS_CLIENTS,
        ) from None
    if changed:
        audit.log(
            AuditAction.PRACTICE_MEMBER_KIND_CHANGED,
            user,
            http_request,
            resource_type=ResourceType.PRACTICE,
            resource_id=practice.id,
            changes={"user_id": member.id, "from": before, "to": body.kind},
        )
    session.commit()
    if changed:
        # A deployment that counts clinicians recounts.
        notify_membership_change(
            practice.id, member.id, "became_staff" if body.kind == "staff" else "became_clinician"
        )
    return _response(practice, users, admins)


@router.put("/{user_id}/{role}")
def grant_practice_role(
    user_id: uuid.UUID,
    role: str,
    http_request: Request,
    user: User = Depends(require_active_subscription),
    users: UserRepository = Depends(get_user_repository),
    admins: PracticeAdminRepository = Depends(get_practice_admin_repository),
    audit: AuditService = Depends(get_audit_service),
) -> PracticeMembersResponse:
    """Give a member a role. Granting twice changes nothing."""
    practice = _as_manager(user)
    member = _target(practice, user_id, users)
    if roles.grant_role(get_db_session(), member.id, _known(role), by=user.id, at=utc_now()):
        audit.log(
            AuditAction.PRACTICE_ROLE_GRANTED,
            user,
            http_request,
            resource_type=ResourceType.PRACTICE,
            resource_id=practice.id,
            changes={"user_id": member.id, "role": role},
        )
    return _response(practice, users, admins)


@router.delete("/{user_id}/{role}")
def revoke_practice_role(
    user_id: uuid.UUID,
    role: str,
    http_request: Request,
    user: User = Depends(require_active_subscription),
    users: UserRepository = Depends(get_user_repository),
    admins: PracticeAdminRepository = Depends(get_practice_admin_repository),
    audit: AuditService = Depends(get_audit_service),
) -> PracticeMembersResponse:
    """Take a role from a member. Revoking twice changes nothing."""
    practice = _as_manager(user)
    member = _target(practice, user_id, users)
    if roles.revoke_role(get_db_session(), member.id, _known(role)):
        audit.log(
            AuditAction.PRACTICE_ROLE_REVOKED,
            user,
            http_request,
            resource_type=ResourceType.PRACTICE,
            resource_id=practice.id,
            changes={"user_id": member.id, "role": role},
        )
    return _response(practice, users, admins)
