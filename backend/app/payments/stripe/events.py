# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Reading Stripe's webhook events: the signature, and what each event says.

Only the Stripe adapter knows these shapes; :class:`.StripeProcessor` is how
the rest of the engine reaches them.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status

from .client import stripe_request

if TYPE_CHECKING:
    from ...settings import Settings

logger = logging.getLogger(__name__)


#: How far out of date a signature timestamp may be. Stripe's own libraries
#: default to five minutes; beyond that a delivery is a replay, not a retry.
SIGNATURE_TOLERANCE_SECONDS = 300

#: The two dispute lifecycle events this receiver acts on. A Dispute is raised
#: by the cardholder's bank, never by a call this application makes, so Stripe
#: never copies our metadata onto it the way it does for a Charge — see
#: :func:`event_metadata`.
DISPUTE_EVENTS = frozenset({"charge.dispute.created", "charge.dispute.closed"})


# ---------------------------------------------------------------------------
# Signature verification
# ---------------------------------------------------------------------------


def _parse_signature_header(header: str) -> tuple[int | None, list[str]]:
    """Split ``t=…,v1=…,v1=…`` into ``(timestamp, [signatures])``.

    Returns ``(None, [])`` for anything unparseable, which the caller treats as
    an unverified request.
    """
    timestamp: int | None = None
    signatures: list[str] = []
    for part in header.split(","):
        key, _, value = part.strip().partition("=")
        if key == "t":
            try:
                timestamp = int(value)
            except ValueError:
                return None, []
        elif key == "v1":
            signatures.append(value)
    return timestamp, signatures


def _candidate_secrets(settings: Settings) -> list[str]:
    """The current and previous signing secrets, whichever are configured.

    Empty when neither is set, which rejects every request — the right failure
    mode for a deployment that has not configured the endpoint.
    """
    secrets = [
        settings.stripe_patient_billing_webhook_secret.get_secret_value(),
        settings.stripe_patient_billing_webhook_secret_previous.get_secret_value(),
    ]
    return [secret for secret in secrets if secret]


def verify_signature(
    payload: bytes,
    header: str,
    settings: Settings,
    *,
    now: float | None = None,
) -> bool:
    """Constant-time check of Stripe's ``Stripe-Signature`` over the raw body.

    The signed payload is ``"{t}.{raw_body}"`` under HMAC-SHA256. A plain
    ``==`` here would be a timing side-channel, so the comparison goes through
    :func:`hmac.compare_digest`.

    Every ``v1`` scheme in the header is checked against every configured
    secret, so a rotation window never drops a delivery. Returns ``False`` on a
    missing or malformed header, an out-of-tolerance timestamp, no configured
    secret, or no match.
    """
    if not header:
        return False

    timestamp, signatures = _parse_signature_header(header)
    if timestamp is None or not signatures:
        return False

    current = time.time() if now is None else now
    if abs(current - timestamp) > SIGNATURE_TOLERANCE_SECONDS:
        return False

    secrets = _candidate_secrets(settings)
    if not secrets:
        return False

    signed_payload = str(timestamp).encode() + b"." + payload
    for secret in secrets:
        expected = hmac.new(secret.encode(), signed_payload, hashlib.sha256).hexdigest()
        for candidate in signatures:
            if hmac.compare_digest(expected, candidate):
                return True
    return False


# ---------------------------------------------------------------------------
# Reading the event
# ---------------------------------------------------------------------------


def _dispute_payment_intent_id(obj: dict[str, Any]) -> str:
    """The PaymentIntent a Dispute event points at, or ``""`` if it has none.

    Events always deliver the Dispute unexpanded, and ``payment_intent`` is set
    on it whenever the disputed charge went through one, as every charge this
    application creates does.
    """
    payment_intent = obj.get("payment_intent")
    return payment_intent if isinstance(payment_intent, str) else ""


