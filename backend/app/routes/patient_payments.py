# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Self-pay card payments: keep a client's card on file and charge it.

A practice charges its own clients through its own processor account, reached
only through :class:`app.payments.processor.PaymentProcessor` (Stripe unless
the deployment configures another). No card number reaches this process: the
browser posts the card straight to the processor against the setup this module
returns, and what comes back is an opaque payment-method id plus brand, last
four and expiry.

Routes
------

* ``POST .../payment-method/setup`` — mint or reuse the processor customer,
  return the client secret the browser collects the card with.
* ``POST .../payment-method`` — read the confirmed setup back and store
  what actually got attached.
* ``GET  .../payment-method`` — what is on file.
* ``GET  .../charge-amount`` — what a charge would come to, so the clinician
  sees the figure before authorising it.
* ``POST .../charges`` — charge the card. One click, one charge: no
  scheduler, nothing fires on session completion, no automatic retry. A
  copay is the same route with ``kind="copay"``.
* ``POST .../charge-balance`` — charge everything owed, stamping the bills it
  cleared with its id.
* ``GET  .../charges`` / ``GET .../balance`` — the ledger, and its total.

Write-before-money ordering (load-bearing)
------------------------------------------

Two commits before a cent moves:

1. The ledger row is written ``pending`` and committed BEFORE the processor
   is called, so an attempt that dies mid-flight still leaves a row saying "we
   tried". Calling the processor first would lose exactly the cases somebody
   needs to look at.
2. The payment is created **unconfirmed**, its id stamped on that row and
   committed, and only then confirmed. The extra round trip buys one
   guarantee: every payment that could have moved money is already written
   down. Confirming inside create would let a timeout leave the processor
   holding a completed payment whose id was never learned.

A decline is terminal — the row stays ``failed`` with the decline code in
``status_detail``, and retrying is a fresh, explicit charge.

Access
------

The client must be one the caller can see, decided by reading them through
the request's tenant-scoped repository. Either way the answer is **404, never
403** — a 403 would confirm the id exists.

What crosses to the processor is an amount and opaque ids. The customer
carries the client id so a human can match it to a chart; the payment carries the
ledger row id, clinician and practice, which is what lets the webhook tell
our charges from the ones the practice raises in its own dashboard. No
clinical content, and no names in the logs.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from ..auth.service import TenantContext, get_tenant_context, require_baa_acceptance
from ..claims.watchdog import OPEN_STATES
from ..db.models import DEFAULT_CHARGE_CURRENCY
from ..models.audit import AuditAction, ResourceType
from ..models.payments import (
    MAX_CHARGE_CENTS,
    BalanceResponse,
    CardOnFile,
    CardOnFileResponse,
    CardSetupConfirmation,
    CardSetupResponse,
    ChargeAmountResponse,
    ChargeResponse,
    CreateChargeRequest,
    PatientCharge,
    VisitBalanceResponse,
)
from ..payments.balance import (
    BalanceSummary,
    outcome_is_known,
    patient_balance,
    visit_is_paid,
)
from ..payments.charge import take_the_money
from ..payments.copay import copay_cents
from ..payments.insured_balance import claimed_visits
from ..payments.provider import PaymentCredentials, get_payment_credential_provider
from ..payments.registry import get_payment_processor
from ..permissions.clinician_roles import ClinicianAction, for_client
from ..repositories import (
    get_appointment_repository,
    get_appointment_type_repository,
    get_claim_repository,
    get_patient_coverage_repository,
    get_patient_payment_repository,
    get_patient_repository,
    get_payer_repository,
)
from ..repositories.patient_payment import PaymentAlreadyInFlightError, VisitChargeInFlightError
from ..scheduling_engine.services.rate_resolver import resolve_rate_cents
from ..services import AuditService, get_audit_service
from ._deps import client_not_found, fee_hidden, visible_patient, visit_not_found, visit_on_client

