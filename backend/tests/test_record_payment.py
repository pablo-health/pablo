# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Unit tests for recording money the practice took itself.

``POST /api/patients/{id}/payments`` exists because a practice that does not
keep clients' cards on file could not record being paid at all. So the tests
that matter most are not about the route's shape but about the consequence:
the client's balance clears, and the statement stops saying they paid nothing.

Covered here:

* a recorded cheque clears the balance it pays off — the actual bug;
* the method must be one of the fixed set the CHECK constraint enforces;
* ``card`` is refused, because a card row has to have a processor behind it;
* ``other`` without a reference is refused, so no row lands unaccountable;
* overpayment is allowed and shows as a credit, rather than being clamped;
* the audit event names the method and amount but never the reference text;
* an unseen client is 404, never 403;
* a payment against a visit settles it in one ``session`` row, only at the
  visit's full rate, only for a visit of this client that is not yet paid;
* with the visit's claim open it pays toward the claim instead, so the
  remittance's share is the only bill.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from app.claims.remittance import RemittancePosting, apply_posting
from app.models.payments import PatientCharge
from app.payments.balance import patient_balance
from app.repositories.audit import InMemoryAuditRepository
from app.scheduling_engine.models.appointment_type import AppointmentType
from app.services import AuditService

from tests.claims_fixtures import line
from tests.claims_pipeline_fakes import (  # noqa: F401 — harness_fixture is a fixture
    NOW,
    PipelineHarness,
    harness_fixture,
)
from tests.test_billing_queue import _claims_on
from tests.test_patient_payments import (
    _APPOINTMENT_ID,
    _OTHER_PATIENT_ID,
    _TYPE_ID,
    _appointment,
    _FakeAppointments,
    _FakeAppointmentTypes,
)
from tests.test_patient_write_offs import (
    _PATIENT_ID,
    _USER_ID,
    _client,
    _FakePatients,
    _FakePayments,
)

if TYPE_CHECKING:
    from app.claims.remittance import RemittanceEvent
    from app.repositories.claims import InMemoryClaimRepository
    from fastapi.testclient import TestClient

_PAYMENTS_URL = f"/api/patients/{_PATIENT_ID}/payments"


def _session_row(amount_cents: int) -> PatientCharge:
    """An unpaid self-pay visit: billed, and nothing collected against it.

    ``status='pending'`` is what an un-charged session looks like on the
    ledger — the row is written when the visit is billed, and only a
    processor moves it to ``succeeded``. That is precisely the state a
    practice taking cheques is permanently stuck in today.
    """
    return PatientCharge(
        id="session-1",
        patient_id=_PATIENT_ID,
        kind="session",
        amount_cents=amount_cents,
        currency="usd",
        status="pending",
        method="card",
        created_by_user_id=_USER_ID,
        created_at=datetime.now(UTC),
    )


def test_recorded_cheque_clears_the_balance() -> None:
    """The bug, stated as arithmetic.

    Before this route existed the session below could be billed and never
    settled, because the only writer of a collecting row demanded a card on
    file. The balance is what a statement reads, so a balance that never
    clears is a statement telling a client they owe money they have paid.
    """
    payments = _FakePayments([_session_row(15_000)])
    client, _ = _client(payments, _FakePatients())

    assert patient_balance(payments.charges).balance_cents == 15_000

    response = client.post(
        _PAYMENTS_URL,
        json={"amount_cents": 15_000, "method": "check", "reference": "1042"},
    )

    assert response.status_code == 200
    assert patient_balance(payments.charges).balance_cents == 0


def test_recorded_payment_is_final_on_insert() -> None:
    """No processor was called, so there is nothing to wait for.

    A ``pending`` row here would be a payment that never lands: nothing will
    ever arrive to close it, and ``pending`` does not count as collected.
    """
    payments = _FakePayments()
    client, _ = _client(payments, _FakePatients())

    response = client.post(_PAYMENTS_URL, json={"amount_cents": 5_000, "method": "cash"})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["kind"] == "payment"
    assert body["method"] == "cash"


