# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A practice member's kind (clinician or staff) and the per-practice roles they hold.

A member is a clinician unless ``practice_staff`` holds a row for them; staff
never act as a clinician (:mod:`app.db.staff_guards`). Roles are capabilities a
member holds besides their kind, kept in ``practice_member_roles``. The engine
registers ``front_desk`` and ``biller``; a deployment registers more at boot
with :func:`register_practice_role`. A stored role nobody registered grants
nothing, so a row written by another deployment never breaks this one.

Reads and writes run on the session's practice schema, except
:func:`staff_ids`, which names its schema.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from fastapi import Depends
from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert

from ..api_errors import ForbiddenError
from ..auth.service import require_baa_acceptance
from ..db import get_db_session
from ..db.models import PracticeMemberRoleRow, PracticeStaffRow
from ..db.rls_plan import quote_identifier
from ..models import User  # noqa: TC001 — fastapi resolves the annotation at runtime

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

type MemberKind = Literal["clinician", "staff"]

_roles: dict[str, str] = {"front_desk": "Front desk", "biller": "Biller"}


def register_practice_role(key: str, label: str) -> None:
    """Make *key* a role this deployment grants, shown as *label*. Re-registering relabels it."""
    _roles[key] = label


def registered_roles() -> dict[str, str]:
    """Every role this deployment grants, key to label."""
    return dict(_roles)


def is_staff(session: Session, user_id: str) -> bool:
    return session.get(PracticeStaffRow, user_id) is not None


def is_staff_here(user_id: str) -> bool:
    """:func:`is_staff`, on the request's practice."""
    return is_staff(get_db_session(), user_id)


def kind_of(session: Session, user_id: str) -> MemberKind:
    return "staff" if is_staff(session, user_id) else "clinician"


def staff_ids(session: Session, schema: str) -> set[str]:
    """The staff members of the practice in *schema*, whatever schema the session is on."""
    table = f"{quote_identifier(schema)}.practice_staff"
    rows = session.execute(text(f"SELECT user_id::text FROM {table}"))  # noqa: S608 — quoted identifier
    return {str(row[0]) for row in rows}


def member_status(session: Session, user_id: str) -> dict[str, object]:
    """The ``/me/status`` fields: ``member_kind`` and ``practice_roles``."""
    return {"member_kind": kind_of(session, user_id), "practice_roles": roles_of(session, user_id)}


def stored_roles(session: Session, user_id: str) -> list[str]:
    """Every role row *user_id* holds, registered or not, sorted."""
    rows = session.execute(
        select(PracticeMemberRoleRow.role).where(PracticeMemberRoleRow.user_id == user_id)
    ).scalars()
    return sorted(rows)


def roles_of(session: Session, user_id: str) -> list[str]:
    """The registered roles *user_id* holds, sorted."""
    return [role for role in stored_roles(session, user_id) if role in _roles]


def holds_role(session: Session, user_id: str, role: str) -> bool:
    return role in _roles and role in stored_roles(session, user_id)


def holds_role_here(user_id: str, role: str) -> bool:
    """:func:`holds_role`, on the request's practice."""
    return holds_role(get_db_session(), user_id, role)


def grant_role(session: Session, user_id: str, role: str, *, by: str, at: datetime) -> bool:
    """Give *user_id* the role. False when they already held it."""
    written = session.execute(
        insert(PracticeMemberRoleRow)
        .values(user_id=user_id, role=role, granted_by=by, granted_at=at)
        .on_conflict_do_nothing()
        .returning(PracticeMemberRoleRow.role)
    ).first()
    return written is not None


def revoke_role(session: Session, user_id: str, role: str) -> bool:
    """Take the role from *user_id*. False when they did not hold it."""
    gone = session.execute(
        delete(PracticeMemberRoleRow)
        .where(PracticeMemberRoleRow.user_id == user_id, PracticeMemberRoleRow.role == role)
        .returning(PracticeMemberRoleRow.role)
    ).first()
    return gone is not None


def set_kind(session: Session, user_id: str, kind: MemberKind, *, by: str, at: datetime) -> bool:
    """Make *user_id* staff or a clinician. False when they already were.

    Making staff of a member who holds a client or a future visit raises the
    database's ``HOLDS_CLIENTS`` error (:mod:`app.db.staff_guards`).
    """
    if kind == "staff":
        statement = (
            insert(PracticeStaffRow)
            .values(user_id=user_id, made_by=by, made_at=at)
            .on_conflict_do_nothing()
            .returning(PracticeStaffRow.user_id)
        )
        return session.execute(statement).first() is not None
    return _unstaff(session, user_id)


def _unstaff(session: Session, user_id: str) -> bool:
    gone = session.execute(
        delete(PracticeStaffRow)
        .where(PracticeStaffRow.user_id == user_id)
        .returning(PracticeStaffRow.user_id)
    ).first()
    return gone is not None


def clear_member(session: Session, user_id: str) -> tuple[list[str], bool]:
    """Take every role and the staff row from a leaving member.

    Returns the roles taken, and whether the member was staff.
    """
    gone = session.execute(
        delete(PracticeMemberRoleRow)
        .where(PracticeMemberRoleRow.user_id == user_id)
        .returning(PracticeMemberRoleRow.role)
    ).scalars()
    return sorted(gone), _unstaff(session, user_id)


def require_clinician(user: User = Depends(require_baa_acceptance)) -> User:
    """FastAPI dependency: 403 for a staff member, who never records a session or writes a note."""
    if is_staff_here(user.id):
        raise ForbiddenError("Staff members don't see clients clinically", code="NOT_A_CLINICIAN")
    return user