if TYPE_CHECKING:
    from ..models import Patient, User
    from ..models.claims import Claim
    from ..payments.processor import PaymentProcessor
    from ..repositories.claims import ClaimRepository
    from ..repositories.coverage import PatientCoverageRepository, PayerRepository
    from ..repositories.patient import PatientRepository
    from ..repositories.patient_payment import PatientPaymentRepository
    from ..scheduling_engine.repositories.appointment import AppointmentRepository
    from ..scheduling_engine.repositories.appointment_type import AppointmentTypeRepository

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/patients", tags=["patient-payments"])

# Repositories are declared as dependencies rather than called inline, matching
# the rest of the route layer: the wiring is visible in each signature and a
# test can swap any of them without patching module globals.
PaymentsRepo = Annotated["PatientPaymentRepository", Depends(get_patient_payment_repository)]
PatientsRepo = Annotated["PatientRepository", Depends(get_patient_repository)]
AppointmentsRepo = Annotated["AppointmentRepository", Depends(get_appointment_repository)]
AppointmentTypesRepo = Annotated[
    "AppointmentTypeRepository", Depends(get_appointment_type_repository)
]
CoverageRepo = Annotated["PatientCoverageRepository", Depends(get_patient_coverage_repository)]
PayersRepo = Annotated["PayerRepository", Depends(get_payer_repository)]
ClaimsRepo = Annotated["ClaimRepository", Depends(get_claim_repository)]
CurrentUser = Annotated["User", Depends(require_baa_acceptance)]
Tenant = Annotated[TenantContext, Depends(get_tenant_context)]


def _to_charge_response(charge: PatientCharge) -> ChargeResponse:
    return ChargeResponse(
        id=charge.id,
        amount_cents=charge.amount_cents,
        refunded_cents=charge.refunded_cents,
        currency=charge.currency,
        status=charge.status,
        status_detail=charge.status_detail,
        appointment_id=charge.appointment_id,
        kind=charge.kind,
        claim_id=charge.claim_id,
        write_off_reason=charge.write_off_reason,
        note=charge.note,
        method=charge.method,
        payment_reference=charge.payment_reference,
        settled_by_charge_id=charge.settled_by_charge_id,
        created_at=charge.created_at,
        updated_at=charge.updated_at,
    )


def _outcome_is_known(
    coverage: PatientCoverageRepository, payers: PayerRepository, patient_id: str
) -> bool:
    """Whether this client's settled amounts reach us — see ``outcome_is_known``.

    Two reads to answer it: the client's active coverage names a payer, and
    the payer says where its remittances go. A client with neither is private
    pay, which is the case the underlying rule treats as fully known.
    """
    active = coverage.get_active(patient_id)
    payer = payers.get(active.payer_id) if active is not None else None
    return outcome_is_known(payer)


def _to_balance_response(summary: BalanceSummary, *, outcome_known: bool = True) -> BalanceResponse:
    return BalanceResponse(
        owed_cents=summary.owed_cents,
        collected_cents=summary.collected_cents,
        written_off_cents=summary.written_off_cents,
        adjusted_cents=summary.adjusted_cents,
        credited_cents=summary.credited_cents,
        balance_cents=summary.balance_cents,
        outcome_known=outcome_known,
        by_visit=[
            VisitBalanceResponse(
                appointment_id=visit.appointment_id,
                owed_cents=visit.owed_cents,
                collected_cents=visit.collected_cents,
                written_off_cents=visit.written_off_cents,
                adjusted_cents=visit.adjusted_cents,
                credited_cents=visit.credited_cents,
                balance_cents=visit.balance_cents,
            )
            for visit in summary.by_visit
        ],
    )


def _to_card_response(card: CardOnFile) -> CardOnFileResponse:
    return CardOnFileResponse(
        brand=card.card_brand,
        last4=card.card_last4,
        exp_month=card.card_exp_month,
        exp_year=card.card_exp_year,
        chargeable=card.chargeable,
    )


def _require_credentials(practice_id: str | None) -> PaymentCredentials:
    """The credentials this practice charges with, or 503.

    503 rather than 403: nothing is forbidden, the deployment simply has no
    card processing configured for this practice yet.
    """
    credentials = get_payment_credential_provider().credentials_for_practice(practice_id)
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Card payments are not configured.",
        )
    return credentials


