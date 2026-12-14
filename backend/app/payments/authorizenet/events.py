# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Authorize.Net webhook deliveries: the signature, the event types, the transaction they name.

A delivery is a thin notification (a transaction id and an event type), signed
with the gateway account's Signature Key: ``X-ANET-Signature: sha512=<HEX>``,
an HMAC-SHA512 of the raw body. The truth about the transaction is read back
with ``getTransactionDetailsRequest``.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import TYPE_CHECKING, Any

from ..processor import PaymentEventKind

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ..provider import PaymentCredentials

SIGNATURE_HEADER = "x-anet-signature"
_SIGNATURE_PREFIX = "sha512="

#: Namespaces a notification id in ``processed_payment_events``.
EVENT_ID_PREFIX = "authorizenet:"

AUTHCAPTURE = "net.authorize.payment.authcapture.created"
REFUND = "net.authorize.payment.refund.created"
VOID = "net.authorize.payment.void.created"
FRAUD_APPROVED = "net.authorize.payment.fraud.approved"
FRAUD_DECLINED = "net.authorize.payment.fraud.declined"

#: The event types this engine acts on. ``authcapture`` is succeeded or
#: failed by the delivery's response code, so it is decided in ``read_event``.
EVENT_KINDS: dict[str, PaymentEventKind] = {
    REFUND: PaymentEventKind.REFUNDED,
    VOID: PaymentEventKind.REFUNDED,
    FRAUD_APPROVED: PaymentEventKind.SUCCEEDED,
    FRAUD_DECLINED: PaymentEventKind.FAILED,
}

#: What a declined transaction's reason code reads as, in the decline tokens
#: the UI already renders for every processor.
DECLINE_TOKENS: dict[str, str] = {
    "2": "generic_decline",
    "3": "generic_decline",
    "4": "generic_decline",
    "6": "incorrect_number",
    "37": "incorrect_number",
    "8": "expired_card",
    "27": "incorrect_zip",
    "44": "incorrect_cvc",
    "45": "incorrect_cvc",
    "65": "incorrect_cvc",
}
HELD_FOR_REVIEW = "held_for_review"


def decline_token(reason_code: object) -> str:
    return DECLINE_TOKENS.get(str(reason_code or ""), "processing_error")


def verify_signature(
    body: bytes, headers: Mapping[str, str], credentials: PaymentCredentials | None
) -> bool:
    """Is the delivery signed with the practice's current or previous Signature Key?"""
    if credentials is None:
        return False
    header = (headers.get(SIGNATURE_HEADER) or "").strip()
    if not header.lower().startswith(_SIGNATURE_PREFIX):
        return False
    claimed = header[len(_SIGNATURE_PREFIX) :].upper().encode()
    keys = (credentials.webhook_signing_key, credentials.webhook_signing_key_previous)
    matched = False
    for key in keys:
        if not key:
            continue
        expected = hmac.new(key.encode(), body, hashlib.sha512).hexdigest().upper().encode()
        matched |= hmac.compare_digest(expected, claimed)
    return matched


def user_fields(transaction: Mapping[str, Any]) -> dict[str, str]:
    """A transaction's ``userFields`` as a plain dict."""
    fields = (transaction.get("userFields") or {}).get("userField") or []
    if isinstance(fields, dict):  # one field comes back as an object, not a list
        fields = [fields]
    return {
        str(field["name"]): str(field.get("value") or "")
        for field in fields
        if isinstance(field, dict) and field.get("name")
    }


def invoice_number(transaction: Mapping[str, Any]) -> str:
    return str((transaction.get("order") or {}).get("invoiceNumber") or "")
