# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which claims a caller reaches: through their grants, or as someone who may bill.

Whoever may bill for the practice (``billing_access.can_bill``) reaches every
claim the ``rls_practice_billing`` policy shows them, whether or not they hold
a grant on the client; everyone else reaches a claim through the client, and
only where :func:`claims_shown` admits it: a role that sees the client's rate,
or the clinician who ran the claim's session.
:data:`LastSeenLookup` is when the practice last saw a client, for the
new-patient warning on claims and superbills.
"""

from __future__ import annotations

from collections.abc import Callable  # at run time: FastAPI evaluates the dependency's signature
from datetime import date  # at run time, as Callable is
from functools import cache
from typing import TYPE_CHECKING, Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, HTTPException, status
from sqlalchemy import select

from ..auth.service import require_baa_acceptance
from ..billing_access import ClaimSource, can_bill, read_claim_source
from ..claims.prior_visits import last_seen_before
from ..db import get_db_session
from ..db.models import AppointmentRow
from ..payments.balance import visit_is_paid
from ..people_term_lookup import practice_row_for
from ..permissions.clinician_roles import rate_visible
from ..repositories import get_user_repository
from ..repositories.postgres.patient import _is_uuid

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from datetime import tzinfo

    from ..models import User
    from ..models.claims import Claim
    from ..models.claims_holds import RemittanceHold
    from ..models.patient import Patient
    from ..repositories.claims import ClaimRepository
    from ..repositories.patient import PatientRepository
    from ..repositories.patient_payment import PatientPaymentRepository
    from ..repositories.remittance_hold import RemittanceHoldRepository
    from ..repositories.user import UserRepository

_CLAIM_NOT_FOUND = "Claim not found."
_HOLD_NOT_FOUND = "Remittance hold not found."


# A string inside a module-level alias, as the claim routes declare theirs: a name
# the signature cannot resolve at run time is read as a query parameter.
CurrentUser = Annotated["User", Depends(require_baa_acceptance)]
UsersRepo = Annotated["UserRepository", Depends(get_user_repository)]


def _practice_timezone(users: UserRepository, user_id: str) -> tzinfo:
    """The clinician's calendar timezone; UTC if it is unset or unknown."""
    try:
        return ZoneInfo(users.get_preferences(user_id).timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def get_last_seen_lookup(user: CurrentUser, users: UsersRepo) -> Callable[[str, date], date | None]:
    """When the practice last saw a client before a date of service, as ``user`` may see.

    Days are ``user``'s calendar days, not the treating clinician's.
    """
    return lambda patient_id, service_date: last_seen_before(
        get_db_session(), patient_id, service_date, _practice_timezone(users, user.id)
    )


LastSeenLookup = Annotated["Callable[[str, date], date | None]", Depends(get_last_seen_lookup)]


def get_claim_source_reader(user: CurrentUser) -> Callable[[str], ClaimSource | None] | None:
    """The billing read of any visit in the practice, or ``None`` when ``user`` may not bill."""
    practice = practice_row_for(user)
    if practice is None or not can_bill(practice, user):
        return None
    db = get_db_session()
    return lambda appointment_id: read_claim_source(db, practice, user, appointment_id)


ClaimSourceReader = Annotated[
    "Callable[[str], ClaimSource | None] | None", Depends(get_claim_source_reader)
]


def _visits(claim: Claim | None) -> set[str]:
    if claim is None:
        return set()
    return {line.appointment_id for line in claim.lines if line.appointment_id is not None}


def _visits_run_by(user_id: str, visit_ids: set[str]) -> set[str]:
    """Which of *visit_ids* the caller held: the session's own clinician, not the claim's text."""
    ids = [visit for visit in visit_ids if _is_uuid(visit)]
    if not ids:
        return set()
    held = get_db_session().scalars(
        select(AppointmentRow.id).where(
            AppointmentRow.id.in_(ids), AppointmentRow.user_id == user_id
        )
    )
    return {str(visit) for visit in held}


def _shown[T](
    user_id: str,
    items: Sequence[T],
    patient_id: Callable[[T], str],
    visits: Callable[[T], set[str]],
) -> list[T]:
    rated = rate_visible(user_id, {patient_id(item) for item in items})
    rest = [item for item in items if patient_id(item) not in rated]
    ran = _visits_run_by(user_id, {visit for item in rest for visit in visits(item)})
    return [item for item in items if patient_id(item) in rated or not ran.isdisjoint(visits(item))]


def claims_shown(user_id: str, claims: Iterable[Claim], *, may_bill: bool) -> list[Claim]:
    """The *claims* the caller may see, amounts and all, in order.

    Whoever may bill sees them all; anyone else, a claim on a client whose rate
    their role shows (``VIEW_RATES``) or one for a session they ran themselves.
    """
    listed = list(claims)
    if may_bill:
        return listed
    return _shown(user_id, listed, lambda claim: claim.patient_id, _visits)


def holds_shown(
    user_id: str,
    holds: Sequence[RemittanceHold],
    claims: ClaimRepository,
    *,
    may_bill: bool,
) -> list[RemittanceHold]:
    """The *holds* whose claim :func:`claims_shown` admits."""
    if may_bill:
        return list(holds)
    visits = cache(lambda claim_id: _visits(claims.get(claim_id)))
    return _shown(user_id, holds, lambda hold: hold.patient_id, lambda hold: visits(hold.claim_id))


def require_claim(
    claims: ClaimRepository,
    patients: PatientRepository,
    claim_id: str,
    user_id: str,
    billing: Callable[[str], ClaimSource | None] | None,
    *,
    may_bill: bool | None = None,
) -> tuple[Claim, Patient | None]:
    """404 for an absent claim, one whose client the caller cannot see, or one not shown them.

    With ``billing`` (the caller may bill) the client is ``None`` when they
    hold no grant on it, and the claim is theirs to act on all the same.
    ``may_bill`` overrides ``billing`` for :func:`claims_shown` where a route
    still asks for a grant of a biller.
    """
    claim = claims.get(claim_id)
    if claim is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_CLAIM_NOT_FOUND)
    patient = patients.get(claim.patient_id, user_id)
    if patient is None and billing is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_CLAIM_NOT_FOUND)
    bills = billing is not None if may_bill is None else may_bill
    if not claims_shown(user_id, [claim], may_bill=bills):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_CLAIM_NOT_FOUND)
    return claim, patient