def _require_processor(credentials: PaymentCredentials) -> PaymentProcessor:
    """The processor the credentials name, or 503 when none is registered under it."""
    processor = get_payment_processor(credentials.processor)
    if processor is None:
        logger.error("payment_processor_unregistered kind=%s", credentials.processor)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Card payments are not configured.",
        )
    return processor


def _effective_rate_cents(
    patient: Patient,
    appointment_id: str | None,
    user_id: str,
    appointments: AppointmentRepository,
    appointment_types: AppointmentTypeRepository,
    claims: ClaimRepository,
) -> int | None:
    """What this client's sessions cost: their own rate, else the type's default.

    ``None`` when neither is set — a legitimate answer meaning "nobody has said
    what this costs", never zero — and for a visit a live claim covers, whose
    client share the payer sets. The precedence itself lives in one place
    (:func:`resolve_rate_cents`) and is not re-derived here.

    Shared by the charge route and the preview so the figure a clinician is
    shown is the figure that would actually be charged, rather than two
    derivations that can drift apart.
    """
    appointment_type = None
    if appointment_id is not None:
        if claimed_visits(claims, [appointment_id]):
            return None
        appointment = appointments.get(appointment_id, user_id)
        if appointment is not None and appointment.appointment_type_id is not None:
            appointment_type = appointment_types.get(appointment.appointment_type_id, user_id)
    return resolve_rate_cents(patient.rate_cents, appointment_type)


def _resolve_amount_cents(
    payload: CreateChargeRequest,
    patient: Patient,
    user_id: str,
    appointments: AppointmentRepository,
    appointment_types: AppointmentTypeRepository,
    coverage: PatientCoverageRepository,
    claims: ClaimRepository,
) -> int:
    """What to charge: the caller's amount, else whatever ``kind`` resolves to.

    A ``session`` charge resolves to the client's effective rate; a ``copay``
    resolves to what the covered client pays at the door. Deliberately
    resolved here rather than taken from the caller even though the queue row
    already displayed a figure: the amount the browser was shown can be
    stale, and money is decided on this side.

    422 when nothing resolves. Charging a guessed amount, or zero, is worse
    than refusing — and for a copay the full session rate is exactly the
    wrong guess, so it is never the fallback.
    """
    if payload.amount_cents is not None:
        return payload.amount_cents

    if payload.kind == "copay":
        amount_cents = copay_cents(coverage.get_active(patient.id))
        if amount_cents is None or amount_cents <= 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="No copay is on file for this client; send an amount to charge.",
            )
        return amount_cents

    amount_cents = _effective_rate_cents(
        patient, payload.appointment_id, user_id, appointments, appointment_types, claims
    )
    if amount_cents is None or amount_cents <= 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="No rate is set for this client or appointment type; send an amount to charge.",
        )
    return amount_cents


def _claim_on_visit(payload: CreateChargeRequest, claims: ClaimRepository) -> str | None:
    """The claim this charge belongs to, so a remittance can net it out.

    Read from the visit rather than accepted from the caller: a claim id in a
    request body is one a caller could point at somebody else's claim, and
    the visit already knows which claim covers it. Only a copay carries one —
    a full-rate self-pay charge has no claim behind it by definition.
    """
    if payload.kind != "copay" or payload.appointment_id is None:
        return None
    claim = claims.latest_by_appointment([payload.appointment_id]).get(payload.appointment_id)
    return claim.id if claim is not None else None


def open_claim_on_visit(claims: ClaimRepository, appointment_id: str) -> Claim | None:
    """The visit's newest claim while the payer may still bill the client a share of it.

    A void or a paid claim is not open: a void leaves the visit self-pay, and paid is settled.
    Nor is an original draft (frequency 1): no payer has it, and a draft cannot be voided.
    A replacement draft (frequency 7) stays open, because its parent is with a payer.
    """
    claim = claims.latest_by_appointment([appointment_id]).get(appointment_id)
    if (
        claim is None
        or claim.frequency_code == "8"
        or (claim.state == "draft" and claim.frequency_code == "1")
        or claim.state not in OPEN_STATES
    ):
        return None
    return claim


