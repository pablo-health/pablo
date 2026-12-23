# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Stripe as a :class:`~app.payments.processor.PaymentProcessor`.

Customers, SetupIntents and PaymentIntents through the REST client in
:mod:`.client`; webhook events through :mod:`.events`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ..processor import (
    CardDetails,
    CardSetup,
    ChargeAttempt,
    DisputeDetails,
    LedgerUpdate,
    PaymentEvent,
    PaymentEventKind,
)
from .client import payment_intent_request, stripe_request
from .events import (
    DISPUTE_EVENTS,
    event_metadata,
    extract_balance_transaction,
    extract_charge_fields,
    extract_refunded_cents,
    fetch_payment_intent_metadata,
    verify_signature,
)
from .fee_refund import refund_application_fee

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ...settings import Settings
    from ..processor import ChargeRequest
    from ..provider import PaymentCredentials

#: The Stripe events this engine acts on, and what each means for a charge.
#: The two dispute events are delivered only once the endpoint's subscription
#: in the Stripe dashboard includes them.
_EVENT_KINDS: dict[str, PaymentEventKind] = {
    "payment_intent.succeeded": PaymentEventKind.SUCCEEDED,
    "payment_intent.payment_failed": PaymentEventKind.FAILED,
    "charge.refunded": PaymentEventKind.REFUNDED,
    "charge.dispute.created": PaymentEventKind.DISPUTE_OPENED,
    "charge.dispute.closed": PaymentEventKind.DISPUTE_CLOSED,
}


def _body(event: PaymentEvent) -> dict[str, Any]:
    if event.body is None:
        raise ValueError("event has no data.object")
    return event.body


