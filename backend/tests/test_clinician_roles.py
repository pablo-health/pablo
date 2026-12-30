# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Every action against every caller: the four roles and an owner or admin with no grant.

The expected table is written out here on purpose, so a change to
``app.permissions.clinician_roles.ALLOWED`` has to change this test too.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest
from app.api_errors import ForbiddenError, NotFoundError
from app.models.enums import ClinicianRole
from app.permissions import clinician_roles
from app.permissions.clinician_roles import (
    ClientPermissions,
    ClinicianAction,
    may,
    require_visit_coding,
)

if TYPE_CHECKING:
    from app.models import User
    from app.scheduling_engine.models.appointment import Appointment

A = ClinicianAction
P, CT, S, C = (
    ClinicianRole.PRIMARY,
    ClinicianRole.CO_TREATING,
    ClinicianRole.SUPERVISOR,
    ClinicianRole.COVERING,
)
OWNER = "owner_or_admin_without_grant"

EXPECTED: dict[ClinicianAction, set[object]] = {
    A.EDIT_OWN_NOTE: {P, CT, C},
    A.EDIT_FINALIZED_NOTE: set(),
    A.COSIGN_NOTE: {S},
    A.CHANGE_DIAGNOSIS: {P, C},
    A.CHANGE_TREATMENT_PLAN: {P, C},
    A.VIEW_RATES: {P, CT},
    A.EDIT_RATES: {P},
    A.DISCHARGE: {P, OWNER},
    A.TRANSFER: {P, OWNER},
    A.GRANT_ACCESS: {P, OWNER},
    A.CODE_VISIT: {P, CT, C, OWNER},
    A.MERGE: {P, OWNER},
}


def _decide(action: ClinicianAction, caller: object) -> bool:
    if caller == OWNER:
        return may(action, None, is_owner_or_admin=True, note_author_is_caller=True)
    assert isinstance(caller, ClinicianRole)
    return may(action, caller, note_author_is_caller=True)


@pytest.mark.parametrize("caller", [P, CT, S, C, OWNER])
@pytest.mark.parametrize("action", list(ClinicianAction))
def test_each_action_and_caller(action: ClinicianAction, caller: object) -> None:
    assert _decide(action, caller) is (caller in EXPECTED[action])


@pytest.mark.parametrize("role", list(ClinicianRole))
def test_a_finalized_note_refuses_everyone_its_author_included(role: ClinicianRole) -> None:
    assert not may(A.EDIT_OWN_NOTE, role, note_author_is_caller=True, note_finalized=True)


@pytest.mark.parametrize("role", list(ClinicianRole))
def test_nobody_edits_a_colleagues_note(role: ClinicianRole) -> None:
    assert not may(A.EDIT_OWN_NOTE, role, note_author_is_caller=False)


def test_an_owner_holding_a_supervisor_grant_still_transfers_but_sees_no_rate(
    mock_user: User,
) -> None:
    owner = ClientPermissions(mock_user, "p", S)
    owner.__dict__["owner_or_admin"] = True
    assert owner.may(A.TRANSFER)
    assert not owner.may(A.VIEW_RATES)


def test_refusal_is_403_on_a_client_the_caller_sees_and_404_on_one_they_do_not(
    mock_user: User,
) -> None:
    with pytest.raises(ForbiddenError):
        ClientPermissions(mock_user, "p", S).require(A.CHANGE_DIAGNOSIS)
    with pytest.raises(NotFoundError):
        ClientPermissions(mock_user, "p", None).require(A.CHANGE_DIAGNOSIS)


def test_abilities_list_what_the_role_may_do(mock_user: User) -> None:
    assert ClientPermissions(mock_user, "p", CT).abilities() == [
        A.EDIT_OWN_NOTE,
        A.VIEW_RATES,
        A.CODE_VISIT,
    ]


def test_an_owner_holding_a_supervisor_grant_codes_the_visit(mock_user: User) -> None:
    """The owner bills any visit in the practice, so may code one they only supervise."""
    owner = ClientPermissions(mock_user, "p", S)
    owner.__dict__["owner_or_admin"] = True
    assert owner.may(A.CODE_VISIT)


def _visit(user_id: str) -> Appointment:
    return cast("Appointment", SimpleNamespace(user_id=user_id, patient_id="p"))


@pytest.mark.parametrize("role", [P, CT, C])
def test_only_the_visits_own_clinician_codes_it(
    mock_user: User, monkeypatch: pytest.MonkeyPatch, role: ClinicianRole
) -> None:
    """A colleague's visit is refused even to a role that codes its own visits."""
    monkeypatch.setattr(clinician_roles, "roles_held", lambda _u, ids: dict.fromkeys(ids, role))

    require_visit_coding(mock_user, _visit(mock_user.id), ["service_code"])
    with pytest.raises(ForbiddenError) as refused:
        require_visit_coding(mock_user, _visit("a-colleague"), ["service_code"])
    assert refused.value.code == "CLINICIAN_ROLE_FORBIDS"
    require_visit_coding(mock_user, _visit("a-colleague"), ["title", "place_of_service"])


def test_the_owner_codes_only_their_own_visits(
    mock_user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(clinician_roles, "roles_held", lambda _u, _ids: {})
    monkeypatch.setattr(clinician_roles, "caller_is_owner_or_admin", lambda _user: True)

    require_visit_coding(mock_user, _visit(mock_user.id), ["diagnosis_codes"])
    with pytest.raises(ForbiddenError):
        require_visit_coding(mock_user, _visit("a-colleague"), ["diagnosis_codes"])