@router.post("/{patient_id}/payment-method/setup", response_model=CardSetupResponse)
def start_card_setup(
    patient_id: str,
    request: Request,
    user: CurrentUser,
    tenant: Tenant,
    payments: PaymentsRepo,
    patients: PatientsRepo,
    audit: AuditService = Depends(get_audit_service),
) -> CardSetupResponse:
    """Mint the client's processor customer (once) and a setup to collect a card.

    Returns the client secret for the browser, together with the publishable key
    and account it must be initialised with. Nothing chargeable exists yet —
    the payment-method id only arrives once the browser confirms, which is what
    ``POST .../payment-method`` records.

    503 when no publishable key is configured, before anything is created: the
    browser could not collect a card with what we would hand it, and minting a
    customer and a setup for a flow that cannot finish leaves litter in the
    practice's processor account for nothing.
    """
    credentials = _require_credentials(tenant.practice_id)
    processor = _require_processor(credentials)
    if not credentials.publishable_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Card payments are not configured.",
        )
    visible_patient(patients, patient_id, user.id, client_not_found)

    card = payments.get_card_on_file(patient_id)
    if card is None:
        customer_id = processor.create_customer(
            credentials,
            metadata={"pablo_patient_id": patient_id},
            # Keyed on the client, not random: a double-click must not mint two
            # customers for the same person.
            idempotency_key=f"patient-customer-create:{patient_id}",
        )
        card = payments.start_card_setup(
            patient_id=patient_id,
            stripe_customer_id=customer_id,
            user_id=user.id,
            processor_kind=processor.kind,
        )

    client_secret = processor.start_card_setup(credentials, customer_id=card.stripe_customer_id)

    audit.log(
        AuditAction.PATIENT_PAYMENT_SETUP_STARTED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
    )
    # No client id in the log line — the audit row above is where a client
    # identifier belongs.
    logger.info("patient_payment_setup_started")
    return CardSetupResponse(
        client_secret=client_secret,
        publishable_key=credentials.publishable_key,
        stripe_account_id=credentials.account_id,
    )


@router.post("/{patient_id}/payment-method", response_model=CardOnFileResponse)
def complete_card_setup(
    patient_id: str,
    payload: CardSetupConfirmation,
    request: Request,
    user: CurrentUser,
    tenant: Tenant,
    payments: PaymentsRepo,
    patients: PatientsRepo,
    audit: AuditService = Depends(get_audit_service),
) -> CardOnFileResponse:
    """Record the card the browser just confirmed, as the processor reports it.

    The browser sends only the setup id; the payment-method id, brand, last
    four and expiry are read back from the processor. Trusting the browser for
    those would let a caller write display fields that do not match the card
    that will actually be charged.

    409 when the setup has not succeeded — there is nothing to store yet.
    """
    credentials = _require_credentials(tenant.practice_id)
    processor = _require_processor(credentials)
    visible_patient(patients, patient_id, user.id, client_not_found)

    card = payments.get_card_on_file(patient_id)
    if card is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Card setup was not started for this client.",
        )

    setup = processor.read_card_setup(credentials, payload.setup_intent_id)
    # The setup must belong to THIS client's customer. Without this a caller
    # could hand over a setup id from someone else's setup and attach that
    # card to this client's row.
    if setup.customer_id != card.stripe_customer_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Setup intent not found.")
    if setup.payment_method_id is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Card setup is not complete."
        )

    stored_card = processor.read_card(credentials, setup.payment_method_id)

    updated = payments.complete_card_setup(
        patient_id=patient_id,
        stripe_payment_method_id=setup.payment_method_id,
        brand=stored_card.brand,
        last4=stored_card.last4,
        exp_month=stored_card.exp_month,
        exp_year=stored_card.exp_year,
        user_id=user.id,
    )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Card setup was not started for this client.",
        )

    audit.log(
        AuditAction.PATIENT_PAYMENT_METHOD_STORED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
    )
    logger.info("patient_payment_method_stored brand=%s", updated.card_brand)
    return _to_card_response(updated)


