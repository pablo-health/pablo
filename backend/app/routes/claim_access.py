# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which claims a caller reaches: through their grants, or as someone who may bill.

Whoever may bill for the practice (``billing_access.can_bill``) reaches every
claim the ``rls_practice_billing`` policy shows them, whether or not they hold
a grant on the client; everyone else reaches a claim through the client.
:data:`BillingClients` is the same split for a client's money: the client as
their bills name them, never the chart. :data:`LastSeenLookup` is when the
practice last saw a client, for the new-patient warning on claims and superbills.
"""

from __future__ import annotations

from collections.abc import Callable  # at run time: FastAPI evaluates the dependency's signature
from datetime import date  # at run time, as Callable is
from typing import TYPE_CHECKING, Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, HTTPException, status

from ..auth.service import require_baa_acceptance
from ..billing_access import (
    BillingClient,
    ClaimSource,
    can_bill,
    read_billing_client,
    read_claim_source,
)
from ..claims.prior_visits import last_seen_before
from ..db import get_db_session
from ..payments.balance import visit_is_paid
from ..people_term_lookup import practice_row_for
from ..permissions import clinician_roles
from ..repositories import get_user_repository

if TYPE_CHECKING:
    from datetime import tzinfo

    from ..models import User
    from ..models.claims import Claim
    from ..models.patient import Patient
    from ..repositories.claims import ClaimRepository
    from ..repositories.patient import PatientRepository
    from ..repositories.patient_payment import PatientPaymentRepository
    from ..repositories.user import UserRepository

_CLAIM_NOT_FOUND = "Claim not found."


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


def get_billing_client_reader(user: CurrentUser) -> Callable[[str], BillingClient | None]:
    """The billing read of a client: any client to someone who may bill, else a granted one."""
    practice = practice_row_for(user)
    db = get_db_session()
    return lambda patient_id: read_billing_client(db, practice, user, patient_id)


BillingClients = Annotated[
    "Callable[[str], BillingClient | None]", Depends(get_billing_client_reader)
]


def billed_client(
    clients: Callable[[str], BillingClient | None],
    patient_id: str,
    not_found: Callable[[str], Exception],
) -> BillingClient:
    """The client the caller may bill, or ``not_found(patient_id)`` raised, as if unknown."""
    client = clients(patient_id)
    if client is None:
        raise not_found(patient_id)
    return client


def client_names_for(
    patients: PatientRepository, user: User, patient_ids: set[str]
) -> dict[str, str | None]:
    """Each client's name as ``user`` may read it: any live client to someone who bills."""
    if clinician_roles.caller_bills(user):
        names = {c.id: f"{c.first_name} {c.last_name}" for c in patients.practice_directory()}
        return {pid: names.get(pid) for pid in patient_ids}
    return {
        pid: p.display_name if (p := patients.get(pid, user.id)) else None for pid in patient_ids
    }


def require_claim(
    claims: ClaimRepository,
    patients: PatientRepository,
    claim_id: str,
    user_id: str,
    billing: Callable[[str], ClaimSource | None] | None,
) -> tuple[Claim, Patient | None]:
    """404 for an absent claim, and for one whose client the caller cannot see.

    With ``billing`` (the caller may bill) the client is ``None`` when they
    hold no grant on it, and the claim is theirs to act on all the same.
    """
    claim = claims.get(claim_id)
    if claim is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_CLAIM_NOT_FOUND)
    patient = patients.get(claim.patient_id, user_id)
    if patient is None and billing is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_CLAIM_NOT_FOUND)
    return claim, patient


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
