# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A refunded charge gives back the matching share of its application fee."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest
from app.payments.stripe import fee_refund
from fastapi import HTTPException, status
from pydantic import SecretStr

from .payment_webhook_fakes import harness_fixture, post  # noqa: F401 — fixture
from .test_payment_webhook import _event, _ours

if TYPE_CHECKING:
    from app.settings import Settings

_FEE = "fee_1"


class _Stripe:
    """Stands in for ``stripe_request``: one application fee, and the refunds made on it."""

    def __init__(self, *, fee_cents: int = 20, already_refunded: int = 0) -> None:
        self.fee = {"id": _FEE, "amount": fee_cents, "amount_refunded": already_refunded}
        self.refunds: list[tuple[int, str | None]] = []
        self.down = False

    def __call__(
        self,
        method: str,
        path: str,
        *,
        secret_key: str,
        data: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        assert secret_key == "sk_platform"
        if self.down:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "unreachable")
        if method == "GET":
            assert path == f"/v1/application_fees/{_FEE}"
            return dict(self.fee)
        assert path == f"/v1/application_fees/{_FEE}/refunds"
        assert data is not None
        self.refunds.append((data["amount"], idempotency_key))
        self.fee["amount_refunded"] += data["amount"]
        return {"id": "fr_1"}


class _Settings:
    stripe_secret_key = SecretStr("sk_platform")


_SETTINGS = cast("Settings", _Settings())


@pytest.fixture
def stripe(monkeypatch: pytest.MonkeyPatch) -> _Stripe:
    fake = _Stripe()
    monkeypatch.setattr(fee_refund, "stripe_request", fake)
    return fake


def _charge(
    *, amount: int = 10_000, refunded: int = 10_000, fee: str | None = _FEE
) -> dict[str, Any]:
    return {"id": "ch_1", "amount": amount, "amount_refunded": refunded, "application_fee": fee}


@pytest.mark.parametrize(
    ("fee", "charge", "refunded", "owed"),
    [
        (20, 10_000, 10_000, 20),
        (20, 10_000, 5_000, 10),
        (20, 10_000, 0, 0),
        (30, 15_000, 7_500, 15),
        (3, 10_000, 5_000, 2),  # 1.5 rounds up
        (3, 10_000, 4_999, 1),
        (20, 10_000, 20_000, 20),  # never more than the whole fee
        (20, 0, 0, 0),
    ],
)
def test_fee_owed_back(fee: int, charge: int, refunded: int, owed: int) -> None:
    assert fee_refund.fee_owed_back(fee, charge, refunded) == owed


def test_a_full_refund_returns_the_whole_fee(stripe: _Stripe) -> None:
    assert fee_refund.refund_application_fee("charge.refunded", _charge(), _SETTINGS) == 20
    assert stripe.refunds == [(20, f"application-fee-refund:{_FEE}:20")]


def test_partial_refunds_return_the_fee_in_step(stripe: _Stripe) -> None:
    fee_refund.refund_application_fee("charge.refunded", _charge(refunded=5_000), _SETTINGS)
    fee_refund.refund_application_fee("charge.refunded", _charge(refunded=10_000), _SETTINGS)
    assert [amount for amount, _ in stripe.refunds] == [10, 10]


def test_a_redelivery_refunds_nothing_more(stripe: _Stripe) -> None:
    fee_refund.refund_application_fee("charge.refunded", _charge(), _SETTINGS)
    assert fee_refund.refund_application_fee("charge.refunded", _charge(), _SETTINGS) == 0
    assert len(stripe.refunds) == 1


def test_a_fee_stripe_already_returned_is_not_returned_twice(stripe: _Stripe) -> None:
    stripe.fee["amount_refunded"] = 20
    assert fee_refund.refund_application_fee("charge.refunded", _charge(), _SETTINGS) == 0
    assert stripe.refunds == []


def test_a_charge_with_no_fee_never_calls_stripe(stripe: _Stripe) -> None:
    stripe.down = True
    assert fee_refund.refund_application_fee("payment_intent.succeeded", _charge(), _SETTINGS) == 0
    assert fee_refund.refund_application_fee("charge.refunded", _charge(fee=None), _SETTINGS) == 0


def test_the_webhook_refunds_the_fee_on_our_refunded_charge(
    harness: dict[str, Any],
    stripe: _Stripe,
) -> None:
    harness["settings"].stripe_secret_key = SecretStr("sk_platform")
    harness["conn"].current_status = "succeeded"
    event = _event("charge.refunded", _ours({**_charge(), "payment_intent": "pi_ours"}))

    assert post(harness, event).status_code == 200
    assert [amount for amount, _ in stripe.refunds] == [20]
    assert "evt_1" in harness["session"].processed_ids


def test_a_fee_refund_that_fails_asks_for_a_redelivery(
    harness: dict[str, Any],
    stripe: _Stripe,
) -> None:
    harness["settings"].stripe_secret_key = SecretStr("sk_platform")
    harness["conn"].current_status = "succeeded"
    stripe.down = True
    event = _event("charge.refunded", _ours({**_charge(), "payment_intent": "pi_ours"}))

    assert post(harness, event).status_code == 503
    assert "evt_1" not in harness["session"].processed_ids


def _deactivate(practice: Any) -> None:
    practice.is_active = False


def _delete(practice: Any) -> None:
    practice.deleted_at = "2026-12-01T00:00:00Z"


@pytest.fixture(params=[_deactivate, _delete], ids=["deactivated", "deleted"])
def gone(request: pytest.FixtureRequest, harness: dict[str, Any]) -> dict[str, Any]:
    """The harness, its practice deactivated or deleted, with the platform key set."""
    request.param(harness["session"]._practice)
    harness["settings"].stripe_secret_key = SecretStr("sk_platform")
    return harness


def test_a_refund_after_the_practice_is_gone_still_returns_the_fee(
    gone: dict[str, Any], stripe: _Stripe
) -> None:
    event = _event("charge.refunded", _ours({**_charge(), "payment_intent": "pi_ours"}))

    assert post(gone, event).status_code == 200
    assert stripe.refunds == [(20, f"application-fee-refund:{_FEE}:20")]
    assert gone["conn"].statements == []
    assert "evt_1" in gone["session"].processed_ids


def test_a_refund_with_no_fee_after_the_practice_is_gone_is_recorded(
    gone: dict[str, Any], stripe: _Stripe
) -> None:
    stripe.down = True  # any call to Stripe would turn this into a 503
    event = _event("charge.refunded", _ours({**_charge(fee=None), "payment_intent": "pi_ours"}))

    assert post(gone, event).status_code == 200
    assert "evt_1" in gone["session"].processed_ids


def test_a_failed_fee_refund_after_the_practice_is_gone_asks_for_a_redelivery(
    gone: dict[str, Any], stripe: _Stripe
) -> None:
    stripe.down = True
    event = _event("charge.refunded", _ours({**_charge(), "payment_intent": "pi_ours"}))

    assert post(gone, event).status_code == 503
    assert "evt_1" not in gone["session"].processed_ids