def test_overpayment_is_allowed_and_reads_as_a_credit() -> None:
    """A client may pay more than they owe, and the ledger must say so.

    Clamping to the balance would make the ledger disagree with the bank.
    The balance is allowed to go negative — the practice owes a refund.
    """
    payments = _FakePayments([_session_row(10_000)])
    client, _ = _client(payments, _FakePatients())

    response = client.post(_PAYMENTS_URL, json={"amount_cents": 15_000, "method": "cash"})

    assert response.status_code == 200
    assert patient_balance(payments.charges).balance_cents == -5_000


def test_payment_ahead_of_any_bill_is_allowed() -> None:
    """Paying for a block of sessions up front is ordinary, not an error."""
    payments = _FakePayments()
    client, _ = _client(payments, _FakePatients())

    response = client.post(
        _PAYMENTS_URL, json={"amount_cents": 60_000, "method": "check", "reference": "1043"}
    )

    assert response.status_code == 200
    assert patient_balance(payments.charges).balance_cents == -60_000


def test_unknown_method_is_refused() -> None:
    payments = _FakePayments()
    client, _ = _client(payments, _FakePatients())

    response = client.post(_PAYMENTS_URL, json={"amount_cents": 5_000, "method": "bitcoin"})

    assert response.status_code == 422
    assert payments.charges == []


def test_card_is_refused_because_it_needs_a_processor() -> None:
    """The one method with a real path is the one this route will not fake.

    A hand-written card row would read identically on a statement while
    having no charge, no fee and nothing to reconcile against.
    """
    payments = _FakePayments()
    client, _ = _client(payments, _FakePatients())

    response = client.post(_PAYMENTS_URL, json={"amount_cents": 5_000, "method": "card"})

    assert response.status_code == 422
    assert "card on file" in response.json()["detail"]
    assert payments.charges == []


def test_other_without_a_reference_is_refused() -> None:
    """An unlabelled 'other' is the row nobody can account for later."""
    payments = _FakePayments()
    client, _ = _client(payments, _FakePatients())

    response = client.post(_PAYMENTS_URL, json={"amount_cents": 5_000, "method": "other"})

    assert response.status_code == 422
    assert payments.charges == []


def test_other_with_a_reference_is_accepted() -> None:
    payments = _FakePayments()
    client, _ = _client(payments, _FakePatients())

    response = client.post(
        _PAYMENTS_URL,
        json={"amount_cents": 5_000, "method": "other", "reference": "Zelle 14 Mar"},
    )

    assert response.status_code == 200
    assert response.json()["payment_reference"] == "Zelle 14 Mar"


@pytest.mark.parametrize("method", ["cash", "check"])
def test_cash_and_cheque_need_no_reference(method: str) -> None:
    """Only ``other`` is held to a reference — a cheque number is useful, not
    required, and cash has nothing to reference."""
    payments = _FakePayments()
    client, _ = _client(payments, _FakePatients())

    response = client.post(_PAYMENTS_URL, json={"amount_cents": 5_000, "method": method})

    assert response.status_code == 200


def test_audit_names_the_method_but_never_the_reference() -> None:
    """The reference is free text a clinician can type anything into.

    The audit trail records that money was recorded, by whom, how much and by
    what means. What the clinician typed to find it again is not part of that
    and must not be copied into an audit payload.
    """
    payments = _FakePayments()
    audit = AuditService(InMemoryAuditRepository())
    client, audit_service = _client(payments, _FakePatients(), audit=audit)

    response = client.post(
        _PAYMENTS_URL,
        json={
            "amount_cents": 5_000,
            "method": "other",
            "reference": "her husband's account",
        },
    )
    assert response.status_code == 200

    logged = audit_service._repo.list_for_user(_USER_ID)
    entry = next(e for e in logged if e.action == "patient_payment_recorded")
    assert entry.resource_id == _PATIENT_ID
    assert entry.changes["method"] == "other"
    assert entry.changes["amount_cents"] == 5_000
    # The reference is free text. It is not in the payload, and no value in
    # the payload carries what the clinician typed.
    assert "reference" not in entry.changes
    assert "husband" not in str(entry.changes)


