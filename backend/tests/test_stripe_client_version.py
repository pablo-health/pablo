# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Every Stripe call names the API version the payment routes are built against."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from app.payments.stripe import client as stripe_api

_SECRET_KEY = "sk_test_x"


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, str]]:
    calls: list[dict[str, str]] = []

    def _fake_request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        calls.append(kwargs["headers"])
        return httpx.Response(
            200, content=json.dumps({"id": "x"}).encode(), request=httpx.Request(method, url)
        )

    monkeypatch.setattr(stripe_api.httpx, "request", _fake_request)
    return calls


def test_pinned_version_is_dahlia() -> None:
    assert stripe_api.STRIPE_API_VERSION == "2026-03-25.dahlia"


@pytest.mark.parametrize(
    ("account_id", "idempotency_key"),
    [(None, None), ("acct_x", None), (None, "key-1"), ("acct_x", "key-1")],
)
def test_stripe_request_sends_the_version(
    seen: list[dict[str, str]], account_id: str | None, idempotency_key: str | None
) -> None:
    stripe_api.stripe_request(
        "POST",
        "/v1/setup_intents",
        secret_key=_SECRET_KEY,
        account_id=account_id,
        idempotency_key=idempotency_key,
    )

    assert seen[0]["Stripe-Version"] == "2026-03-25.dahlia"
    assert seen[0].get("Stripe-Account") == account_id
    assert seen[0].get("Idempotency-Key") == idempotency_key


def test_payment_intent_request_sends_the_version(seen: list[dict[str, str]]) -> None:
    stripe_api.payment_intent_request(
        "/v1/payment_intents",
        secret_key=_SECRET_KEY,
        account_id="acct_x",
        data={"amount": "100"},
        idempotency_key="key-2",
    )

    assert seen[0] == {
        "Stripe-Version": "2026-03-25.dahlia",
        "Stripe-Account": "acct_x",
        "Idempotency-Key": "key-2",
    }
