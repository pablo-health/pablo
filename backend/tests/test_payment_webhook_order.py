# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Card charge status when Stripe delivers events out of order.

Stripe does not guarantee delivery order, and a refund can be issued while an
inquiry is open. Each test posts a sequence of events to the webhook and reads
where the ledger row ended, then what balance and reporting make of it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from app.models.payments import PatientCharge
from app.payments.balance import patient_balance
from app.payments.reporting import aging_report, collections_rate_report

from tests.payment_webhook_fakes import (  # noqa: F401 — the *_fixture names are fixtures
    OUR_METADATA,
    dispute_events_fixture,
    harness_fixture,
    post,
)

if TYPE_CHECKING:
    from app.services.payment_dispute_hooks import PaymentDisputeEvent

_AMOUNT = 10_000


def _event(event_type: str, obj: dict[str, Any], event_id: str) -> dict[str, Any]:
    return {"id": event_id, "type": event_type, "created": 1_760_000_000, "data": {"object": obj}}


def _succeeded(event_id: str = "evt_paid") -> dict[str, Any]:
    return _event("payment_intent.succeeded", {"id": "pi_ours", "metadata": OUR_METADATA}, event_id)


def _refunded(event_id: str = "evt_refund") -> dict[str, Any]:
    charge = {"id": "ch_1", "payment_intent": "pi_ours", "metadata": OUR_METADATA}
    return _event("charge.refunded", charge, event_id)


def _dispute(event_type: str, event_id: str, **fields: Any) -> dict[str, Any]:
    dispute = {"id": "dp_1", "charge": "ch_1", "payment_intent": "pi_ours", **fields}
    return _event(event_type, dispute, event_id)


def _opened(status: str = "needs_response", event_id: str = "evt_open") -> dict[str, Any]:
    return _dispute("charge.dispute.created", event_id, status=status, reason="fraudulent")


def _closed(status: str, event_id: str = "evt_close") -> dict[str, Any]:
    return _dispute("charge.dispute.closed", event_id, status=status)


def _deliver(harness: dict[str, Any], *events: dict[str, Any]) -> list[int]:
    return [post(harness, event).status_code for event in events]


def _row(status: str) -> PatientCharge:
    return PatientCharge(
        id="charge-1",
        patient_id="client-1",
        appointment_id="visit-1",
        kind="session",
        amount_cents=_AMOUNT,
        currency="usd",
        status=status,
        created_by_user_id="user-1",
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
    )


@pytest.fixture(name="paid")
def paid_fixture(harness: dict[str, Any]) -> dict[str, Any]:
    harness["conn"].current_status = "succeeded"
    return harness


def test_a_refund_during_an_inquiry_ends_refunded(paid: dict[str, Any]) -> None:
    inquiry = _opened("warning_needs_response")
    codes = _deliver(paid, inquiry, _refunded(), _closed("warning_closed"))

    assert codes == [200, 200, 200]
    assert paid["conn"].current_status == "refunded"
    row = _row(paid["conn"].current_status)
    assert patient_balance([row]).collected_cents == 0
    assert collections_rate_report([row]).collected_cents == 0
    # A refund is never owed again.
    assert patient_balance([row]).balance_cents == 0
    owed = aging_report([row], as_of=datetime(2026, 12, 9, tzinfo=UTC))
    assert sum(bucket.cents for bucket in owed.buckets) == 0


def test_a_loss_delivered_before_the_open_stays_lost(paid: dict[str, Any]) -> None:
    codes = _deliver(paid, _closed("lost"), _opened())

    assert codes == [200, 200]
    assert paid["conn"].current_status == "dispute_lost"
    # Both are recorded: a redelivery of the open would be refused the same way.
    assert {row.event_id for row in paid["session"].added} == {"evt_close", "evt_open"}


@pytest.mark.parametrize("outcome", ["won", "warning_closed"])
def test_a_win_delivered_before_the_open_stays_succeeded(
    paid: dict[str, Any], outcome: str
) -> None:
    codes = _deliver(paid, _closed(outcome), _opened())

    assert codes == [200, 200]
    assert paid["conn"].current_status == "succeeded"
    assert paid["conn"].status_detail == outcome


def test_in_order_dispute_lost(paid: dict[str, Any]) -> None:
    assert _deliver(paid, _opened(), _closed("lost")) == [200, 200]
    assert paid["conn"].current_status == "dispute_lost"


def test_in_order_dispute_won(paid: dict[str, Any]) -> None:
    assert _deliver(paid, _opened(), _closed("won")) == [200, 200]
    assert paid["conn"].current_status == "succeeded"


def test_a_late_success_does_not_undispute(paid: dict[str, Any]) -> None:
    paid["conn"].current_status = "disputed"

    assert _deliver(paid, _succeeded()) == [200]
    assert paid["conn"].current_status == "disputed"


@pytest.mark.parametrize(
    ("start", "early", "ends"),
    [
        ("pending", _refunded(), "refunded"),
        ("pending", _opened(), "disputed"),
        ("pending", _closed("lost"), "dispute_lost"),
        ("failed", _opened(), "disputed"),
        ("failed", _closed("lost"), "dispute_lost"),
    ],
)
def test_an_event_ahead_of_the_success_is_redelivered(
    harness: dict[str, Any], start: str, early: dict[str, Any], ends: str
) -> None:
    """A refund or dispute proves the charge succeeded; until that event lands
    the row is behind, so the event is left unrecorded for Stripe to retry."""
    harness["conn"].current_status = start

    assert _deliver(harness, early) == [503]
    assert harness["session"].added == []
    assert harness["conn"].current_status == start

    assert _deliver(harness, _succeeded(), early) == [200, 200]
    assert harness["conn"].current_status == ends


def test_a_refused_close_fires_no_hook(
    paid: dict[str, Any], dispute_events: list[PaymentDisputeEvent]
) -> None:
    """Hooks fire on the state that was applied: the open and the refund
    applied, and the close after the refund did not."""
    _deliver(paid, _opened("warning_needs_response"), _refunded(), _closed("warning_closed"))

    assert [event.kind for event in dispute_events] == ["opened"]