def test_unseen_client_is_404() -> None:
    """404 and not 403, matching every other route in this family: whether a
    client exists is itself a disclosure."""
    payments = _FakePayments()
    client, _ = _client(payments, _FakePatients(visible=False))

    response = client.post(_PAYMENTS_URL, json={"amount_cents": 5_000, "method": "cash"})

    assert response.status_code == 404
    assert payments.charges == []


def _visit_client(
    payments: _FakePayments,
    *,
    appointment_patient_id: str = _PATIENT_ID,
    claims: InMemoryClaimRepository | None = None,
) -> tuple[TestClient, AuditService]:
    """A client with one $150 visit on the calendar, priced by its type."""
    appointment = _appointment()
    appointment.patient_id = appointment_patient_id
    return _client(
        payments,
        _FakePatients(),
        audit=AuditService(InMemoryAuditRepository()),
        appointments=_FakeAppointments(appointment),
        appointment_types=_FakeAppointmentTypes(
            AppointmentType(
                id=_TYPE_ID, user_id=_USER_ID, name="Standard", default_fee_cents=15_000
            )
        ),
        claims=claims,
    )


def _pay_visit(client: TestClient, amount_cents: int = 15_000, method: str = "check") -> Any:
    return client.post(
        _PAYMENTS_URL,
        json={"amount_cents": amount_cents, "method": method, "appointment_id": _APPOINTMENT_ID},
    )


def test_payment_against_a_visit_is_one_session_row_that_nets_to_zero() -> None:
    """The visit's bill and its payment in one row, so the visit is settled
    and the client owes nothing rather than being owed a refund."""
    payments = _FakePayments()
    client, audit = _visit_client(payments)

    response = _pay_visit(client)

    assert response.status_code == 200, response.json()
    [row] = payments.charges
    assert (row.kind, row.status, row.method, row.appointment_id, row.amount_cents) == (
        "session",
        "succeeded",
        "check",
        _APPOINTMENT_ID,
        15_000,
    )
    assert patient_balance(payments.charges).balance_cents == 0
    entry = next(
        e for e in audit._repo.list_for_user(_USER_ID) if e.action == "patient_payment_recorded"
    )
    assert entry.changes["appointment_id"] == _APPOINTMENT_ID


def test_without_a_visit_the_audit_names_none() -> None:
    payments = _FakePayments()
    client, audit = _visit_client(payments)

    client.post(_PAYMENTS_URL, json={"amount_cents": 5_000, "method": "cash"})

    entry = next(
        e for e in audit._repo.list_for_user(_USER_ID) if e.action == "patient_payment_recorded"
    )
    assert entry.changes["appointment_id"] is None
    assert payments.charges[0].kind == "payment"


@pytest.mark.parametrize("amount_cents", [14_999, 15_001])
def test_an_amount_other_than_the_rate_is_refused_against_a_visit(amount_cents: int) -> None:
    payments = _FakePayments()
    client, _ = _visit_client(payments)

    response = _pay_visit(client, amount_cents)

    assert response.status_code == 422
    assert response.json()["detail"] == "Record a different amount without picking a visit."
    assert payments.charges == []


def test_another_clients_visit_is_404() -> None:
    payments = _FakePayments()
    client, _ = _visit_client(payments, appointment_patient_id=_OTHER_PATIENT_ID)

    assert _pay_visit(client).status_code == 404
    assert payments.charges == []


def test_a_visit_the_caller_cannot_see_is_404() -> None:
    payments = _FakePayments()
    client, _ = _client(payments, _FakePatients())

    assert _pay_visit(client).status_code == 404
    assert payments.charges == []


def test_a_visit_already_paid_is_409() -> None:
    payments = _FakePayments()
    client, _ = _visit_client(payments)
    assert _pay_visit(client).status_code == 200

    response = _pay_visit(client, method="cash")

    assert response.status_code == 409
    assert len(payments.charges) == 1


