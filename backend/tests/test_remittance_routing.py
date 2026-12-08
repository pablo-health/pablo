# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A remittance that needs a person says so, and says what kind of follow-up.

Built on the captured 835s for a denied and a partially paid claim. The
reason-code cases change the adjustments on a captured claim; the rest of
the document stays as the clearinghouse sent it.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.claims.events import ClaimEvent, ClaimEventDetail, CodeRef, _notes
from app.claims.remittance import apply_posting, posting_for, posting_from_detail
from app.claims.remittance_routing import routing_for
from app.claims.responses import parse_835
from app.models.claims_responses import Adjustment, RemittanceClaim
from app.models.claims_timeline import ClaimTimeline, TimelinePayment

from .claims_pipeline_fakes import make_harness, restore_listeners

_FIXTURES = Path(__file__).parent / "fixtures" / "clearinghouse"
_AT = datetime(2026, 9, 8, 12, 0, tzinfo=UTC)
CHARGED = 15_000


def _captured(name: str) -> RemittanceClaim:
    report = json.loads((_FIXTURES / f"835_report_{name}.json").read_text())
    return parse_835(report)[0].claims[0]


def _zero_paid_with(*pairs: tuple[str, str]) -> RemittanceClaim:
    """The captured denial, processed instead, with these adjustments on its line.

    The charge is split evenly across them so the remittance still balances.
    """
    denied = _captured("denied")
    adjustments = [
        Adjustment(group_code=group, reason_code=reason, amount_cents=CHARGED // len(pairs))
        for group, reason in pairs
    ]
    line = denied.lines[0].model_copy(update={"adjustments": adjustments})
    client_share = sum(a.amount_cents for a in adjustments if a.group_code == "PR")
    return denied.model_copy(
        update={
            "claim_status_code": "1",
            "patient_responsibility_cents": client_share,
            "lines": [line],
        }
    )


@pytest.fixture(autouse=True)
def _default_listeners():
    """``make_harness`` swaps in a recording listener; put the default back."""
    yield
    restore_listeners()


def _post(harness, detail: RemittanceClaim):
    claim = harness.add(state="payer_accepted", total_charge_cents=CHARGED)
    posting = posting_from_detail(detail, adjudicated_at=_AT, source_id="835:tx1")
    return claim, posting


@pytest.mark.parametrize(
    ("group", "reason", "follow_up"),
    [
        ("CO", "16", "coding"),
        ("CO", "252", "needs_records"),
        ("CO", "96", "eligibility"),
        ("CO", "109", "eligibility"),
        ("CO", "27", "eligibility"),
        ("CO", "204", "eligibility"),
        ("CO", "97", "bundling"),
        ("CO", "234", "bundling"),
        ("CO", "22", "coordination_of_benefits"),
        ("CO", "197", "needs_records"),
        ("CO", "50", "needs_records"),
        ("OA", "18", "duplicate"),
        ("CO", "29", "timely_filing"),
        ("CO", "999", "other"),
        ("OA", "23", "other"),
    ],
)
def test_a_partial_with_a_non_routine_code_is_routed_by_it(
    group: str, reason: str, follow_up: str
) -> None:
    routing = routing_for("pay_partial", _zero_paid_with(("PR", "1"), (group, reason)))

    assert routing is not None
    assert routing.kind == "partial"
    assert routing.follow_up == follow_up
    assert routing.codes == (
        CodeRef(system="carc", code="PR-1"),
        CodeRef(system="carc", code=f"{group}-{reason}"),
    )


@pytest.mark.parametrize(
    "pair", [("CO", "45"), ("CO", "253"), ("PR", "1"), ("PR", "2"), ("PR", "3")]
)
def test_a_partial_with_only_routine_codes_needs_nobody(pair: tuple[str, str]) -> None:
    assert routing_for("pay_partial", _zero_paid_with(pair)) is None


def test_a_listed_code_names_the_follow_up_over_an_unlisted_one() -> None:
    routing = routing_for("pay_partial", _zero_paid_with(("CO", "999"), ("CO", "16")))

    assert routing is not None
    assert routing.follow_up == "coding"


def test_a_denial_the_timeline_reported_without_its_835_still_needs_a_person() -> None:
    routing = routing_for("deny", None)

    assert routing is not None
    assert (routing.kind, routing.follow_up, routing.codes) == ("denied", None, ())


def test_the_captured_denial_announces_one_denied_event_with_its_codes() -> None:
    harness = make_harness()
    detail = _captured("denied")
    claim, posting = _post(harness, detail)

    stored, moved = apply_posting(harness.pipeline, claim, posting, detail=detail)
    apply_posting(harness.pipeline, stored, posting, detail=detail)

    assert moved is True
    assert stored.state == "denied"
    assert harness.listener.kinds() == ["denied"]
    event = harness.listener.events[0]
    assert event.claim_id == claim.id
    assert event.detail.codes == (CodeRef(system="carc", code="CO-31"),)
    assert event.detail.follow_up == "eligibility"
    assert event.detail.amount_cents == 0
    assert event.to_dict()["detail"]["follow_up"] == "eligibility"


def test_the_captured_partial_payment_is_routine() -> None:
    """CO-45 and PR-2: a write-off and the client's coinsurance. Nobody acts."""
    harness = make_harness()
    detail = _captured("partially_paid")
    claim, posting = _post(harness, detail)

    stored, moved = apply_posting(harness.pipeline, claim, posting, detail=detail)

    assert moved is True
    assert stored.state == "partial"
    assert harness.listener.kinds() == []


def test_zero_paid_for_a_missing_field_is_not_posted_as_routine() -> None:
    """Same $0 and same state as a deductible, but the claim needs correcting."""
    harness = make_harness()
    detail = _zero_paid_with(("CO", "16"))
    claim, posting = _post(harness, detail)

    stored, _ = apply_posting(harness.pipeline, claim, posting, detail=detail)

    assert stored.state == "partial"
    assert harness.listener.kinds() == ["partial"]
    assert harness.listener.events[0].detail.follow_up == "coding"
    assert harness.listener.events[0].detail.amount_cents == 0


def test_zero_paid_to_the_deductible_stays_routine() -> None:
    harness = make_harness()
    detail = _zero_paid_with(("PR", "1"))
    claim, posting = _post(harness, detail)

    apply_posting(harness.pipeline, claim, posting, detail=detail)

    assert harness.listener.kinds() == []


def test_the_clients_share_beside_a_non_routine_code_announces_once() -> None:
    harness = make_harness()
    detail = _zero_paid_with(("PR", "2"), ("CO", "197"))
    claim, posting = _post(harness, detail)

    apply_posting(harness.pipeline, claim, posting, detail=detail)

    assert harness.listener.kinds() == ["partial"]
    assert harness.listener.events[0].detail.follow_up == "needs_records"


def test_a_denial_read_off_the_timeline_announces_denied() -> None:
    harness = make_harness()
    claim = harness.add(state="payer_accepted", total_charge_cents=CHARGED)
    payment = TimelinePayment(
        id="clp_1", disposition="denied", charged_cents=CHARGED, paid_cents=0, processed_at=_AT
    )
    posting = posting_for(ClaimTimeline(payments=[payment]), charged_cents=CHARGED)
    assert posting is not None

    apply_posting(harness.pipeline, claim, posting)

    assert harness.listener.kinds() == ["denied"]
    event = harness.listener.events[0]
    assert (event.detail.follow_up, event.detail.amount_cents) == (None, 0)
    assert _notes(event) is None


def test_the_reminder_leads_with_the_next_step_then_the_codes() -> None:
    event = ClaimEvent(
        kind="partial",
        control_number="ABC12345",
        claim_id="claim-1",
        user_id="user-1",
        payer_id="P1",
        payer_name="Payer",
        state="partial",
        occurred_at=_AT,
        detail=ClaimEventDetail(codes=(CodeRef(system="carc", code="CO-16"),), follow_up="coding"),
    )

    assert _notes(event) == "The payer wants a corrected claim.\nCARC CO-16"