@router.get("/{patient_id}/payment-method", response_model=CardOnFileResponse)
def get_card_on_file(
    patient_id: str,
    request: Request,
    user: CurrentUser,
    tenant: Tenant,
    payments: PaymentsRepo,
    patients: PatientsRepo,
    audit: AuditService = Depends(get_audit_service),
) -> CardOnFileResponse:
    """What card is on file, so the charge button knows whether to enable itself.

    404 when there is none, matching the unknown-client shape: the caller asks
    "is there a card", and "no" is an absent resource rather than an empty
    object every caller would have to special-case.
    """
    _require_credentials(tenant.practice_id)
    visible_patient(patients, patient_id, user.id, client_not_found)

    card = payments.get_card_on_file(patient_id)
    if card is None or not card.chargeable:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No card on file.")

    audit.log(
        AuditAction.PATIENT_PAYMENT_METHOD_VIEWED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
    )
    return _to_card_response(card)


@router.get("/{patient_id}/charge-amount", response_model=ChargeAmountResponse)
def get_charge_amount(
    patient_id: str,
    request: Request,
    user: CurrentUser,
    tenant: Tenant,
    patients: PatientsRepo,
    appointments: AppointmentsRepo,
    appointment_types: AppointmentTypesRepo,
    claims: ClaimsRepo,
    audit: AuditService = Depends(get_audit_service),
    appointment_id: str | None = None,
) -> ChargeAmountResponse:
    """What a charge with no explicit amount would come to, before it is made.

    The clinician has to see the figure before authorising it, and the amount
    is resolved on this side — so without this the only way to learn it would
    be to charge the card and read the receipt.

    ``amount_cents`` is ``None`` when no rate is set anywhere, which is the
    same condition the charge route refuses on; the UI asks for an amount
    rather than offering a one-click charge for a number nobody chose.
    """
    credentials = _require_credentials(tenant.practice_id)
    patient = visible_patient(patients, patient_id, user.id, client_not_found)
    hidden_fee = fee_hidden(patient, appointment_id, user.id, appointments)
    rate_hidden = hidden_fee or not for_client(user, patient_id).may(ClinicianAction.VIEW_RATES)
    amount_cents = (
        None
        if rate_hidden
        else _effective_rate_cents(
            patient, appointment_id, user.id, appointments, appointment_types, claims
        )
    )

    audit.log(
        AuditAction.PATIENT_CHARGE_AMOUNT_VIEWED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
    )
    return ChargeAmountResponse(
        amount_cents=amount_cents,
        currency=DEFAULT_CHARGE_CURRENCY,
        application_fee_bps=credentials.application_fee_bps,
        application_fee_cents=(
            None if amount_cents is None else credentials.application_fee_cents(amount_cents)
        ),
        rate_hidden=rate_hidden,
    )


