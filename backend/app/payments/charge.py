# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The half of a card charge where money moves.

Callers stage and commit the ledger row, and audit the intent, before calling
:func:`take_the_money`. Logs carry opaque ids and amounts only.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from fastapi import HTTPException, status

from .processor import ChargeRequest
from .reconcile import METADATA_CHARGE_ID, METADATA_PRACTICE_ID, METADATA_USER_ID

if TYPE_CHECKING:
    from ..models.payments import CardOnFile, PatientCharge
    from ..repositories.patient_payment import PatientPaymentRepository
    from .processor import PaymentProcessor
    from .provider import PaymentCredentials

logger = logging.getLogger(__name__)

#: Shown as "The processor had an error. Trying again may work.", which is true here.
_NOT_CREATED = "processing_error"


def take_the_money(  # noqa: PLR0913 — keyword-only, every argument a distinct input
    *,
    charge: PatientCharge,
    card: CardOnFile,
    processor: PaymentProcessor,
    credentials: PaymentCredentials,
    practice_id: str | None,
    user_id: str,
    payments: PatientPaymentRepository,
) -> PatientCharge:
    """Move the money for an already-staged, already-committed ledger row.

    Every caller reaches here having written its row and audited the intent
    first; this is the half where a cent can actually move, and it is one
    function so that the create-then-confirm ordering below exists once. A
    second copy of it is a second chance to get the ordering wrong, and the
    ordering is the whole safety property.

    Returns the row in its settled state — ``succeeded``, or ``failed``
    carrying the processor's reason. A decline is not an exception: it is an
    outcome, and it belongs on the ledger.
    """
    # STEP 1 — create the payment UNCONFIRMED. No money moves yet.
    # Opaque ids only, and the processor hands them back on every event about
    # this charge, which is how the webhook tells this application's charges
    # from the ones the practice raises in its own processor dashboard. The
    # charge id names the ledger row (and is the breadcrumb a human follows
    # from the dashboard); the user id is the clinician the webhook arms the
    # row policy with and then verifies against the row it actually updated;
    # the practice id is how the webhook finds the right schema.
    metadata = {METADATA_CHARGE_ID: charge.id, METADATA_USER_ID: user_id}
    if practice_id is not None:
        metadata[METADATA_PRACTICE_ID] = practice_id
    try:
        payment_intent_id = processor.create_charge(
            credentials,
            ChargeRequest(
                amount_cents=charge.amount_cents,
                currency=charge.currency,
                customer_id=card.stripe_customer_id,
                payment_method_id=card.stripe_payment_method_id or "",
                metadata=metadata,
                application_fee_cents=credentials.application_fee_cents(charge.amount_cents),
                idempotency_key=f"patient-charge-create:{charge.id}",
            ),
        )
    except Exception:
        _close_unconfirmed(payments, charge)
        raise
    if not payment_intent_id:
        logger.error("payment_intent_create_no_id charge_id=%s", charge.id)
        _close_unconfirmed(payments, charge)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The card processor returned no payment intent; the charge was not completed.",
        )

    # STEP 2 — write down what is about to be confirmed, and commit, before a
    # cent can move. This is the link a human (or the webhook) reconciles
    # against if the confirm below never comes back.
    payments.record_payment_intent(charge.id, payment_intent_id)

    # STEP 3 — confirm. This is where the card is actually charged, and where a
    # decline comes back. Never invent copy for a failure; the UI maps the
    # processor's token.
    attempt = processor.confirm_charge(
        credentials, payment_intent_id, idempotency_key=f"patient-charge-confirm:{charge.id}"
    )
    if attempt.succeeded:
        final_status, final_detail = "succeeded", None
    else:
        final_status, final_detail = "failed", attempt.detail

    settled = payments.close_charge(charge.id, status=final_status, status_detail=final_detail)

    # Opaque ledger id and amount only — no client id here; the audit row the
    # caller wrote before staging carries that linkage.
    logger.info(
        "patient_charge_attempted charge_id=%s kind=%s amount_cents=%d status=%s detail=%s",
        settled.id,
        settled.kind,
        settled.amount_cents,
        settled.status,
        settled.status_detail,
    )
    return settled


def _close_unconfirmed(payments: PatientPaymentRepository, charge: PatientCharge) -> None:
    """Fail a row whose create never returned an id: no confirm ran, so no money moved.

    Left ``pending`` it would block the visit or the balance for good, since no webhook names it.
    """
    payments.close_charge(charge.id, status="failed", status_detail=_NOT_CREATED)
