# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Authorize.Net as a :class:`~app.payments.processor.PaymentProcessor`.

A client is a customer profile and a saved card a payment profile, named here
``"<customerProfileId>/<customerPaymentProfileId>"``. The browser collects the
card in the gateway's hosted form and hands back a one-time token. A charge has
no unconfirmed state at the gateway: :meth:`create_charge` only mints the
reference the ledger row is keyed on (sent as the order's invoice number), and
:meth:`confirm_charge` is the one call that moves money.
"""

from __future__ import annotations

import hashlib
import logging
import re
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status

from ...settings import get_settings
from ..processor import (
    CardDetails,
    CardSetup,
    ChargeAttempt,
    LedgerUpdate,
    PaymentEvent,
    PaymentEventKind,
)
from ..reconcile import METADATA_CHARGE_ID, METADATA_PRACTICE_ID, METADATA_USER_ID
from .client import anet_request, api_error, error_code, error_text
from .events import (
    AUTHCAPTURE,
    EVENT_ID_PREFIX,
    EVENT_KINDS,
    HELD_FOR_REVIEW,
    REFUND,
    VOID,
    decline_token,
    invoice_number,
    user_fields,
    verify_signature,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ...settings import Settings
    from ..processor import ChargeRequest, DisputeDetails
    from ..provider import PaymentCredentials

logger = logging.getLogger(__name__)

SANDBOX_ACCEPT_JS = "https://jstest.authorize.net/v3/AcceptUI.js"
PRODUCTION_ACCEPT_JS = "https://js.authorize.net/v3/AcceptUI.js"

_DUPLICATE_RECORD = "E00039"
#: A card the gateway's validation charge declined, or a token it would not take.
_SETUP_DECLINED = frozenset({"E00027", "E00114"})
_DETAILS_DISABLED = "E00011"
_DUPLICATE_TRANSACTION = "11"
#: Seconds within which the gateway refuses a repeat of the same invoice.
_DUPLICATE_WINDOW = "28800"
_DUPLICATE_ID = re.compile(r"ID (\d+)")
_ENGINE_METADATA = (METADATA_CHARGE_ID, METADATA_USER_ID, METADATA_PRACTICE_ID)

#: cardType as the gateway reports it, in the brand tokens the UI renders.
_BRANDS = {
    "Visa": "visa",
    "MasterCard": "mastercard",
    "AmericanExpress": "amex",
    "Discover": "discover",
    "JCB": "jcb",
    "DinersClub": "diners",
}
_SETTLED_OK = frozenset(
    {"authorizedPendingCapture", "capturedPendingSettlement", "settledSuccessfully"}
)
_HELD = frozenset({"FDSPendingReview", "FDSAuthorizedPendingReview"})


def _digest(value: str, length: int) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:length]


def _duplicate_id(response: dict[str, Any]) -> str | None:
    match = _DUPLICATE_ID.search(error_text(response))
    return match.group(1) if match else None


def _amount(cents: int) -> str:
    """Integer cents as the gateway's 2-decimal amount, without a float."""
    return f"{cents // 100}.{cents % 100:02d}"


def _split(payment_method_id: str) -> tuple[str, str]:
    customer_profile_id, _, payment_profile_id = payment_method_id.partition("/")
    return customer_profile_id, payment_profile_id


def _bad_gateway(reason: str) -> HTTPException:
    logger.error("authorizenet_charge_refused reason=%s", reason)
    return HTTPException(status.HTTP_502_BAD_GATEWAY, "The card processor cannot take this charge.")


def _attempt(transaction: Mapping[str, Any]) -> ChargeAttempt:
    """A ``transactionResponse``'s outcome."""
    code = str(transaction.get("responseCode") or "")
    if code == "1":
        return ChargeAttempt(succeeded=True, detail=None)
    if code == "4":
        return ChargeAttempt(succeeded=False, detail=HELD_FOR_REVIEW)
    errors = transaction.get("errors") or []
    first = errors[0] if errors and isinstance(errors[0], dict) else {}
    return ChargeAttempt(succeeded=False, detail=decline_token(first.get("errorCode")))


def _attempt_from_status(transaction_status: str) -> ChargeAttempt:
    """A listed transaction's outcome, read from its status."""
    if transaction_status in _SETTLED_OK:
        return ChargeAttempt(succeeded=True, detail=None)
    if transaction_status in _HELD:
        return ChargeAttempt(succeeded=False, detail=HELD_FOR_REVIEW)
    detail = "generic_decline" if transaction_status == "declined" else "processing_error"
    return ChargeAttempt(succeeded=False, detail=detail)


def _details(credentials: PaymentCredentials, transaction_id: str) -> dict[str, Any]:
    """``getTransactionDetailsRequest``; any failure is a 503 so the delivery is retried."""
    try:
        response = anet_request(
            credentials, "getTransactionDetailsRequest", {"transId": transaction_id}
        )
    except HTTPException:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "could not read the transaction; please retry"
        ) from None
    code = error_code(response)
    if code is not None:
        if code == _DETAILS_DISABLED:
            logger.error("authorizenet_details_disabled code=%s", code)
        else:
            logger.error("authorizenet_api_error code=%s request=getTransactionDetails", code)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "could not read the transaction; please retry"
        )
    transaction = response.get("transaction")
    return transaction if isinstance(transaction, dict) else {}


