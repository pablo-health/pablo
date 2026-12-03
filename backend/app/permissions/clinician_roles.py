# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What each clinician role may do on a client: one action x role table.

Row security decides whether a person sees a client at all; this decides what
they may do there. Routes ask :func:`for_client` and never compare roles
themselves, so a rule changes here and nowhere else.
"""

from __future__ import annotations

import uuid
from enum import StrEnum
from functools import cached_property
from types import MappingProxyType
from typing import TYPE_CHECKING

from sqlalchemy import select

from ..api_errors import ForbiddenError, NotFoundError
from ..auth.service import _resolve_practice
from ..db import get_db_session
from ..db.models import PatientClinicianRow
from ..db.platform_models import PracticeRow
from ..db.practice_owner import is_owner_or_admin
from ..models.enums import ClinicianRole
from ..notes.treatment_plan import TREATMENT_PLAN_DEFINITION
from ..repositories.postgres._grants import grant_in_force

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from sqlalchemy.orm import Session

    from ..models import User
    from ..models.note import Note


#: The patient fields that are the client's rate, shown only where VIEW_RATES allows.
RATE_FIELDS: tuple[str, ...] = ("rate_cents", "sliding_scale_note", "pays_without_insurance")


class ClinicianAction(StrEnum):
    EDIT_OWN_NOTE = "edit_own_note"
    EDIT_FINALIZED_NOTE = "edit_finalized_note"
    CHANGE_DIAGNOSIS = "change_diagnosis"
    CHANGE_TREATMENT_PLAN = "change_treatment_plan"
    VIEW_RATES = "view_rates"
    EDIT_RATES = "edit_rates"
    DISCHARGE = "discharge"
    TRANSFER = "transfer"
    GRANT_ACCESS = "grant_access"


_P = ClinicianRole.PRIMARY
_CT = ClinicianRole.CO_TREATING
_C = ClinicianRole.COVERING

#: Who may take each action on a client they hold a grant on. A supervisor reads only.
ALLOWED: Mapping[ClinicianAction, frozenset[ClinicianRole]] = MappingProxyType(
    {
        ClinicianAction.EDIT_OWN_NOTE: frozenset({_P, _CT, _C}),
        ClinicianAction.EDIT_FINALIZED_NOTE: frozenset(),
        ClinicianAction.CHANGE_DIAGNOSIS: frozenset({_P, _C}),
        ClinicianAction.CHANGE_TREATMENT_PLAN: frozenset({_P, _C}),
        ClinicianAction.VIEW_RATES: frozenset({_P, _CT}),
        ClinicianAction.EDIT_RATES: frozenset({_P}),
        ClinicianAction.DISCHARGE: frozenset({_P}),
        ClinicianAction.TRANSFER: frozenset({_P}),
        ClinicianAction.GRANT_ACCESS: frozenset({_P}),
    }
)

#: What the practice owner or an admin may do on any client, grant or not.
OWNER_OR_ADMIN: frozenset[ClinicianAction] = frozenset(
    {ClinicianAction.DISCHARGE, ClinicianAction.TRANSFER, ClinicianAction.GRANT_ACCESS}
)


def may(
    action: ClinicianAction,
    role: ClinicianRole | None,
    *,
    is_owner_or_admin: bool = False,
    note_author_is_caller: bool | None = None,
    note_finalized: bool | None = None,
) -> bool:
    """Whether a caller holding *role* (None: no grant) may take *action*."""
    if action is ClinicianAction.EDIT_OWN_NOTE:
        if note_finalized:
            action = ClinicianAction.EDIT_FINALIZED_NOTE
        elif note_author_is_caller is False:
            return False
    if is_owner_or_admin and action in OWNER_OR_ADMIN:
        return True
    return role is not None and role in ALLOWED[action]


def roles_held(
    session: Session, user_id: str, patient_ids: Iterable[str]
) -> dict[str, ClinicianRole]:
    """The role *user_id* holds in force on each client; the request is armed as them."""
    ids = [pid for pid in patient_ids if _is_uuid(pid)]
    if not ids:
        return {}
    rows = session.execute(
        select(PatientClinicianRow.patient_id, PatientClinicianRow.role).where(
            PatientClinicianRow.user_id == user_id,
            PatientClinicianRow.patient_id.in_(ids),
            grant_in_force(),
        )
    )
    return {str(pid): ClinicianRole(role) for pid, role in rows}


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def caller_is_owner_or_admin(user: User) -> bool:
    resolved = _resolve_practice(user.id, user.email)
    practice = get_db_session().get(PracticeRow, resolved[0]) if resolved else None
    return practice is not None and is_owner_or_admin(practice, user)


class ClientPermissions:
    """The caller's standing on one client, read once per request."""

    def __init__(self, user: User, patient_id: str, role: ClinicianRole | None) -> None:
        self.user = user
        self.patient_id = patient_id
        self.role = role

    @cached_property
    def owner_or_admin(self) -> bool:
        return caller_is_owner_or_admin(self.user)

    def may(
        self,
        action: ClinicianAction,
        *,
        note_author_is_caller: bool | None = None,
        note_finalized: bool | None = None,
    ) -> bool:
        owner = action in OWNER_OR_ADMIN and self.owner_or_admin
        return may(
            action,
            self.role,
            is_owner_or_admin=owner,
            note_author_is_caller=note_author_is_caller,
            note_finalized=note_finalized,
        )

    def require(self, action: ClinicianAction, **note: bool | None) -> None:
        """403 when the role forbids *action*; 404 for a client the caller can't see."""
        if self.may(action, **note):
            return
        if self.role is None:
            raise NotFoundError("Patient not found", {"patient_id": self.patient_id})
        raise ForbiddenError(
            "Your role on this client doesn't allow that",
            {"action": action.value},
            code="CLINICIAN_ROLE_FORBIDS",
        )

    def require_note_write(self, note: Note) -> None:
        """Write *note*: the treatment plan by its rule, any other note by its author only.

        A note from before authors were recorded counts as the primary's.
        """
        if note.note_type == TREATMENT_PLAN_DEFINITION.key:
            self.require(ClinicianAction.CHANGE_TREATMENT_PLAN)
            return
        author = note.author_user_id
        mine = author == self.user.id if author else self.role is ClinicianRole.PRIMARY
        self.require(ClinicianAction.EDIT_OWN_NOTE, note_author_is_caller=mine)

    def abilities(self) -> list[ClinicianAction]:
        """Every action the caller may take on the client, for the frontend's controls."""
        return [
            a
            for a in ClinicianAction
            if a is not ClinicianAction.EDIT_FINALIZED_NOTE and self.may(a)
        ]


def for_client(user: User, patient_id: str) -> ClientPermissions:
    """The caller's permissions on *patient_id*."""
    role = roles_held(get_db_session(), user.id, [patient_id]).get(patient_id)
    return ClientPermissions(user, patient_id, role)


def for_clients(user: User, patient_ids: Iterable[str]) -> dict[str, ClientPermissions]:
    """The caller's permissions on each of *patient_ids*, in one read."""
    ids = list(patient_ids)
    roles = roles_held(get_db_session(), user.id, ids)
    return {pid: ClientPermissions(user, pid, roles.get(pid)) for pid in ids}