def extract_charge_fields(event_type: str, obj: dict[str, Any]) -> tuple[str, str | None, str]:
    """Return ``(new_status, status_detail, payment_intent_id)`` for an event.

    ``payment_intent.*`` events carry the PaymentIntent itself; a
    ``charge.refunded`` event carries a Charge, whose ``payment_intent`` field
    points back at the object the ledger row is keyed on. ``charge.dispute.*``
    events carry a Dispute, whose own ``payment_intent`` field does the same.
    """
    if event_type == "charge.dispute.created":
        # Contested, not returned — see the ``disputed`` status's docstring in
        # ``app.db.models``. ``reason`` is the cardholder's bank's own
        # classification (``fraudulent``, ``duplicate``, ...).
        reason = obj.get("reason")
        return "disputed", (str(reason) if reason else None), _dispute_payment_intent_id(obj)

    if event_type == "charge.dispute.closed":
        # ``status`` is the dispute's terminal state: ``lost`` is the only one
        # that moves money. Everything else — ``won``, or an inquiry
        # (``warning_closed``) that never became a real chargeback — leaves the
        # original payment standing.
        outcome = str(obj.get("status") or "")
        new_status = "dispute_lost" if outcome == "lost" else "succeeded"
        return new_status, (outcome or None), _dispute_payment_intent_id(obj)

    if event_type == "charge.refunded":
        # Partial and full refunds both land here; ``refunded`` is Stripe's own "all of it".
        # With no amount on the event there is nothing to keep, so it reads as all of it.
        part = extract_refunded_cents(event_type, obj) is not None and obj.get("refunded") is False
        new_status = "part_refunded" if part else "refunded"
        return new_status, None, str(obj.get("payment_intent") or "")

    if event_type == "payment_intent.succeeded":
        return "succeeded", None, str(obj.get("id") or "")

    error = obj.get("last_payment_error") or {}
    detail = error.get("decline_code") or error.get("code")
    return "failed", (str(detail) if detail else None), str(obj.get("id") or "")


def extract_refunded_cents(event_type: str, obj: dict[str, Any]) -> int | None:
    """The Charge's cumulative ``amount_refunded`` on a refund event, else ``None``."""
    refunded = obj.get("amount_refunded")
    if event_type != "charge.refunded" or not isinstance(refunded, int):
        return None
    return refunded


def event_metadata(event_type: str, obj: dict[str, Any]) -> dict[str, Any]:
    """Our metadata as the event carries it, or ``{}``.

    ``payment_intent.*`` and ``charge.refunded`` carry it on ``data.object``:
    Stripe copies a PaymentIntent's metadata onto every Charge it creates. A
    Dispute never has ours, and events deliver objects unexpanded, so its
    ``charge`` is a bare id; see :func:`fetch_payment_intent_metadata`.
    """
    if event_type in DISPUTE_EVENTS:
        return {}
    metadata = obj.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def fetch_payment_intent_metadata(
    payment_intent_id: str, account_id: str | None, settings: Settings
) -> dict[str, Any]:
    """Read our metadata off the PaymentIntent itself, for a dispute event.

    ``account_id`` is the event's ``account``, present when the charge was made
    on a connected account. Raises ``HTTPException(503)`` when the processor
    cannot answer, so the event stays unrecorded and is redelivered.
    """
    try:
        intent = stripe_request(
            "GET",
            f"/v1/payment_intents/{payment_intent_id}",
            secret_key=settings.stripe_secret_key.get_secret_value(),
            account_id=account_id,
        )
    except HTTPException:
        logger.warning("payment_intent_lookup_failed payment_intent=%s", payment_intent_id)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "could not look up the charge; please retry"
        ) from None
    metadata = intent.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def extract_balance_transaction(
    event_type: str, obj: dict[str, Any]
) -> tuple[int | None, int | None]:
    """Return ``(fee_cents, net_cents)`` from the charge's balance transaction.

    Stripe only inlines a balance transaction when the webhook endpoint is
    configured to expand it: ``data.object.latest_charge.balance_transaction``
    for a ``payment_intent.succeeded`` event, ``data.object.balance_transaction``
    for a ``charge.refunded`` one (its ``data.object`` already is the Charge).
    Absent that configuration — or when the payment method settles its balance
    transaction after the charge succeeds, as some legitimately do — both come
    back ``None``, which the caller must leave the existing column alone for
    rather than treat as zero.
    """
    charge: Any = obj
    if event_type == "payment_intent.succeeded":
        charge = obj.get("latest_charge")
    if not isinstance(charge, dict):
        return None, None

    balance_transaction = charge.get("balance_transaction")
    if not isinstance(balance_transaction, dict):
        return None, None

    fee = balance_transaction.get("fee")
    net = balance_transaction.get("net")
    fee_cents = fee if isinstance(fee, int) else None
    net_cents = net if isinstance(net, int) else None
    return fee_cents, net_cents