@router.post("/{patient_id}/charges", response_model=ChargeResponse)
def create_charge(
    patient_id: str,
    payload: CreateChargeRequest,
    request: Request,
    user: CurrentUser,
    tenant: Tenant,
    payments: PaymentsRepo,
    patients: PatientsRepo,
    appointments: AppointmentsRepo,
    appointment_types: AppointmentTypesRepo,
    coverage: CoverageRepo,
    claims: ClaimsRepo,
    audit: AuditService = Depends(get_audit_service),
) -> ChargeResponse:
    """Charge the card on file — one click, one charge, no automatic retry.

    Ledger row first (``pending``, committed), then the processor, then the row is
    updated from the outcome. See the module docstring for why that ordering is
    load-bearing.

    On a decline the row lands ``failed`` with the decline code in
    ``status_detail`` and this returns **200 with that row**, not an error: the
    attempt succeeded as an operation, it is the card that said no, and the
    clinician needs the ledger row and the reason rather than an exception that
    discards both.

    422 for a ``session`` amount on a visit that is not the visit's rate; with no rate,
    the typed amount is its bill. 409 for a ``session`` charge on a visit with an open
    claim (:func:`open_claim_on_visit`) or one pending (:func:`_visit_charge_in_flight`).
    """
    credentials = _require_credentials(tenant.practice_id)
    processor = _require_processor(credentials)
    patient = visible_patient(patients, patient_id, user.id, client_not_found)
    if payload.appointment_id is not None:
        visit_on_client(appointments, payload.appointment_id, patient.id, user.id, visit_not_found)
        if visit_is_paid(payments, payload.appointment_id):
            raise HTTPException(
                status.HTTP_409_CONFLICT, detail="This visit has already been paid."
            )
        # A pending row may already hold the money: a timed-out call leaves it there.
        if _visit_charge_in_flight(payments.list_charges(patient_id), payload.appointment_id):
            raise HTTPException(status.HTTP_409_CONFLICT, detail=_VISIT_CHARGE_IN_FLIGHT)
        # The remittance bills the client's share, so a full-rate bill beside it bills twice.
        if payload.kind == "session" and open_claim_on_visit(claims, payload.appointment_id):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail="This visit has an insurance claim open. Charge the copay instead.",
            )
        # A visit's bill is its newest session attempt (balance.visit_bills), so a part-amount
        # would replace it. With no rate it is the bill; a colleague's unread type fee is a rate.
        if payload.kind == "session" and payload.amount_cents is not None:
            rate_cents = _effective_rate_cents(
                patient, payload.appointment_id, user.id, appointments, appointment_types, claims
            )
            hidden = fee_hidden(patient, payload.appointment_id, user.id, appointments)
            if (rate_cents is not None or hidden) and payload.amount_cents != rate_cents:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Charge a different amount without picking a visit.",
                )

    card = payments.get_card_on_file(patient_id)
    if card is None or not card.chargeable:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="No card on file for this client."
        )

    amount_cents = _resolve_amount_cents(
        payload, patient, user.id, appointments, appointment_types, coverage, claims
    )

    # Audited HERE, not after the processor answers. The § 164.312(b) event is "this
    # clinician initiated a charge against this client", and that is true the
    # moment the ledger row exists. Recording it only on a successful outcome
    # would lose the audit trail for exactly the attempts someone later asks
    # about — a decline, or a call that never came back. The OUTCOME lives on
    # the ledger row this event names. Both are committed together, before
    # the processor is called at all, so a failure below can roll neither away.
    try:
        charge = payments.stage_charge(
            patient_id=patient_id,
            appointment_id=payload.appointment_id,
            amount_cents=amount_cents,
            currency=DEFAULT_CHARGE_CURRENCY,
            user_id=user.id,
            processor_kind=processor.kind,
            kind=payload.kind,
            claim_id=_claim_on_visit(payload, claims),
        )
    except VisitChargeInFlightError as exc:
        # Two requests both passed the check above; the database refused the second.
        raise HTTPException(status.HTTP_409_CONFLICT, detail=_VISIT_CHARGE_IN_FLIGHT) from exc
    audit.log(
        AuditAction.PATIENT_CHARGE_CREATED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        changes={"charge_id": charge.id, "kind": charge.kind},
    )
    payments.commit()
    return _to_charge_response(
        take_the_money(
            charge=charge,
            card=card,
            processor=processor,
            credentials=credentials,
            practice_id=tenant.practice_id,
            user_id=user.id,
            payments=payments,
        )
    )


