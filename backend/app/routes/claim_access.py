# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which claims a caller reaches: through their grants, or as someone who may bill.

The practice's owner and admins (``billing_access.can_bill``) reach every
claim the ``rls_practice_billing`` policy shows them, whether or not they hold
a grant on the client; everyone else reaches a claim through the client.
:data:`LastSeenLookup` is when the practice last saw a client, for the
new-patient warning on claims and superbills. :data:`ReviewFindings` is what a
draft's note review stands in the way of (``app.claims.reviewed_codes``).
"""

from __future__ import annotations

from collections.abc import Callable  # at run time: FastAPI evaluates the dependency's signature
from datetime import date  # at run time, as Callable is
from typing import TYPE_CHECKING, Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, HTTPException, status

from ..auth.service import require_baa_acceptance
from ..billing_access import ClaimSource, can_bill, read_claim_source
from ..claims.prior_visits import last_seen_before
from ..claims.reviewed_codes import review_findings_reader
from ..claims.scrub import Finding  # noqa: TC001 - FastAPI reads it at runtime
from ..db import get_db_session
from ..models.claims import Claim  # noqa: TC001 - FastAPI reads it at runtime
from ..payments.balance import visit_is_paid
from ..people_term_lookup import practice_row_for
from ..repositories import get_appointment_repository, get_notes_repository, get_user_repository

if TYPE_CHECKING:
    from datetime import tzinfo

    from ..models import User
    from ..models.patient import Patient
    from ..repositories.claims import ClaimRepository
    from ..repositories.note import NotesRepository
    from ..repositories.patient import PatientRepository
    from ..repositories.patient_payment import PatientPaymentRepository
    from ..repositories.user import UserRepository
    from ..scheduling_engine.repositories.appointment import AppointmentRepository

_CLAIM_NOT_FOUND = "Claim not found."


# A string inside a module-level alias, as the claim routes declare theirs: a name
# the signature cannot resolve at run time is read as a query parameter.
CurrentUser = Annotated["User", Depends(require_baa_acceptance)]
UsersRepo = Annotated["UserRepository", Depends(get_user_repository)]
AppointmentsRepo = Annotated["AppointmentRepository", Depends(get_appointment_repository)]
NotesRepo = Annotated["NotesRepository", Depends(get_notes_repository)]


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


def get_review_findings(
    user: CurrentUser, appointments: AppointmentsRepo, notes: NotesRepo
) -> Callable[[Claim], list[Finding]]:
    """A draft's note-review findings, read through ``user``'s own grants."""
    return review_findings_reader(appointments, notes, user.id)


ReviewFindings = Annotated["Callable[[Claim], list[Finding]]", Depends(get_review_findings)]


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
