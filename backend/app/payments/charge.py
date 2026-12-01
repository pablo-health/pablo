# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The half of a card charge where money moves.

Callers stage and commit the ledger row, and audit the intent, before calling
:func:`take_the_money`. Logs carry opaque ids and amounts only.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status

from .reconcile import METADATA_CHARGE_ID, METADATA_PRACTICE_ID, METADATA_USER_ID
from .stripe_api import payment_intent_request

if TYPE_CHECKING:
    from ..models.payments import CardOnFile, PatientCharge
    from ..repositories.patient_payment import PatientPaymentRepository
    from .provider import PaymentCredentials

logger = logging.getLogger(__name__)


def take_the_money(  # noqa: PLR0913 — keyword-only, every argument a distinct input
    *,
    charge: PatientCharge,
    card: CardOnFile,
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
    # STEP 1 — create the PaymentIntent UNCONFIRMED. No money moves yet.
    create_data: dict[str, Any] = {
        "amount": charge.amount_cents,
        "currency": charge.currency,
        "customer": card.stripe_customer_id,
        "payment_method": card.stripe_payment_method_id,
        # No off_session here. It says "nobody is at the keyboard for this
        # attempt", which is only meaningful where the attempt happens — and
        # Stripe rejects the create outright for naming it without confirm=true
        # (a 400, which this route turns into a 502). It goes on the confirm
        # below instead; splitting create from confirm is what buys the
        # committed intent id in step 2.
        # Cards only, as on the SetupIntent in routes/patient_payments.py: without it
        # the account's payment-method configuration decides, and a
        # redirect-based method cannot be charged with nobody at the keyboard.
        # This intent already names a specific payment_method, so the account
        # configuration does not bite today — it is pinned so that enabling a
        # new method in the Stripe dashboard cannot quietly change what this
        # charge path will accept.
        "payment_method_types[0]": "card",
        # Opaque ids only. Stripe copies PaymentIntent metadata onto the charge
        # it creates, so every event type the webhook handles carries these
        # back — which is what lets it tell this application's charges from the
        # ones the practice raises in its own Stripe dashboard. The charge id
        # names the ledger row (and is the breadcrumb a human follows from the
        # dashboard); the user id is the clinician the webhook arms the row
        # policy with and then verifies against the row it actually updated;
        # the practice id is how the webhook finds the right schema.
        f"metadata[{METADATA_CHARGE_ID}]": charge.id,
        f"metadata[{METADATA_USER_ID}]": user_id,
    }
    if practice_id is not None:
        create_data[f"metadata[{METADATA_PRACTICE_ID}]"] = practice_id
    application_fee_cents = credentials.application_fee_cents(charge.amount_cents)
    if application_fee_cents:
        create_data["application_fee_amount"] = application_fee_cents

    _, body = payment_intent_request(
        "/v1/payment_intents",
        secret_key=credentials.secret_key,
        account_id=credentials.account_id,
        data=create_data,
        idempotency_key=f"patient-charge-create:{charge.id}",
    )
    # A bare create cannot be declined — no charge is attempted — so anything
    # other than success was already raised as a 502 by the helper.
    payment_intent_id = str(body.get("id") or "")
    if not payment_intent_id:
        logger.error("payment_intent_create_no_id charge_id=%s", charge.id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The card processor returned no payment intent; the charge was not completed.",
        )

    # STEP 2 — write down what is about to be confirmed, and commit, before a
    # cent can move. This is the link a human (or the webhook) reconciles
    # against if the confirm below never comes back.
    payments.record_payment_intent(charge.id, payment_intent_id)

    # STEP 3 — confirm. This is where the card is actually charged, and where a
    # decline comes back. off_session belongs on this call: the clinician
    # raised the charge from a signed note, the client is not present to answer
    # a challenge, and telling Stripe so is what lets it fall back to the
    # mandate the SetupIntent already collected instead of asking for one.
    accepted, body = payment_intent_request(
        f"/v1/payment_intents/{payment_intent_id}/confirm",
        secret_key=credentials.secret_key,
        account_id=credentials.account_id,
        data={"off_session": "true"},
        idempotency_key=f"patient-charge-confirm:{charge.id}",
    )

    if accepted:
        intent = body
        detail = None
    else:
        # The decline envelope. The PaymentIntent still exists, and carries the
        # id already recorded in step 2.
        error = body.get("error") or {}
        intent = error.get("payment_intent") or {}
        detail = error.get("decline_code") or error.get("code")

    intent_status = intent.get("status")
    if accepted and intent_status == "succeeded":
        final_status, final_detail = "succeeded", None
    else:
        # Fall back to the intent's own status when the processor gave no code
        # — an off-session card that wants a challenge comes back
        # ``requires_action`` with nothing else. Never invent copy here; the UI
        # maps the token.
        final_status, final_detail = "failed", (detail or intent_status)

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