@router.post("/{patient_id}/charge-balance", response_model=ChargeResponse)
def charge_balance(
    patient_id: str,
    request: Request,
    user: CurrentUser,
    tenant: Tenant,
    payments: PaymentsRepo,
    patients: PatientsRepo,
    coverage: CoverageRepo,
    payers: PayersRepo,
    audit: AuditService = Depends(get_audit_service),
) -> ChargeResponse:
    """Charge the card on file for everything this client owes.

    The whole balance or nothing. There is no partial-payment parameter, and
    the amount is not a parameter either: it is read from the ledger here, so
    a figure the browser saw a minute ago cannot be the figure that gets
    charged after a remittance has landed in between.

    The row is written with kind ``payment`` — money collected against bills
    somebody else raised. Not ``session``: a session row is itself a bill, so
    settling a ``patient_resp`` with one would re-bill the very amount it was
    paying off and leave the balance where it started.

    On success the bills it paid off are stamped with this charge's id. That
    is provenance for the statement — which payment cleared which visit — and
    not an input to the balance, which nets the payment against the bills on
    its own.

    409 when nothing is owed, and 409 while a payment for this client is
    already in flight. Both are needed to stop a double-click charging the
    card twice, and neither is sufficient alone — see
    :func:`_payment_already_in_flight`. A decline comes back the way it does
    everywhere else — 200, with a ``failed`` row carrying the reason.

    A client whose payer sends its remittances elsewhere gets a different
    409 when the ledger totals nothing, because "this client owes nothing"
    is then a claim we cannot make: their share of an insured visit arrives
    as an 835 we never receive, so zero here means unknown, not settled.
    What is owed above zero is still chargeable — it is money on the ledger
    either way, and the figure can only be short.
    """
    credentials = _require_credentials(tenant.practice_id)
    processor = _require_processor(credentials)
    visible_patient(patients, patient_id, user.id, client_not_found)

    card = payments.get_card_on_file(patient_id)
    if card is None or not card.chargeable:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="No card on file for this client."
        )

    ledger = payments.list_charges(patient_id)
    if _payment_already_in_flight(ledger):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_PAYMENT_IN_FLIGHT)

    amount_cents = patient_balance(ledger).balance_cents
    if amount_cents <= 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This client owes nothing."
                if _outcome_is_known(coverage, payers, patient_id)
                else _OUTCOME_UNKNOWN
            ),
        )
    if amount_cents > MAX_CHARGE_CENTS:
        # The same blast-radius cap the per-charge route applies, which a
        # balance built from many rows can reach without anybody typing it.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The balance is too large to charge in one go.",
        )

    try:
        charge = payments.stage_charge(
            patient_id=patient_id,
            appointment_id=None,
            amount_cents=amount_cents,
            currency=DEFAULT_CHARGE_CURRENCY,
            user_id=user.id,
            processor_kind=processor.kind,
            kind="payment",
        )
    except PaymentAlreadyInFlightError as exc:
        # The check above is a read followed by an insert, so two requests can
        # both pass it. This is the same refusal arriving from the only place
        # that can be certain — and it is the same 409, because from the
        # clinician's side nothing different happened.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=_PAYMENT_IN_FLIGHT
        ) from exc
    audit.log(
        AuditAction.PATIENT_CHARGE_CREATED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        changes={"charge_id": charge.id, "amount_cents": amount_cents},
    )
    payments.commit()

    settled = take_the_money(
        charge=charge,
        card=card,
        processor=processor,
        credentials=credentials,
        practice_id=tenant.practice_id,
        user_id=user.id,
        payments=payments,
    )
    if settled.status == "succeeded":
        for owed in _bills_this_payment_clears(ledger):
            payments.record_settlement(owed.id, settled_by_charge_id=settled.id)
    return _to_charge_response(settled)


#: Said by the pre-check and by the database constraint behind it. One
#: string, because a clinician who double-clicked should not get two
#: different accounts of what happened depending on how close the two
#: requests landed.
_PAYMENT_IN_FLIGHT = "A payment for this client is already being processed."

_VISIT_CHARGE_IN_FLIGHT = "A charge for this visit is already being processed."


def _visit_charge_in_flight(ledger: list[PatientCharge], appointment_id: str) -> bool:
    """Is a session or copay charge on this visit still waiting on the processor?

    A ``failed`` row does not count, so a decline can be retried. A pending row
    has an intent id, and blocks until the processor's webhook settles it.
    """
    return any(
        row.kind in ("session", "copay")
        and row.status == "pending"
        and row.appointment_id == appointment_id
        for row in ledger
    )


#: Said instead of "owes nothing" when the ledger cannot know. Names where
#: the answer is rather than leaving her to work out why the number is zero.
_OUTCOME_UNKNOWN = (
    "What this client owes isn't known here — this payer's remittances go to "
    "your billing service, not to Pablo."
)