class StripeProcessor:
    """The built-in processor: charges a saved card on a Stripe account."""

    kind = "stripe"

    # --- Saved cards --------------------------------------------------------

    def create_customer(
        self, credentials: PaymentCredentials, *, metadata: Mapping[str, str], idempotency_key: str
    ) -> str:
        customer = stripe_request(
            "POST",
            "/v1/customers",
            secret_key=credentials.secret_key,
            account_id=credentials.account_id,
            data={f"metadata[{key}]": value for key, value in metadata.items()},
            idempotency_key=idempotency_key,
        )
        return str(customer["id"])

    def start_card_setup(self, credentials: PaymentCredentials, *, customer_id: str) -> str:
        intent = stripe_request(
            "POST",
            "/v1/setup_intents",
            secret_key=credentials.secret_key,
            account_id=credentials.account_id,
            data={
                "customer": customer_id,
                # off_session, because the saved card is charged later with
                # nobody at the keyboard — that is what card-on-file means.
                "usage": "off_session",
                # Cards only, stated explicitly rather than left to the
                # account's payment-method configuration.
                #
                # Omitting this does not mean "card". It means "whatever this
                # connected account has enabled", which in practice was nine
                # methods including iDEAL, Klarna, Bancontact and Cash App.
                # Several of those redirect the payer off-page, so Stripe
                # refuses to confirm the SetupIntent at all without a
                # return_url — a hard 400 that made saving a card impossible.
                #
                # Restricting the type is the right fix rather than supplying a
                # return_url, because `usage=off_session` above is a promise we
                # have to keep: this card is charged later with nobody present.
                # Redirect-based methods cannot honour that. Accepting one here
                # would save something that looks like a card on file and then
                # fail at the moment of charging, which is the worst possible
                # time to discover it.
                "payment_method_types[0]": "card",
                # No metadata: a SetupIntent is single-use scaffolding and its
                # customer already carries the client id. Repeating it would
                # hand Stripe the same identifier twice for nothing.
            },
            # Deliberately not idempotency-keyed: SetupIntents are single-use,
            # so every "add a card" click should get a fresh one.
        )
        return str(intent["client_secret"])

    def read_card_setup(self, credentials: PaymentCredentials, setup_id: str) -> CardSetup:
        intent = stripe_request(
            "GET",
            f"/v1/setup_intents/{setup_id}",
            secret_key=credentials.secret_key,
            account_id=credentials.account_id,
        )
        customer = intent.get("customer")
        payment_method = intent.get("payment_method")
        succeeded = intent.get("status") == "succeeded" and payment_method
        return CardSetup(
            customer_id=str(customer) if customer else None,
            payment_method_id=str(payment_method) if succeeded else None,
        )

    def read_card(self, credentials: PaymentCredentials, payment_method_id: str) -> CardDetails:
        method = stripe_request(
            "GET",
            f"/v1/payment_methods/{payment_method_id}",
            secret_key=credentials.secret_key,
            account_id=credentials.account_id,
        )
        card = method.get("card") or {}
        return CardDetails(
            brand=card.get("brand"),
            last4=card.get("last4"),
            exp_month=card.get("exp_month"),
            exp_year=card.get("exp_year"),
        )

    # --- Charges ------------------------------------------------------------

    def create_charge(self, credentials: PaymentCredentials, charge: ChargeRequest) -> str:
        data: dict[str, Any] = {
            "amount": charge.amount_cents,
            "currency": charge.currency,
            "customer": charge.customer_id,
            "payment_method": charge.payment_method_id,
            # No off_session here. It says "nobody is at the keyboard for this
            # attempt", which is only meaningful where the attempt happens — and
            # Stripe rejects the create outright for naming it without
            # confirm=true (a 400, which becomes a 502). It goes on the confirm
            # instead; splitting create from confirm is what buys the caller a
            # committed intent id between the two.
            # Cards only, as on the SetupIntent above: without it the account's
            # payment-method configuration decides, and a redirect-based method
            # cannot be charged with nobody at the keyboard. This intent already
            # names a specific payment_method, so the account configuration
            # does not bite today — it is pinned so that enabling a new method
            # in the Stripe dashboard cannot quietly change what this charge
            # path will accept.
            "payment_method_types[0]": "card",
        }
        # Stripe copies PaymentIntent metadata onto the charge it creates, so
        # every event type the webhook handles carries these back.
        data.update({f"metadata[{key}]": value for key, value in charge.metadata.items()})
        if charge.application_fee_cents:
            data["application_fee_amount"] = charge.application_fee_cents

        _, body = payment_intent_request(
            "/v1/payment_intents",
            secret_key=credentials.secret_key,
            account_id=credentials.account_id,
            data=data,
            idempotency_key=charge.idempotency_key,
        )
        # A bare create cannot be declined — no charge is attempted — so
        # anything other than success was already raised as a 502.
        return str(body.get("id") or "")

    def confirm_charge(
        self, credentials: PaymentCredentials, payment_id: str, *, idempotency_key: str
    ) -> ChargeAttempt:
        # off_session belongs on this call: the client is not present to answer
        # a challenge, and telling Stripe so is what lets it fall back to the
        # mandate the SetupIntent already collected instead of asking for one.
        accepted, body = payment_intent_request(
            f"/v1/payment_intents/{payment_id}/confirm",
            secret_key=credentials.secret_key,
            account_id=credentials.account_id,
            data={"off_session": "true"},
            idempotency_key=idempotency_key,
        )
        if accepted:
            intent = body
            detail = None
        else:
            # The decline envelope. The PaymentIntent still exists, under the
            # id the caller recorded before confirming.
            error = body.get("error") or {}
            intent = error.get("payment_intent") or {}
            detail = error.get("decline_code") or error.get("code")

        intent_status = intent.get("status")
        if accepted and intent_status == "succeeded":
            return ChargeAttempt(succeeded=True, detail=None)
        # Fall back to the intent's own status when Stripe gave no code — an
        # off-session card that wants a challenge comes back
        # ``requires_action`` with nothing else.
        return ChargeAttempt(succeeded=False, detail=detail or intent_status)

    def read_charge(self, credentials: PaymentCredentials, payment_id: str) -> LedgerUpdate | None:
        # Expanded as the webhook endpoint expands it, so the fee comes back too.
        intent = stripe_request(
            "GET",
            f"/v1/payment_intents/{payment_id}?expand[]=latest_charge.balance_transaction",
            secret_key=credentials.secret_key,
            account_id=credentials.account_id,
        )
        intent_status = intent.get("status")
        # The one card state still in flight; its event (or the next sweep) settles it.
        if intent_status == "processing":
            return None
        if intent_status == "succeeded":
            fee_cents, net_cents = extract_balance_transaction("payment_intent.succeeded", intent)
            return LedgerUpdate(payment_id, "succeeded", None, fee_cents, net_cents, None)
        # Anything else never charged the card. The detail falls back to the
        # intent's own status, as confirm_charge's does.
        _, detail, _ = extract_charge_fields("payment_intent.payment_failed", intent)
        return LedgerUpdate(payment_id, "failed", detail or intent_status, None, None, None)

    # --- Webhook events -----------------------------------------------------

    def verify_event(self, body: bytes, headers: Mapping[str, str], settings: Settings) -> bool:
        return verify_signature(body, headers.get("stripe-signature") or "", settings)

    def read_event(self, payload: dict[str, Any]) -> PaymentEvent:
        event_type = str(payload.get("type") or "")
        data = payload.get("data")
        obj = data.get("object") if isinstance(data, dict) else None
        return PaymentEvent(
            event_id=str(payload.get("id") or ""),
            event_type=event_type,
            kind=_EVENT_KINDS.get(event_type),
            created=payload.get("created"),
            body=payload if isinstance(obj, dict) else None,
        )

    def ledger_update(self, event: PaymentEvent) -> LedgerUpdate:
        obj = _body(event)["data"]["object"]
        new_status, status_detail, payment_intent_id = extract_charge_fields(event.event_type, obj)
        fee_cents, net_cents = extract_balance_transaction(event.event_type, obj)
        return LedgerUpdate(
            payment_id=payment_intent_id,
            new_status=new_status,
            status_detail=status_detail,
            fee_cents=fee_cents,
            net_cents=net_cents,
            refunded_cents=extract_refunded_cents(event.event_type, obj),
        )

    def event_metadata(self, event: PaymentEvent, settings: Settings) -> dict[str, Any]:
        payload = _body(event)
        obj = payload["data"]["object"]
        if event.event_type not in DISPUTE_EVENTS:
            return event_metadata(event.event_type, obj)
        # A Dispute never carries our metadata (the bank raised it, not this
        # application), so it is read off the disputed PaymentIntent.
        payment_intent_id = self.ledger_update(event).payment_id
        if not payment_intent_id:
            return {}
        account = payload.get("account")
        return fetch_payment_intent_metadata(
            payment_intent_id, account if isinstance(account, str) else None, settings
        )

    def return_platform_fee(self, event: PaymentEvent, settings: Settings) -> int:
        return refund_application_fee(event.event_type, _body(event)["data"]["object"], settings)

    def dispute_details(self, event: PaymentEvent) -> DisputeDetails:
        dispute = _body(event)["data"]["object"]
        amount = dispute.get("amount")
        currency = dispute.get("currency")
        reason = dispute.get("reason")
        evidence = dispute.get("evidence_details")
        due_by = evidence.get("due_by") if isinstance(evidence, dict) else None
        outcome = dispute.get("status") if event.kind is PaymentEventKind.DISPUTE_CLOSED else None
        return DisputeDetails(
            dispute_id=str(dispute.get("id") or ""),
            amount_cents=amount if isinstance(amount, int) else None,
            currency=currency if isinstance(currency, str) else None,
            reason=reason if isinstance(reason, str) else None,
            evidence_due_by=(
                datetime.fromtimestamp(due_by, tz=UTC) if isinstance(due_by, int) else None
            ),
            outcome=outcome if isinstance(outcome, str) and outcome else None,
        )
