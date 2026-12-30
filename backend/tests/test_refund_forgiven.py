# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A refund is never owed again (``app.payments.balance.refund_forgiven``).

Money a practice hands back lowers what the client owes by that amount, and
``charge-balance`` never takes it back. Collecting again is a charge the
clinician makes. Each case goes through the real balance and charge routes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from app.models.payments import PatientCharge
from app.payments.balance import patient_balance

from tests.test_patient_payments import (
    _APPOINTMENT_ID,
    _PATIENT_ID,
    _PI_ID,
    _USER_ID,
    _appointment,
    _charge_transport,
    _client,
    _FakeAppointments,
    _FakePatients,
    _FakePayments,
    _stored_card,
)

if TYPE_CHECKING:
    import pytest
    from fastapi.testclient import TestClient

_CHART = f"/api/patients/{_PATIENT_ID}"
_START = datetime(2026, 6, 1, tzinfo=UTC)
_CLAIM_ID = "claim-1"


def _row(row_id: str, kind: str, amount_cents: int, at: int = 0, **fields: Any) -> PatientCharge:
    fields.setdefault("status", "succeeded")
    fields.setdefault("appointment_id", _APPOINTMENT_ID)
    return PatientCharge(
        id=row_id,
        patient_id=_PATIENT_ID,
        kind=kind,
        amount_cents=amount_cents,
        currency="usd",
        created_by_user_id=_USER_ID,
        created_at=_START + timedelta(minutes=at),
        **fields,
    )


def _refunded(row: PatientCharge, cents: int) -> PatientCharge:
    status = "refunded" if cents == row.amount_cents else "part_refunded"
    return row.model_copy(update={"status": status, "refunded_cents": cents})


def _setup(*rows: PatientCharge, rate_cents: int = 15_000) -> tuple[_FakePayments, TestClient]:
    payments = _FakePayments(_stored_card())
    payments.charges.extend(rows)
    client = _client(
        payments,
        _FakePatients(rate_cents=rate_cents),
        appointments=_FakeAppointments(_appointment()),
    )
    return payments, client


def _balance(client: TestClient) -> int:
    response = client.get(f"{_CHART}/balance")
    assert response.status_code == 200, response.text
    balance: int = response.json()["balance_cents"]
    return balance


def _assert_charge_balance_refuses(payments: _FakePayments, client: TestClient) -> None:
    before = list(payments.charges)
    response = client.post(f"{_CHART}/charge-balance")
    assert response.status_code == 409
    assert response.json()["detail"] == "This client owes nothing."
    assert payments.charges == before


# The insured visit: the client paid a $40 estimate at the door, the payer allowed
# $120 and paid $96, so the client's share is $24 and the practice refunds $16.
def _estimate() -> PatientCharge:
    return _row("copay", "copay", 4_000, claim_id=_CLAIM_ID)


def _share(row_id: str, cents: int, at: int) -> PatientCharge:
    return _row(row_id, "patient_resp", cents, at, claim_id=_CLAIM_ID, appointment_id=None)