def _payment_already_in_flight(ledger: list[PatientCharge]) -> bool:
    """Is a balance payment for this client already on its way to the processor?

    The zero-balance check alone does NOT stop a double-click, and reasoning
    that it does is the trap here. A staged row is written ``pending``, and
    ``pending`` is deliberately not a status the balance counts as collected —
    the money has not arrived. So while the first request sits inside
    :func:`take_the_money`, the balance is still the full amount, and a second
    request arriving in that window reads it, passes the zero check, stages its
    own row and charges the card for the whole balance a second time. What the
    client then has is two charges and a credit the practice has to notice and
    refund.

    This closes the window a double-click actually produces: the first request
    commits its ``pending`` row before contacting the processor, so the second
    one sees it.

    It is not airtight on its own, and is no longer asked to be — two requests
    can both read the ledger before either has inserted, and this check passes
    for both. The unique partial index ``ux_patient_charges_one_pending_payment``
    is what makes the refusal true; the caller turns the resulting
    :class:`~app.repositories.patient_payment.PaymentAlreadyInFlightError` into
    the same 409. This check stays because it answers the ordinary case — a
    clinician clicking twice a second apart — without a round trip to a
    constraint violation, and because it reads as the rule rather than as a
    consequence of one.

    A ``failed`` row does not block anything: a decline is terminal, and
    retrying is a fresh charge the clinician asks for.

    The cost of this check is that a row stranded at ``pending`` blocks further
    collection until something resolves it. That is the right way round — a row
    stuck pending means the processor may be holding a completed payment, and
    charging again on top of it is the outcome worth refusing. The webhook
    settles any row that got as far as a PaymentIntent; one that never did needs
    a human, which is what ``log_unreconciled`` exists to surface.
    """
    return any(row.kind == "payment" and row.status == "pending" for row in ledger)


def _bills_this_payment_clears(ledger: list[PatientCharge]) -> list[PatientCharge]:
    """The rows to stamp with the payment's id.

    ``patient_resp`` rows only, and only ones not already stamped. Those are
    the bills a payment exists to clear: a payer said the client owes this
    much, and nothing on the row itself ever collects it.

    A ``session`` row is not stamped: it is its own payment attempt, and a
    declined one is retried as a fresh session charge on the same visit bill.
    """
    return [
        row for row in ledger if row.kind == "patient_resp" and row.settled_by_charge_id is None
    ]


@router.get("/{patient_id}/charges", response_model=list[ChargeResponse])
def list_charges(
    patient_id: str,
    request: Request,
    user: CurrentUser,
    payments: PaymentsRepo,
    patients: PatientsRepo,
    audit: AuditService = Depends(get_audit_service),
) -> list[ChargeResponse]:
    """This client's charge ledger, newest first.

    Not gated on ``_require_credentials``, for the same reason as the balance
    below: listing rows the practice already holds needs no card processor.
    The chart reads this on every open to count the Charges tab, so gating it
    answered a 503 for every chart in a practice that takes no cards, and hid
    the history of one that had taken cards and since disconnected.
    """
    visible_patient(patients, patient_id, user.id, client_not_found)
    for_client(user, patient_id).require(ClinicianAction.VIEW_RATES)

    audit.log(
        AuditAction.PATIENT_CHARGES_VIEWED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
    )
    return [_to_charge_response(charge) for charge in payments.list_charges(patient_id)]


@router.get("/{patient_id}/balance", response_model=BalanceResponse)
def get_patient_balance(
    patient_id: str,
    request: Request,
    user: CurrentUser,
    payments: PaymentsRepo,
    patients: PatientsRepo,
    coverage: CoverageRepo,
    payers: PayersRepo,
    audit: AuditService = Depends(get_audit_service),
) -> BalanceResponse:
    """What this client owes, computed from their ledger rows.

    Deliberately NOT gated on ``_require_credentials``, unlike the charge
    routes beside it. A balance is arithmetic over rows the practice already
    has: a practice that bills insurance and takes no cards at all still has
    ``patient_resp`` rows a client owes against, and refusing to total them
    because no card processor is configured would be answering a question
    nobody asked.
    """
    visible_patient(patients, patient_id, user.id, client_not_found)
    for_client(user, patient_id).require(ClinicianAction.VIEW_RATES)

    # The same disclosure as the ledger read beside it, over strictly fewer
    # facts — the totals are derived from exactly those rows — so it is
    # recorded as the same access rather than inventing a second action that
    # would split one client's financial history across two audit streams.
    audit.log(
        AuditAction.PATIENT_CHARGES_VIEWED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
    )
    return _to_balance_response(
        patient_balance(payments.list_charges(patient_id)),
        outcome_known=_outcome_is_known(coverage, payers, patient_id),
    )