def require_hold(
    holds: RemittanceHoldRepository,
    patients: PatientRepository,
    claims: ClaimRepository,
    hold_id: str,
    user_id: str,
    *,
    may_bill: bool,
) -> tuple[RemittanceHold, Patient]:
    """404 for an absent hold, one whose client the caller cannot see, or one not shown them.

    404 rather than 403: whether a hold exists on somebody else's client is
    itself something this caller has no business learning.
    """
    hold = holds.get(hold_id)
    if hold is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_HOLD_NOT_FOUND)
    patient = patients.get(hold.patient_id, user_id)
    if patient is None or not holds_shown(user_id, [hold], claims, may_bill=may_bill):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_HOLD_NOT_FOUND)
    return hold, patient


def visit_paid(
    charges: PatientPaymentRepository,
    billing: Callable[[str], ClaimSource | None] | None,
    appointment_id: str,
) -> bool:
    """Whether the client already paid the visit in full.

    The client's charges follow their grants, so a biller asks the billing read.
    """
    source = billing(appointment_id) if billing is not None else None
    if source is not None and source.visit_paid is not None:
        return source.visit_paid
    return visit_is_paid(charges, appointment_id)


def client_name(claim: Claim, patient: Patient | None) -> str:
    """The chart's name, or the claim's own snapshot of it for a biller with no grant."""
    if patient is not None:
        return patient.display_name
    named = claim.subscriber_snapshot.patient
    return " ".join(part for part in (named.first_name, named.last_name) if part)
