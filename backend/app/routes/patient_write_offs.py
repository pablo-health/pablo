# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Two ledger rows a practice writes itself: a write-off, and a payment it took.

Both are money events with no processor behind them, which is what puts them
together here and apart from ``patient_payments``: nothing in this module
contacts Stripe, and every row it writes is final the moment it is written.

``POST /api/patients/{patient_id}/payments`` records money the practice
already has — a cheque, cash, a transfer. Without it a practice that does not
put clients' cards on file cannot record being paid at all: the balance never
clears, and the statement that reads the same ledger tells the client they
have paid nothing. Named against a visit, the payment settles that visit the
way a card charge would, so it leaves the unbilled queue.

Write-offs: money a practice decides not to collect.

``POST /api/patients/{patient_id}/write-offs`` adds one ``write_off`` row to
the client's ledger. Three gates keep it from being an unlogged discount:

* ``reason`` must be one of ``app.db.models.WRITE_OFF_REASONS`` — the fixed
  set the CHECK constraint enforces.
* ``courtesy`` is refused unless the practice has opted into courtesy
  waivers on its billing profile; ``small_balance`` is refused unless the
  client's current balance is at or under the practice's own threshold.
* A balance a claim produced (:mod:`app.payments.insured_balance`) is only
  written off for hardship, a failed collection or a billing error, by a
  practice admin, who is recorded as its approver. No practice setting
  waives it.
* The amount can never exceed the balance — a write-off reduces a debt, it
  does not manufacture a credit. The repository holds that line, under a
  per-client lock, because two write-offs that each read the balance before
  either wrote would otherwise clear it twice over.

Per client, per amount, never a list: there is no bulk write-off route, and
writing off many clients' balances in one motion is a decision that deserves
a slower path than a checkbox.

Access and audit follow the rest of this route family: an unseen client is
404, never 403, and every write-off is a disclosure-grade audit event —
actor, reason, amount, and the claim ids the balance was standing against.
Never a diagnosis, never a payer's member id.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from ..auth.service import require_baa_acceptance
from ..db import get_db_session
from ..db.models import DEFAULT_CHARGE_CURRENCY, PAYMENT_METHODS, WRITE_OFF_REASONS
from ..models.audit import AuditAction, ResourceType
from ..models.payments import ChargeResponse, CreateWriteOffRequest, RecordPaymentRequest
from ..payments.balance import outcome_is_known, patient_balance, visit_is_paid
from ..payments.insured_balance import claimed_visits, has_insured_part
from ..permissions import clinician_roles
from ..repositories import (
    get_appointment_repository,
    get_appointment_type_repository,
    get_claim_repository,
    get_patient_coverage_repository,
    get_patient_payment_repository,
    get_patient_repository,
    get_payer_repository,
)
from ..repositories.patient_payment import WriteOffExceedsBalanceError
from ..services import AuditService, get_audit_service
from ..services.practice_billing_profile import load_billing_profile
from ._deps import client_not_found, visible_patient, visit_not_found, visit_on_client
from .patient_payments import _effective_rate_cents, _to_charge_response, open_claim_on_visit

if TYPE_CHECKING:
    from ..models import Patient, User
    from ..models.payments import PatientCharge
    from ..repositories.claims import ClaimRepository
    from ..repositories.coverage import PatientCoverageRepository, PayerRepository
    from ..repositories.patient import PatientRepository
    from ..repositories.patient_payment import PatientPaymentRepository
    from ..scheduling_engine.repositories.appointment import AppointmentRepository
    from ..scheduling_engine.repositories.appointment_type import AppointmentTypeRepository

router = APIRouter(prefix="/api/patients", tags=["patient-payments"])

PaymentsRepo = Annotated["PatientPaymentRepository", Depends(get_patient_payment_repository)]
PatientsRepo = Annotated["PatientRepository", Depends(get_patient_repository)]
CoverageRepo = Annotated["PatientCoverageRepository", Depends(get_patient_coverage_repository)]
PayersRepo = Annotated["PayerRepository", Depends(get_payer_repository)]
CurrentUser = Annotated["User", Depends(require_baa_acceptance)]
AppointmentsRepo = Annotated["AppointmentRepository", Depends(get_appointment_repository)]
AppointmentTypesRepo = Annotated[
    "AppointmentTypeRepository", Depends(get_appointment_type_repository)
]
ClaimsRepo = Annotated["ClaimRepository", Depends(get_claim_repository)]


class WriteOffPolicy(BaseModel):
    """The two practice-level switches a write-off is checked against."""

    allow_courtesy_writeoffs: bool = False
    small_balance_cents: int = 500


def get_write_off_policy() -> WriteOffPolicy:
    """The practice's waiver policy, read from its billing profile.

    A dependency of its own — like ``patient_statements.get_practice_block``
    beside it — so a test can override it directly rather than stand up a
    database session for one route.
    """
    profile = load_billing_profile(get_db_session())
    small_balance_cents = profile.get("small_balance_cents")
    return WriteOffPolicy(
        allow_courtesy_writeoffs=bool(profile.get("allow_courtesy_writeoffs")),
        small_balance_cents=small_balance_cents if isinstance(small_balance_cents, int) else 0,
    )