class AuthorizeNetProcessor:
    """Charges a saved card through a practice's Authorize.Net gateway account."""

    kind = "authorizenet"

    # --- Saved cards --------------------------------------------------------

    def create_customer(
        self, credentials: PaymentCredentials, *, metadata: Mapping[str, str], idempotency_key: str
    ) -> str:
        # The gateway refuses a second profile with the same merchantCustomerId
        # and names the first, so a double click finds the same profile.
        profile = {
            "merchantCustomerId": _digest(idempotency_key, 20),
            "description": " ".join(metadata.values())[:255],
        }
        response = anet_request(credentials, "createCustomerProfileRequest", {"profile": profile})
        code = error_code(response)
        if code is None:
            return str(response.get("customerProfileId") or "")
        existing = _duplicate_id(response) if code == _DUPLICATE_RECORD else None
        if existing:
            return existing
        raise api_error(response, "createCustomerProfile")

    def start_card_setup(
        self,
        credentials: PaymentCredentials,  # noqa: ARG002
        *,
        customer_id: str,
    ) -> str:
        # Nothing to create: the hosted form needs only public keys, and the
        # token it returns is turned into a saved card in read_card_setup.
        return customer_id

    def card_form_url(self, credentials: PaymentCredentials) -> str | None:
        override = get_settings().authorizenet_accept_js_url
        return override or (SANDBOX_ACCEPT_JS if credentials.sandbox else PRODUCTION_ACCEPT_JS)

    def read_card_setup(
        self, credentials: PaymentCredentials, setup_id: str, *, customer_id: str
    ) -> CardSetup:
        # setup_id is the hosted form's one-time token. It is never logged.
        body = {
            "customerProfileId": customer_id,
            "paymentProfile": {
                "payment": {
                    "opaqueData": {
                        "dataDescriptor": "COMMON.ACCEPT.INAPP.PAYMENT",
                        "dataValue": setup_id,
                    }
                },
                "defaultPaymentProfile": True,
            },
            "validationMode": "testMode" if credentials.sandbox else "liveMode",
        }
        response = anet_request(credentials, "createCustomerPaymentProfileRequest", body)
        code = error_code(response)
        profile_id = response.get("customerPaymentProfileId")
        if code == _DUPLICATE_RECORD:
            profile_id = profile_id or _duplicate_id(response)
        elif code in _SETUP_DECLINED:
            logger.info("authorizenet_card_setup_declined code=%s", code)
            return CardSetup(customer_id=customer_id, payment_method_id=None)
        elif code is not None:
            raise api_error(response, "createCustomerPaymentProfile")
        if not profile_id:
            raise api_error(response, "createCustomerPaymentProfile")
        owner = str(response.get("customerProfileId") or customer_id)
        return CardSetup(customer_id=owner, payment_method_id=f"{owner}/{profile_id}")

    def read_card(self, credentials: PaymentCredentials, payment_method_id: str) -> CardDetails:
        customer_profile_id, payment_profile_id = _split(payment_method_id)
        body = {
            "customerProfileId": customer_profile_id,
            "customerPaymentProfileId": payment_profile_id,
            "unmaskExpirationDate": True,
        }
        response = anet_request(credentials, "getCustomerPaymentProfileRequest", body)
        if error_code(response) is not None:
            raise api_error(response, "getCustomerPaymentProfile")
        card = ((response.get("paymentProfile") or {}).get("payment") or {}).get("creditCard") or {}
        number = str(card.get("cardNumber") or "")
        year, _, month = str(card.get("expirationDate") or "").partition("-")
        return CardDetails(
            brand=_BRANDS.get(str(card.get("cardType") or "")),
            last4=number[-4:] if len(number) >= 4 else None,  # noqa: PLR2004
            exp_month=int(month) if month.isdigit() else None,
            exp_year=int(year) if year.isdigit() else None,
        )

    # --- Charges ------------------------------------------------------------

    def create_charge(
        self,
        credentials: PaymentCredentials,  # noqa: ARG002
        charge: ChargeRequest,
    ) -> str:
        # The gateway splits no fee and settles an account in one currency.
        if charge.application_fee_cents > 0:
            raise _bad_gateway("application_fee")
        if charge.currency.lower() != "usd":
            raise _bad_gateway("currency")
        # The ledger's key and the invoice number every later event carries
        # (the gateway allows 20 characters).
        return "pb" + _digest(charge.idempotency_key, 18)

    def confirm_charge(
        self,
        credentials: PaymentCredentials,
        payment_id: str,
        charge: ChargeRequest,
        *,
        idempotency_key: str,  # noqa: ARG002 — the invoice number does this job
    ) -> ChargeAttempt:
        customer_profile_id, payment_profile_id = _split(charge.payment_method_id)
        transaction = {
            "transactionType": "authCaptureTransaction",
            "amount": _amount(charge.amount_cents),
            "profile": {
                "customerProfileId": customer_profile_id,
                "paymentProfile": {"paymentProfileId": payment_profile_id},
            },
            "order": {"invoiceNumber": payment_id},
            "transactionSettings": {
                "setting": [{"settingName": "duplicateWindow", "settingValue": _DUPLICATE_WINDOW}]
            },
            "userFields": {
                "userField": [
                    {"name": name, "value": value} for name, value in charge.metadata.items()
                ]
            },
        }
        response = anet_request(
            credentials, "createTransactionRequest", {"transactionRequest": transaction}
        )
        result = response.get("transactionResponse")
        if not isinstance(result, dict) or not result.get("responseCode"):
            raise api_error(response, "createTransaction")
        errors = result.get("errors") or []
        if any(
            isinstance(e, dict) and e.get("errorCode") == _DUPLICATE_TRANSACTION for e in errors
        ):
            # This invoice was already sent: answer with what happened to it.
            return self._earlier_attempt(credentials, payment_id, charge)
        return _attempt(result)

    def _earlier_attempt(
        self, credentials: PaymentCredentials, payment_id: str, charge: ChargeRequest
    ) -> ChargeAttempt:
        customer_profile_id, payment_profile_id = _split(charge.payment_method_id)
        body = {
            "customerProfileId": customer_profile_id,
            "customerPaymentProfileId": payment_profile_id,
            "sorting": {"orderBy": "submitTimeUTC", "orderDescending": True},
            "paging": {"limit": 100, "offset": 1},
        }
        response = anet_request(credentials, "getTransactionListForCustomerRequest", body)
        if error_code(response) is not None:
            raise api_error(response, "getTransactionListForCustomer")
        listed = (response.get("transactions") or {}).get("transaction") or []
        for transaction in listed if isinstance(listed, list) else [listed]:
            if isinstance(transaction, dict) and transaction.get("invoiceNumber") == payment_id:
                return _attempt_from_status(str(transaction.get("transactionStatus") or ""))
        logger.error("authorizenet_duplicate_not_found payment=%s", payment_id)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            "The card processor's answer was unclear; the charge was not recorded.",
        )

    # --- Webhook events -----------------------------------------------------

    def verify_event(
        self,
        body: bytes,
        headers: Mapping[str, str],
        settings: Settings,  # noqa: ARG002 — the key is the practice's
        *,
        credentials: PaymentCredentials | None = None,
    ) -> bool:
        return verify_signature(body, headers, credentials)

    def read_event(self, payload: dict[str, Any]) -> PaymentEvent:
        event_type = str(payload.get("eventType") or "")
        notification = payload.get("payload")
        notification = notification if isinstance(notification, dict) else {}
        kind = EVENT_KINDS.get(event_type)
        if event_type == AUTHCAPTURE:
            succeeded = str(notification.get("responseCode")) == "1"
            kind = PaymentEventKind.SUCCEEDED if succeeded else PaymentEventKind.FAILED
        notification_id = str(payload.get("notificationId") or "")
        return PaymentEvent(
            event_id=f"{EVENT_ID_PREFIX}{notification_id}" if notification_id else "",
            event_type=event_type,
            kind=kind,
            created=payload.get("eventDate"),
            body={"notification": notification} if notification.get("id") else None,
        )

    def load_event(
        self, event: PaymentEvent, credentials: PaymentCredentials | None
    ) -> PaymentEvent:
        if event.body is None or credentials is None:
            return event
        notification = event.body["notification"]
        transaction = _details(credentials, str(notification["id"]))
        if event.event_type == REFUND and transaction.get("refTransId"):
            # A refund is its own transaction; the charge is the one it refers to.
            transaction = _details(credentials, str(transaction["refTransId"]))
        return PaymentEvent(
            event_id=event.event_id,
            event_type=event.event_type,
            kind=event.kind,
            created=event.created,
            body={"notification": notification, "transaction": transaction},
        )

    def ledger_update(self, event: PaymentEvent) -> LedgerUpdate:
        transaction = (event.body or {}).get("transaction") or {}
        notification = (event.body or {}).get("notification") or {}
        detail: str | None = None
        if event.kind is PaymentEventKind.SUCCEEDED:
            new_status = "succeeded"
        elif event.kind is PaymentEventKind.REFUNDED:
            new_status = "refunded"
            detail = "voided" if event.event_type == VOID else None
        else:
            new_status = "failed"
            held = str(notification.get("responseCode")) == "4"
            detail = (
                HELD_FOR_REVIEW if held else decline_token(transaction.get("responseReasonCode"))
            )
        return LedgerUpdate(
            payment_id=invoice_number(transaction),
            new_status=new_status,
            status_detail=detail,
            # The gateway does not report processing fees: unknown, never zero.
            fee_cents=None,
            net_cents=None,
        )

    def event_metadata(
        self,
        event: PaymentEvent,
        settings: Settings,  # noqa: ARG002
    ) -> dict[str, Any]:
        fields = user_fields((event.body or {}).get("transaction") or {})
        return {name: fields[name] for name in _ENGINE_METADATA if fields.get(name)}

    def return_platform_fee(
        self,
        event: PaymentEvent,  # noqa: ARG002
        settings: Settings,  # noqa: ARG002
    ) -> int:
        return 0  # create_charge refuses a fee, so there is never one to return.

    def dispute_details(self, event: PaymentEvent) -> DisputeDetails:
        raise ValueError(f"the gateway reports no disputes ({event.event_type})")
