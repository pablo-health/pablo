#!/usr/bin/env python3
# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.
"""Capture the Authorize.Net adapter's test fixtures from a SANDBOX gateway account.

    AUTHORIZENET_API_LOGIN_ID=... AUTHORIZENET_TRANSACTION_KEY=... \\
        python3 scripts/capture_authorizenet_fixtures.py api [--refund-of <settled transId>]
    AUTHORIZENET_SIGNATURE_KEY=... \\
        python3 scripts/capture_authorizenet_fixtures.py serve [--port 8765]

``api`` records each request and the gateway's raw response bytes (byte-order
mark kept) under ``backend/tests/fixtures/authorizenet/``, with the login id
and transaction key replaced by placeholders. Sandbox test cards only. A
refund needs a settled transaction, so it is captured on a later day with
``--refund-of``. ``serve`` records webhook deliveries (raw body and
``X-ANET-Signature``) sent to it through a temporary tunnel, and checks each
signature against the key both ways, so the captured test settles which one the
gateway uses. It refuses any gateway but the sandbox.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import sys
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

SANDBOX = "https://apitest.authorize.net/xml/v1/request.api"
OUT = Path(__file__).resolve().parent.parent / "backend/tests/fixtures/authorizenet"
VISA = {"cardNumber": "4111111111111111", "expirationDate": "2035-12", "cardCode": "900"}
DECLINE_ZIP = "46282"  # the sandbox declines a charge billed to this ZIP


def _api_url() -> str:
    url = os.environ.get("AUTHORIZENET_CAPTURE_URL", SANDBOX)
    if url != SANDBOX:
        sys.exit(f"refusing {url}: fixtures are captured from the sandbox only ({SANDBOX})")
    return url


class Capture:
    def __init__(self, login_id: str, transaction_key: str) -> None:
        self.login_id = login_id
        self.transaction_key = transaction_key
        self.url = _api_url()
        OUT.mkdir(parents=True, exist_ok=True)

    def call(
        self, fixture: str | None, request_name: str, body: dict[str, Any], *, key: str = ""
    ) -> dict[str, Any]:
        auth = {"name": self.login_id, "transactionKey": key or self.transaction_key}
        sent = json.dumps({request_name: {"merchantAuthentication": auth, **body}}).encode()
        request = urllib.request.Request(  # noqa: S310 — the sandbox URL, checked above
            self.url, data=sent, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            raw = response.read()
        if fixture:
            scrubbed = sent.replace(self.login_id.encode(), b"API_LOGIN_ID")
            scrubbed = scrubbed.replace((key or self.transaction_key).encode(), b"TRANSACTION_KEY")
            (OUT / f"{fixture}.request.json").write_bytes(scrubbed)
            (OUT / f"{fixture}.response.bin").write_bytes(raw)
            print(f"captured {fixture}")
        parsed: dict[str, Any] = json.loads(raw.decode("utf-8-sig"))
        return parsed

    def token(self, card: dict[str, str]) -> str:
        """A one-time card token, as the hosted form would hand the browser."""
        body = {
            "refId": secrets.token_hex(4),
            "data": {
                "type": "TOKEN",
                "id": secrets.token_hex(8),
                "token": card,
            },
        }
        reply = self.call(None, "securePaymentContainerRequest", body)
        return str(reply["opaqueData"]["dataValue"])

    def payment_profile(
        self, fixture: str | None, customer: str, card: dict[str, str], **extra: Any
    ) -> dict[str, Any]:
        profile: dict[str, Any] = {}
        if "billTo" in extra:
            profile["billTo"] = extra.pop("billTo")
        opaque = {"dataDescriptor": "COMMON.ACCEPT.INAPP.PAYMENT", "dataValue": self.token(card)}
        profile["payment"] = {"opaqueData": opaque}
        profile["defaultPaymentProfile"] = extra.pop("default", True)
        body = {
            "customerProfileId": customer,
            "paymentProfile": profile,
            "validationMode": extra.pop("mode", "testMode"),
        }
        return self.call(fixture, "createCustomerPaymentProfileRequest", body)

    def charge(self, fixture: str, customer: str, payment: str, invoice: str) -> dict[str, Any]:
        transaction = {
            "transactionType": "authCaptureTransaction",
            "amount": "12.05",
            "profile": {
                "customerProfileId": customer,
                "paymentProfile": {"paymentProfileId": payment},
            },
            "order": {"invoiceNumber": invoice},
            "transactionSettings": {
                "setting": [{"settingName": "duplicateWindow", "settingValue": "28800"}]
            },
            "userFields": {
                "userField": [
                    {"name": "pablo_charge_id", "value": "charge-fixture"},
                    {"name": "pablo_user_id", "value": "user-fixture"},
                    {"name": "pablo_practice_id", "value": "practice-fixture"},
                ]
            },
        }
        return self.call(fixture, "createTransactionRequest", {"transactionRequest": transaction})


def capture_api(capture: Capture, refund_of: str | None) -> None:
    merchant_id = secrets.token_hex(10)
    profile = {"merchantCustomerId": merchant_id, "description": "fixture-client"}
    customer = capture.call("customer_ok", "createCustomerProfileRequest", {"profile": profile})
    customer_id = str(customer["customerProfileId"])
    capture.call("customer_duplicate", "createCustomerProfileRequest", {"profile": profile})

    card = capture.payment_profile("payment_profile_ok", customer_id, VISA)
    payment_id = str(card["customerPaymentProfileId"])
    capture.payment_profile("payment_profile_duplicate", customer_id, VISA)
    declined_card = {**VISA, "cardNumber": "4007000000027"}
    capture.payment_profile(
        "payment_profile_declined",
        customer_id,
        declined_card,
        billTo={"zip": DECLINE_ZIP},
        default=False,
        mode="liveMode",
    )
    capture.call(
        "payment_profile_get",
        "getCustomerPaymentProfileRequest",
        {
            "customerProfileId": customer_id,
            "customerPaymentProfileId": payment_id,
            "unmaskExpirationDate": True,
        },
    )

    invoice = "pb" + secrets.token_hex(9)
    approved = capture.charge("charge_approved", customer_id, payment_id, invoice)
    capture.charge("charge_duplicate", customer_id, payment_id, invoice)
    decline_profile = capture.payment_profile(
        None,
        customer_id,
        {**VISA, "cardNumber": "5424000000000015"},
        billTo={"zip": DECLINE_ZIP},
        default=False,
        mode="none",
    )
    capture.charge(
        "charge_declined",
        customer_id,
        str(decline_profile["customerPaymentProfileId"]),
        "pb" + secrets.token_hex(9),
    )
    capture.call(
        "transaction_list",
        "getTransactionListForCustomerRequest",
        {
            "customerProfileId": customer_id,
            "customerPaymentProfileId": payment_id,
            "sorting": {"orderBy": "submitTimeUTC", "orderDescending": True},
            "paging": {"limit": 100, "offset": 1},
        },
    )
    charge_id = str(approved["transactionResponse"]["transId"])
    capture.call("details_charge", "getTransactionDetailsRequest", {"transId": charge_id})

    to_void = capture.charge("charge_to_void", customer_id, payment_id, "pb" + secrets.token_hex(9))
    void_id = str(to_void["transactionResponse"]["transId"])
    void = {"transactionType": "voidTransaction", "refTransId": void_id}
    capture.call("void", "createTransactionRequest", {"transactionRequest": void})
    capture.call("details_void", "getTransactionDetailsRequest", {"transId": void_id})

    if refund_of:
        refund = {
            "transactionType": "refundTransaction",
            "amount": "12.05",
            "profile": {
                "customerProfileId": customer_id,
                "paymentProfile": {"paymentProfileId": payment_id},
            },
            "refTransId": refund_of,
        }
        reply = capture.call("refund", "createTransactionRequest", {"transactionRequest": refund})
        refund_id = str(reply["transactionResponse"]["transId"])
        capture.call("details_refund", "getTransactionDetailsRequest", {"transId": refund_id})

    capture.call(
        "bad_credentials",
        "getCustomerPaymentProfileRequest",
        {"customerProfileId": customer_id, "customerPaymentProfileId": payment_id},
        key="not-the-transaction-key",
    )


def serve(port: int, signature_key: str) -> None:
    """Record webhook deliveries verbatim until interrupted."""
    OUT.mkdir(parents=True, exist_ok=True)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            header = self.headers.get("X-ANET-Signature") or ""
            event = str(json.loads(body).get("eventType", "unknown")).rsplit(".", 2)[-2]
            stem = f"webhook_{event}_{secrets.token_hex(3)}"
            (OUT / f"{stem}.body.bin").write_bytes(body)
            (OUT / f"{stem}.signature.txt").write_text(header)
            as_text = hmac.new(signature_key.encode(), body, hashlib.sha512).hexdigest()
            as_hex = hmac.new(bytes.fromhex(signature_key), body, hashlib.sha512).hexdigest()
            claimed = header.partition("=")[2].lower()
            print(f"captured {stem}: key as text {as_text == claimed}, as hex {as_hex == claimed}")
            self.send_response(200)
            self.end_headers()

    HTTPServer(("127.0.0.1", port), Handler).serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    api = sub.add_parser("api")
    api.add_argument("--refund-of", help="a settled sandbox transaction id to refund")
    listen = sub.add_parser("serve")
    listen.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.mode == "serve":
        serve(args.port, os.environ["AUTHORIZENET_SIGNATURE_KEY"])
        return
    capture = Capture(
        os.environ["AUTHORIZENET_API_LOGIN_ID"], os.environ["AUTHORIZENET_TRANSACTION_KEY"]
    )
    capture_api(capture, args.refund_of)


if __name__ == "__main__":
    main()