Policy = Annotated[WriteOffPolicy, Depends(get_write_off_policy)]


def _outstanding_claim_ids(ledger: list[PatientCharge]) -> list[str]:
    """The claims behind this client's ledger, for the audit trail.

    Every distinct claim id on the ledger, not an attempt to allocate this
    write-off to one bill in particular: a write-off is a lump sum against
    the whole balance, and the disclosure names every claim the balance could
    have come from rather than guessing which one it was.
    """
    return sorted({charge.claim_id for charge in ledger if charge.claim_id is not None})


#: The reasons a balance a claim produced may be written off for.
INSURED_REASONS = frozenset({"hardship", "failed_collection", "error"})

_NOTE_NEEDED = {
    "hardship": "Add a note on how the client's financial hardship was assessed.",
    "failed_collection": "Add a note on what was done to collect this balance.",
}


def _check_insured_write_off(reason: str, note: str | None, user: User) -> None:
    """Refuse a write-off a balance a claim produced may not take.

    403 for courtesy or small balance, whatever the practice's settings say,
    and for a caller who is not a practice admin. 422 for hardship or a
    failed collection with no note.
    """
    if reason not in INSURED_REASONS:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Part of this balance came from an insurance claim. It can be "
            "written off only for financial hardship, a failed collection or a "
            "billing error.",
        )
    if not clinician_roles.caller_is_owner_or_admin(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Part of this balance came from an insurance claim, so only a "
            "practice admin can write it off.",
        )
    if reason in _NOTE_NEEDED and not note:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=_NOTE_NEEDED[reason]
        )


@router.post("/{patient_id}/write-offs", response_model=ChargeResponse)
def create_write_off(
    patient_id: str,
    payload: CreateWriteOffRequest,
    request: Request,
    user: CurrentUser,
    payments: PaymentsRepo,
    patients: PatientsRepo,
    policy: Policy,
    coverage: CoverageRepo,
    payers: PayersRepo,
    claims: ClaimsRepo,
    audit: AuditService = Depends(get_audit_service),
) -> ChargeResponse:
    """Write off part or all of a client's balance, with a stated reason.

    404 for a client the caller cannot see, matching every other route in
    this family. 422 for a reason outside the fixed set, or for an amount
    that would take the write-off past what is actually owed, or for a
    reason whose note is missing. 403 for a reason practice policy has not
    opted into, and see :func:`_check_insured_write_off`.

    ``small_balance`` also needs the balance to be KNOWN, which it is not for
    a client whose payer settles through somebody else — see
    :func:`app.payments.balance.outcome_is_known`. The figure is a floor
    there, and a floor is short in exactly the direction that makes this
    write-off look allowed: a four-hundred-dollar debt whose remittance never
    reached us reads as nothing and sails under a five-dollar threshold.
    "Not worth chasing" is a judgement about an amount, so it needs the
    amount.

    The other two gates need no such guard. Refusing a write-off larger than
    the balance is only ever too STRICT when the balance is short, and
    courtesy is a policy switch that has nothing to do with the figure.

    The balance read here serves the policy gates and the audit trail. The
    amount-versus-balance check is the repository's, taken against a fresh
    read under the client's ledger lock, so the figure this route saw a moment
    ago is not the one the write-off is held to.
    """
    visible_patient(patients, patient_id, user.id, client_not_found)

    if payload.reason not in WRITE_OFF_REASONS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unknown write-off reason: {payload.reason!r}.",
        )

    ledger = payments.list_charges(patient_id)
    balance_cents = patient_balance(ledger).balance_cents
    visits = (charge.appointment_id for charge in ledger if charge.appointment_id is not None)
    insured = has_insured_part(ledger, claimed_visits(claims, visits))
    note = payload.note.strip() if payload.note else None
    if insured:
        _check_insured_write_off(payload.reason, note, user)
    elif payload.reason == "failed_collection" and not note:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=_NOTE_NEEDED[payload.reason]
        )

    if payload.reason == "courtesy" and not policy.allow_courtesy_writeoffs:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Courtesy write-offs are turned off for this practice. Turn them "
            "on in Settings > Billing before writing one off this way.",
        )
    if payload.reason == "small_balance":
        active = coverage.get_active(patient_id)
        if not outcome_is_known(payers.get(active.payer_id) if active is not None else None):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This client's balance isn't known here — this payer's "
                "remittances go to your billing service — so it can't be written "
                "off as a small balance.",
            )
        if balance_cents > policy.small_balance_cents:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This client's balance is above the practice's small-balance "
                "write-off threshold.",
            )

    try:
        charge = payments.add_write_off(
            patient_id=patient_id,
            amount_cents=payload.amount_cents,
            user_id=user.id,
            reason=payload.reason,
            note=payload.note,
            insured_balance=insured,
            approved_by=user.id if insured else None,
        )
    except WriteOffExceedsBalanceError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A write-off cannot exceed the client's balance.",
        ) from exc
    audit.log(
        AuditAction.PATIENT_WRITE_OFF_CREATED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        changes={
            "charge_id": charge.id,
            "reason": payload.reason,
            "amount_cents": payload.amount_cents,
            "claim_ids": _outstanding_claim_ids(ledger),
            "insured_balance": insured,
        },
    )
    return _to_charge_response(charge)


