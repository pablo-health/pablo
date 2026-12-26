# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A visit a live claim covers gets no client-rate price (``app.payments.insured_balance``).

The payer sets the client's share of a claimed visit, so neither the charge
preview nor the charge route fills in the client's own or sliding-scale rate
for it. A typed amount still goes through.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from app.models.payments import PatientCharge
from app.payments.insured_balance import claimed_visits, has_insured_part

from tests.claims_fixtures import claim as claim_fixture
from tests.claims_fixtures import line as line_fixture
from tests.test_patient_payments import (
    _APPOINTMENT_ID,
    _PATIENT_ID,
    _PI_ID,
    _appointment,
    _charge_transport,
    _client,
    _FakeAppointments,
    _FakeClaims,
    _FakePatients,
    _FakePayments,
    _stored_card,
)

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

_CHART = f"/api/patients/{_PATIENT_ID}"
_VISIT = {"appointment_id": _APPOINTMENT_ID}


def _claims(state: str, frequency_code: str = "1") -> _FakeClaims:
    return _FakeClaims(
        claim_fixture(
            state=state,
            frequency_code=frequency_code,
            lines=[line_fixture(appointment_id=_APPOINTMENT_ID)],
        )
    )


def _priced_client(payments: _FakePayments, claims: _FakeClaims) -> TestClient:
    return _client(
        payments,
        _FakePatients(rate_cents=9000),
        appointments=_FakeAppointments(_appointment()),
        claims=claims,
    )


class TestNoClientRateOnAClaimedVisit:
    @pytest.mark.parametrize("state", ["submitted", "paid", "denied"])
    def test_the_preview_has_no_amount(self, state: str) -> None:
        client = _priced_client(_FakePayments(_stored_card()), _claims(state))
        response = client.get(f"{_CHART}/charge-amount", params=_VISIT)
        assert response.status_code == 200
        assert response.json()["amount_cents"] is None

    def test_a_charge_with_no_amount_is_refused(self) -> None:
        payments = _FakePayments(_stored_card())
        client = _priced_client(payments, _claims("paid"))
        response = client.post(f"{_CHART}/charges", json=_VISIT)
        assert response.status_code == 422
        assert "No rate is set" in response.json()["detail"]

    def test_a_typed_amount_still_charges(self, monkeypatch: pytest.MonkeyPatch) -> None:
        payments = _FakePayments(_stored_card())
        client = _priced_client(payments, _claims("paid"))
        _charge_transport(monkeypatch, 200, {"id": _PI_ID, "status": "succeeded"})
        response = client.post(f"{_CHART}/charges", json={**_VISIT, "amount_cents": 4000})
        assert response.status_code == 200, response.text
        assert response.json()["amount_cents"] == 4000

    @pytest.mark.parametrize(("state", "frequency_code"), [("draft", "1"), ("submitted", "8")])
    def test_a_draft_or_void_keeps_the_client_rate(self, state: str, frequency_code: str) -> None:
        client = _priced_client(_FakePayments(_stored_card()), _claims(state, frequency_code))
        response = client.get(f"{_CHART}/charge-amount", params=_VISIT)
        assert response.json()["amount_cents"] == 9000


def _row(kind: str, amount_cents: int, **fields: object) -> PatientCharge:
    return PatientCharge(
        id=f"{kind}-{amount_cents}",
        patient_id=_PATIENT_ID,
        kind=kind,
        amount_cents=amount_cents,
        currency="usd",
        status="failed" if kind == "session" else "succeeded",
        created_by_user_id="user-1",
        created_at=datetime.now(UTC),
        **fields,  # type: ignore[arg-type]
    )


class TestHasInsuredPart:
    def test_a_cleared_balance_has_none(self) -> None:
        ledger = [_row("patient_resp", 500), _row("write_off", 500, write_off_reason="error")]
        assert has_insured_part(ledger, set()) is False

    def test_a_paid_bill_on_a_claimed_visit_is_not_owing(self) -> None:
        paid = _row("session", 500, appointment_id=_APPOINTMENT_ID).model_copy(
            update={"status": "succeeded", "method": "card"}
        )
        ledger = [paid, _row("session", 300)]
        assert has_insured_part(ledger, {_APPOINTMENT_ID}) is False

    def test_claimed_visits_skips_the_lookup_with_no_visits(self) -> None:
        claims = _claims("submitted")
        assert claimed_visits(claims, []) == set()  # type: ignore[arg-type]
        assert claims.asked_for == []