def _card_attempt(status: str) -> PatientCharge:
    """An earlier card charge on the visit, at its rate, that ended in ``status``."""
    return PatientCharge(
        id=f"card-{status}",
        patient_id=_PATIENT_ID,
        appointment_id=_APPOINTMENT_ID,
        kind="session",
        amount_cents=15_000,
        currency="usd",
        status=status,
        method="card",
        created_by_user_id=_USER_ID,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


@pytest.mark.parametrize("status", ["failed", "refunded", "dispute_lost"])
def test_a_check_after_a_card_that_collected_nothing_settles_the_visit(status: str) -> None:
    """The check pays the visit's one bill; the card attempt is not a second bill."""
    payments = _FakePayments([_card_attempt(status)])
    client, _ = _visit_client(payments)

    assert _pay_visit(client).status_code == 200
    assert patient_balance(payments.charges).balance_cents == 0


def test_a_visit_with_a_disputed_charge_is_409() -> None:
    """The bank holds the money until the dispute closes; paying again pays twice."""
    payments = _FakePayments([_card_attempt("disputed")])
    client, _ = _visit_client(payments)

    assert _pay_visit(client).status_code == 409
    assert len(payments.charges) == 1


def test_a_visit_whose_claim_was_paid_is_409() -> None:
    payments = _FakePayments()
    client, _ = _visit_client(payments, claims=_claims_on(_APPOINTMENT_ID, state="paid"))

    assert _pay_visit(client).status_code == 409
    assert payments.charges == []


def _claim_on_visit(
    harness: PipelineHarness,
    state: str,
    frequency_code: str = "1",
    *,
    claim_id: str = "claim-open",
    **overrides: Any,
) -> Any:
    return harness.add(
        state=state,
        frequency_code=frequency_code,
        patient_id=_PATIENT_ID,
        lines=[
            line(
                id=f"line-{claim_id}",
                claim_id=claim_id,
                patient_id=_PATIENT_ID,
                appointment_id=_APPOINTMENT_ID,
            )
        ],
        id=claim_id,
        **overrides,
    )


def _correction_of(harness: PipelineHarness, parent: Any) -> Any:
    """The draft replacement `correct_claim` builds, now the visit's newest claim."""
    return _claim_on_visit(
        harness,
        "draft",
        "7",
        claim_id="claim-correction",
        parent_claim_id=parent.id,
        created_at=parent.created_at + timedelta(hours=1),
    )


def _remit(
    harness: PipelineHarness,
    claim: Any,
    payments: _FakePayments,
    *,
    event: RemittanceEvent,
    paid_cents: int,
    share_cents: int,
) -> None:
    posting = RemittancePosting(
        event=event,
        paid_cents=paid_cents,
        patient_responsibility_cents=share_cents,
        trace_number="EFT1",
        adjudicated_at=NOW,
        source_id=f"clp-{event}",
    )
    apply_posting(harness.pipeline, claim, posting, charges=payments)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("state", "frequency_code"),
    [
        ("validated", "1"),
        ("in_review", "1"),
        ("submitted", "1"),
        ("ch_accepted", "1"),
        ("payer_accepted", "1"),
        ("rejected", "1"),
        ("draft", "7"),
    ],
)
def test_with_a_claim_open_the_payment_is_not_a_visit_bill(
    harness: PipelineHarness, state: str, frequency_code: str
) -> None:
    """The remittance bills the client's share, so a full-rate bill here would bill twice."""
    claim = _claim_on_visit(harness, state, frequency_code)
    payments = _FakePayments()
    client, audit = _visit_client(payments, claims=harness.claims)

    response = _pay_visit(client)

    assert response.status_code == 200, response.json()
    [row] = payments.charges
    assert (row.kind, row.claim_id, row.appointment_id, row.amount_cents) == (
        "payment",
        claim.id,
        _APPOINTMENT_ID,
        15_000,
    )
    # Paid ahead of the payer's answer: in credit, not settled at zero.
    assert patient_balance(payments.charges).balance_cents == -15_000
    entry = next(
        e for e in audit._repo.list_for_user(_USER_ID) if e.action == "patient_payment_recorded"
    )
    assert entry.changes["claim_id"] == claim.id


