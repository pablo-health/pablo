# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A stand-in Authorize.Net gateway on ``httpx.MockTransport``, shared by the adapter's tests.

The adapter's own client runs against it, so request serialisation, the
response byte-order mark and the error envelope are all exercised. Responses
follow the shapes in the gateway's API reference; the sandbox captures in
``tests/fixtures/authorizenet/`` are what pin them to the real gateway.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from app.payments.authorizenet import client as anet_client
from app.payments.provider import PaymentCredentials

# Not shaped like real keys: a scanner must not mistake them for leaked ones.
TRANSACTION_KEY = "transaction-key-for-tests"
SIGNATURE_KEY = "signature-key-for-tests"
OLD_SIGNATURE_KEY = "previous-signature-key-for-tests"
CARD_TOKEN = "one-time-card-token-for-tests"

CREDENTIALS = PaymentCredentials(
    secret_key=TRANSACTION_KEY,
    publishable_key="public-client-key",
    processor="authorizenet",
    api_login_id="api-login",
    webhook_signing_key=SIGNATURE_KEY,
    webhook_signing_key_previous=OLD_SIGNATURE_KEY,
    sandbox=True,
)

BOM = b"\xef\xbb\xbf"


def ok(**body: Any) -> dict[str, Any]:
    return {**body, "messages": {"resultCode": "Ok", "message": [{"code": "I00001"}]}}


def error(code: str, text: str = "", **body: Any) -> dict[str, Any]:
    message = {"code": code, "text": text}
    return {**body, "messages": {"resultCode": "Error", "message": [message]}}


def transaction_response(response_code: str, error_code: str | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {"responseCode": response_code, "transId": "60000000001"}
    if error_code is not None:
        result["errors"] = [{"errorCode": error_code, "errorText": "declined"}]
    if response_code == "1":
        return ok(transactionResponse=result)
    return error("E00027", "The transaction was unsuccessful.", transactionResponse=result)


@dataclass
class FakeGateway:
    """Answers each request by its name; records what was sent, raw and parsed."""

    answers: dict[str, list[Any]] = field(default_factory=dict)
    sent: list[tuple[str, bytes, dict[str, Any]]] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)

    def on(self, request_name: str, *answers: Any) -> None:
        """Queue answers for a request; the last one repeats."""
        self.answers[request_name] = list(answers)

    def names(self) -> list[str]:
        return [name for name, _, _ in self.sent]

    def body(self, request_name: str) -> dict[str, Any]:
        return next(parsed for name, _, parsed in reversed(self.sent) if name == request_name)

    def answer_bytes(self, request_name: str) -> bytes:
        request = httpx.Request("POST", "/", content=json.dumps({request_name: {}}).encode())
        return self.handle(request).content

    def handle(self, request: httpx.Request) -> httpx.Response:
        raw = request.content
        [(name, parsed)] = json.loads(raw).items()
        self.sent.append((name, raw, parsed))
        self.urls.append(str(request.url))
        queue = self.answers.get(name)
        if not queue:
            raise AssertionError(f"the fake gateway has no answer for {name}")
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if callable(answer) and not isinstance(answer, type):
            answer = answer(parsed)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(200, content=BOM + json.dumps(answer).encode())


@pytest.fixture(name="gateway")
def gateway_fixture(monkeypatch: pytest.MonkeyPatch) -> FakeGateway:
    gateway = FakeGateway()
    monkeypatch.setattr(
        anet_client,
        "_http_client",
        lambda: httpx.Client(transport=httpx.MockTransport(gateway.handle)),
    )
    return gateway