@router.post("/{patient_id}/payments", response_model=ChargeResponse)
def record_payment(
    patient_id: str,
    payload: RecordPaymentRequest,
    request: Request,
    user: CurrentUser,
    payments: PaymentsRepo,
    patients: PatientsRepo,
    appointments: AppointmentsRepo,
    appointment_types: AppointmentTypesRepo,
    claims: ClaimsRepo,
    audit: AuditService = Depends(get_audit_service),
) -> ChargeResponse:
    """Record money the practice took outside this system.

    A cheque at the end of a session, cash, a bank transfer. The row is
    written ``succeeded`` in its final form because it already happened —
    there is no processor to wait for and nothing to reconcile against, which
    is also why it never takes the one-pending-payment lock that stops a
    double-clicked card charge going through twice.

    Deliberately NOT gated on the balance — the one thing this route has in
    common with a charge rather than with a write-off. A client may pay ahead,
    and a client may pay more than they owe; both are ordinary, and both net
    correctly through arithmetic that already lets a balance go negative
    rather than clamping it. Refusing an overpayment here would make the
    ledger disagree with the bank, which is the wrong one to protect.

    404 for a client the caller cannot see, matching every other route in this
    family. 422 for a method outside the fixed set, for ``card``, and for
    ``other`` with no reference. With ``appointment_id``, see
    :func:`_check_visit_payment`.
    """
    patient = visible_patient(patients, patient_id, user.id, client_not_found)

    if payload.method not in PAYMENT_METHODS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unknown payment method: {payload.method!r}.",
        )
    if payload.method == "card":
        # A card row in this ledger is one a processor answered for. A
        # hand-written "paid by card" would read identically on a statement
        # while having no charge, no fee and nothing to reconcile against — so
        # the one method this route refuses is the one that has a real path.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Charge the card on file instead — a card payment is recorded "
            "when it goes through, not afterwards.",
        )
    if payload.method == "other" and not payload.reference:
        # The constraint says the same thing, but a 422 explaining it beats an
        # IntegrityError, and the reason is the same one write-offs give: an
        # unlabelled "other" is the row nobody can account for later.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Say what this payment was — one recorded as 'other' needs a reference.",
        )

    claim_id = None
    if payload.appointment_id is not None:
        claim_id = _check_visit_payment(
            payload, patient, user.id, appointments, appointment_types, payments, claims
        )

    # Against a visit the row is a ``session``: the bill and its payment in
    # one row, which nets to zero (``payments/balance.py``) and settles the visit.
    # With a claim open the payer's remittance raises the bill, so this only pays toward it.
    charge = payments.add_ledger_row(
        patient_id=patient_id,
        kind="payment" if payload.appointment_id is None or claim_id else "session",
        appointment_id=payload.appointment_id,
        claim_id=claim_id,
        amount_cents=payload.amount_cents,
        currency=DEFAULT_CHARGE_CURRENCY,
        user_id=user.id,
        method=payload.method,
        payment_reference=payload.reference,
        note=payload.note,
    )
    audit.log(
        AuditAction.PATIENT_PAYMENT_RECORDED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        changes={
            "charge_id": charge.id,
            "method": payload.method,
            "amount_cents": payload.amount_cents,
            "appointment_id": payload.appointment_id,
            "claim_id": claim_id,
        },
    )
    return _to_charge_response(charge)


def _check_visit_payment(
    payload: RecordPaymentRequest,
    patient: Patient,
    user_id: str,
    appointments: AppointmentRepository,
    appointment_types: AppointmentTypeRepository,
    payments: PatientPaymentRepository,
    claims: ClaimRepository,
) -> str | None:
    """Refuse a payment that cannot settle the visit it names; the visit's open claim id.

    404 for a visit that is not this client's or not the caller's to see, 409
    for one already settled. With a claim open any amount pays toward it;
    otherwise 422 for any amount but the visit's full rate.
    """
    if payload.appointment_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Visit not found.")
    appointment = visit_on_client(
        appointments, payload.appointment_id, patient.id, user_id, visit_not_found
    )
    # Settled the way the Unbilled queue reads it: a settling charge or a paid claim.
    claim = claims.latest_by_appointment([appointment.id]).get(appointment.id)
    if visit_is_paid(payments, appointment.id) or (claim is not None and claim.state == "paid"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="This visit has already been paid."
        )
    claim_open = open_claim_on_visit(claims, appointment.id)
    if claim_open is not None:
        return claim_open.id
    # A part or over-payment against a visit would net it to a balance while
    # dropping it from Unbilled, so those keep the visit-less path.
    rate_cents = _effective_rate_cents(
        patient, appointment.id, user_id, appointments, appointment_types, claims
    )
    if payload.amount_cents != rate_cents:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Record a different amount without picking a visit.",
        )
    return None