@pytest.mark.parametrize(
    ("event", "paid_cents", "share_cents"),
    [("pay_partial", 12_000, 3_000), ("deny", 0, 15_000)],
)
def test_after_the_remittance_the_client_owes_their_share_less_the_payment(
    harness: PipelineHarness, event: RemittanceEvent, paid_cents: int, share_cents: int
) -> None:
    """$150 paid by check, then the payer's answer: share minus payment, nothing more."""
    claim = _claim_on_visit(harness, "payer_accepted")
    payments = _FakePayments()
    client, _ = _visit_client(payments, claims=harness.claims)
    assert _pay_visit(client).status_code == 200

    _remit(harness, claim, payments, event=event, paid_cents=paid_cents, share_cents=share_cents)

    assert patient_balance(payments.charges).balance_cents == share_cents - 15_000


@pytest.mark.parametrize("amount_cents", [2_000, 3_000, 20_000])
def test_any_amount_pays_toward_an_open_claim(harness: PipelineHarness, amount_cents: int) -> None:
    """Nobody knows the share until the payer answers, so no amount is the wrong one."""
    claim = _claim_on_visit(harness, "payer_accepted")
    payments = _FakePayments()
    client, _ = _visit_client(payments, claims=harness.claims)
    assert _pay_visit(client, amount_cents).status_code == 200

    _remit(harness, claim, payments, event="pay_partial", paid_cents=12_000, share_cents=3_000)

    assert patient_balance(payments.charges).balance_cents == 3_000 - amount_cents


def test_a_payment_after_a_denial_pays_the_share_already_billed(harness: PipelineHarness) -> None:
    claim = _claim_on_visit(harness, "payer_accepted")
    payments = _FakePayments()
    client, _ = _visit_client(payments, claims=harness.claims)
    _remit(harness, claim, payments, event="deny", paid_cents=0, share_cents=15_000)

    assert _pay_visit(client).status_code == 200

    assert [row.kind for row in payments.charges] == ["patient_resp", "payment"]
    assert patient_balance(payments.charges).balance_cents == 0


def test_a_payment_after_a_denial_and_a_correction_pays_the_share_already_billed(
    harness: PipelineHarness,
) -> None:
    """Deny, correct, pay at the desk: the replacement draft's parent already billed the share."""
    parent = _claim_on_visit(harness, "payer_accepted")
    payments = _FakePayments()
    client, _ = _visit_client(payments, claims=harness.claims)
    _remit(harness, parent, payments, event="deny", paid_cents=0, share_cents=15_000)
    _correction_of(harness, parent)

    assert _pay_visit(client).status_code == 200

    assert [row.kind for row in payments.charges] == ["patient_resp", "payment"]
    assert patient_balance(payments.charges).balance_cents == 0


def test_a_payment_while_a_correction_is_drafted_nets_against_the_parents_share(
    harness: PipelineHarness,
) -> None:
    parent = _claim_on_visit(harness, "submitted")
    payments = _FakePayments()
    client, _ = _visit_client(payments, claims=harness.claims)
    _correction_of(harness, parent)
    assert _pay_visit(client).status_code == 200

    _remit(harness, parent, payments, event="pay_partial", paid_cents=12_000, share_cents=3_000)

    assert patient_balance(payments.charges).balance_cents == -12_000


@pytest.mark.parametrize(
    ("state", "frequency_code"), [("submitted", "8"), ("draft", "1")], ids=["void", "draft"]
)
def test_a_void_or_draft_claim_leaves_the_visit_self_pay(
    harness: PipelineHarness, state: str, frequency_code: str
) -> None:
    """An original draft is with no payer, and the void route refuses it: self-pay stays open."""
    _claim_on_visit(harness, state, frequency_code=frequency_code)
    payments = _FakePayments()
    client, _ = _visit_client(payments, claims=harness.claims)

    assert _pay_visit(client).status_code == 200

    [row] = payments.charges
    assert (row.kind, row.claim_id) == ("session", None)
    assert patient_balance(payments.charges).balance_cents == 0


def test_card_against_a_visit_is_still_refused() -> None:
    payments = _FakePayments()
    client, _ = _visit_client(payments)

    assert _pay_visit(client, method="card").status_code == 422
    assert payments.charges == []
