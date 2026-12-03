# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The payment webhook driven by dispute events captured from the processor.

The fixtures are captured, not authored (see the README beside them): they
check the handler against the shape the processor really sends, which the
hand-built payloads in ``test_payment_webhook.py`` cannot.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from tests.payment_webhook_fakes import (
    CHARGE_ID,
    capture_dispute_events,
    make_harness,
    post,
    update_call,
)

if TYPE_CHECKING:
    from app.services.payment_dispute_hooks import PaymentDisputeEvent

_CAPTURED = Path(__file__).parent / "fixtures" / "stripe_disputes"


def _captured(name: str) -> dict[str, Any]:
    event: dict[str, Any] = json.loads((_CAPTURED / name).read_text())
    return event


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return make_harness(monkeypatch)


@pytest.fixture
def dispute_events() -> Any:
    yield from capture_dispute_events()


class TestCapturedDisputeLifecycle:
    """A dispute opened and then won, as the processor really delivered it.

    The objects are unexpanded and carry no metadata of ours, so the charge is
    recognised only through the PaymentIntent lookup.
    """

    def test_a_captured_dispute_opens_and_closes_won(
        self, harness: dict[str, Any], dispute_events: list[PaymentDisputeEvent]
    ) -> None:
        created = _captured("charge_dispute_created.json")
        closed = _captured("charge_dispute_closed.json")
        intent_id = created["data"]["object"]["payment_intent"]
        harness["processor"].ours.add(intent_id)

        harness["conn"].current_status = "succeeded"
        assert post(harness, created).status_code == 200
        _, opened_update = update_call(harness["conn"])
        assert opened_update["new_status"] == "disputed"
        assert len(dispute_events) == 1

        harness["conn"].statements.clear()
        harness["conn"].current_status = "disputed"
        assert post(harness, closed).status_code == 200
        _, closed_update = update_call(harness["conn"])
        assert closed_update["new_status"] == "succeeded"

        assert harness["processor"].calls == [(f"/v1/payment_intents/{intent_id}", None)] * 2
        opened, resolved = dispute_events
        assert (opened.kind, opened.outcome, opened.reason) == ("opened", None, "fraudulent")
        assert (resolved.kind, resolved.outcome) == ("closed", "won")
        for event in (opened, resolved):
            assert event.charge_id == CHARGE_ID
            assert event.dispute_id == "du_test_dispute"
            assert event.payment_intent_id == intent_id
            assert (event.amount_cents, event.currency) == (1500, "usd")
        due_by = created["data"]["object"]["evidence_details"]["due_by"]
        assert opened.evidence_due_by == datetime.fromtimestamp(due_by, tz=UTC)

    def test_a_captured_dispute_on_a_charge_we_did_not_make_is_recorded_and_ignored(
        self, harness: dict[str, Any], dispute_events: list[PaymentDisputeEvent]
    ) -> None:
        created = _captured("charge_dispute_created.json")
        intent_id = created["data"]["object"]["payment_intent"]

        response = post(harness, created)

        assert response.status_code == 200
        assert harness["processor"].calls == [(f"/v1/payment_intents/{intent_id}", None)]
        assert [row.event_id for row in harness["session"].added] == [created["id"]]
        assert harness["conn"].statements == []
        assert dispute_events == []