class TestAnInsuredOverpaymentRefund:
    def test_the_client_owes_nothing_and_charge_balance_refuses(self) -> None:
        payments, client = _setup(_refunded(_estimate(), 1_600), _share("share", 2_400, 1))

        assert _balance(client) == 0
        _assert_charge_balance_refuses(payments, client)

    def test_a_later_recoupment_bills_only_the_new_share(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The payer takes back $16 (paid $96, now $80): the client's share rises by $16.

        That $16 is new, from the payer's answer; the refund stays closed.
        """
        _payments, client = _setup(
            _refunded(_estimate(), 1_600), _share("share", 2_400, 1), _share("recoup", 1_600, 2)
        )
        seen = _charge_transport(monkeypatch, 200, {"id": _PI_ID, "status": "succeeded"})

        assert _balance(client) == 1_600
        response = client.post(f"{_CHART}/charge-balance")

        assert response.status_code == 200, response.text
        assert response.json()["amount_cents"] == 1_600
        assert len(seen) > 0
        assert _balance(client) == 0


class TestARefundToTheWrongCard:
    def _refunded_visit(self) -> PatientCharge:
        return _refunded(_row("first", "session", 15_000), 15_000)

    def test_the_client_owes_nothing_until_the_clinician_charges_again(self) -> None:
        payments, client = _setup(self._refunded_visit())

        assert _balance(client) == 0
        _assert_charge_balance_refuses(payments, client)

    def test_the_clinician_charging_again_collects_normally(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _payments, client = _setup(self._refunded_visit())
        _charge_transport(monkeypatch, 200, {"id": _PI_ID, "status": "succeeded"})

        response = client.post(f"{_CHART}/charges", json={"appointment_id": _APPOINTMENT_ID})

        assert response.status_code == 200, response.text
        assert (response.json()["amount_cents"], response.json()["status"]) == (15_000, "succeeded")
        assert _balance(client) == 0

    def test_a_declined_second_charge_is_owed(self) -> None:
        """The clinician billed the visit again, so the new charge is the bill."""
        again = _row("again", "session", 15_000, 5, status="failed")

        summary = patient_balance([self._refunded_visit(), again])

        assert summary.balance_cents == 15_000


class TestAFullRefund:
    def test_a_refunded_duplicate_charge_leaves_nothing_owed(self) -> None:
        first = _row("first", "session", 15_000)
        duplicate = _row("duplicate", "session", 15_000, 1)
        for ledger in (
            [first, _refunded(duplicate, 15_000)],
            [_refunded(first, 15_000), duplicate],
        ):
            payments, client = _setup(*ledger)

            assert _balance(client) == 0
            _assert_charge_balance_refuses(payments, client)

    def test_a_waived_no_show_fee_leaves_nothing_owed(self) -> None:
        fee = _row("fee", "session", 5_000, appointment_id=None)
        payments, client = _setup(_refunded(fee, 5_000))

        assert _balance(client) == 0
        _assert_charge_balance_refuses(payments, client)


class TestAPartRefund:
    def test_ten_back_of_a_hundred_fifty_leaves_nothing_owed(self) -> None:
        payments, client = _setup(_refunded(_row("visit", "session", 15_000), 1_000))

        assert _balance(client) == 0
        _assert_charge_balance_refuses(payments, client)

    def test_the_bill_drops_by_the_refund(self) -> None:
        summary = patient_balance([_refunded(_row("visit", "session", 15_000), 1_000)])

        assert (summary.owed_cents, summary.collected_cents) == (14_000, 14_000)

    def test_a_refund_of_an_overpayment_returns_a_credit_only(self) -> None:
        """Charged twice, $100 back: the practice still owes the other $50."""
        first = _row("first", "session", 15_000)
        second = _refunded(_row("second", "session", 15_000, 1), 10_000)

        assert patient_balance([first, second]).balance_cents == -5_000


def _refund_newest(payments: _FakePayments, kind: str) -> None:
    """What the refund webhook writes: the newest ``kind`` row, refunded in full."""
    index = max(i for i, row in enumerate(payments.charges) if row.kind == kind)
    row = payments.charges[index]
    payments.charges[index] = _refunded(row, row.amount_cents)


class TestARefundBesideAPaymentOnNoVisit:
    """Which bill a payment on no visit paid is unknown, so no refund forgives for that client."""

    def test_a_waived_fee_beside_a_balance_payment_stays_owed(self) -> None:
        """Today's rule, kept until there is one for which bill such a payment paid."""
        declined = _row("visit", "session", 15_000, status="failed")
        paid_later = _row("balance", "payment", 15_000, 1, appointment_id=None)
        for refund in (5_000, 1_000):
            fee = _row("fee", "session", 5_000, 2, appointment_id=None)
            _payments, client = _setup(declined, paid_later, _refunded(fee, refund))

            assert _balance(client) == refund

    def _four_steps(self, monkeypatch: pytest.MonkeyPatch) -> tuple[_FakePayments, TestClient]:
        """Declined, paid by charge-balance, charged again, the duplicate refunded.

        The route now refuses the second charge, so it is seeded: an older ledger can hold one.
        """
        payments, client = _setup(_row("declined", "session", 15_000, status="failed"))
        assert _balance(client) == 15_000
        _charge_transport(monkeypatch, 200, {"id": _PI_ID, "status": "succeeded"})

        assert client.post(f"{_CHART}/charge-balance").status_code == 200
        assert _balance(client) == 0
        retry = client.post(f"{_CHART}/charges", json={"appointment_id": _APPOINTMENT_ID})
        assert retry.status_code == 409, retry.text
        payments.charges.append(_row("duplicate", "session", 15_000, 2))
        assert _balance(client) == -15_000

        _refund_newest(payments, "session")
        return payments, client

    def test_a_refunded_duplicate_after_a_balance_payment_leaves_nothing_owed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _payments, client = self._four_steps(monkeypatch)

        assert _balance(client) == 0

    def test_a_later_declined_visit_stays_owed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        payments, client = self._four_steps(monkeypatch)
        payments.charges.append(
            _row("visit-b", "session", 10_000, 9, status="failed", appointment_id="visit-b")
        )

        assert _balance(client) == 10_000

    def test_a_write_off_on_no_visit_is_a_payment_too(self) -> None:
        declined = _row("declined", "session", 15_000, status="failed")
        written_off = _row("written-off", "write_off", 15_000, 1, appointment_id=None)
        retry = _refunded(_row("retry", "session", 15_000, 2), 15_000)

        assert patient_balance([declined, written_off, retry]).balance_cents == 0

    def test_a_refunded_fee_that_returns_a_prepayment_leaves_nothing_owed(self) -> None:
        prepaid = _row("prepaid", "payment", 5_000, appointment_id=None)
        fee = _row("fee", "session", 5_000, 1, appointment_id=None)
        payments, client = _setup(prepaid, _refunded(fee, 5_000))

        assert _balance(client) == 0
        _assert_charge_balance_refuses(payments, client)


class TestARefundBesideAnotherVisitsDebt:
    """A duplicate's refund returns money; it does not forgive another visit's bill."""

    def _ledger(self, refund: int) -> list[PatientCharge]:
        first = _row("first", "session", 15_000)
        second = _refunded(_row("second", "session", 15_000, 1), refund)
        other = _row("other", "session", 10_000, 2, status="failed", appointment_id="visit-b")
        return [first, second, other]

    def test_a_refunded_duplicate_leaves_the_other_visit_owed(self) -> None:
        _payments, client = _setup(*self._ledger(15_000))

        assert _balance(client) == 10_000

    def test_a_part_refunded_overpayment_offsets_the_other_visit(self) -> None:
        """$100 owed on the other visit, less the $50 the client still overpaid."""
        assert patient_balance(self._ledger(10_000)).balance_cents == 5_000
