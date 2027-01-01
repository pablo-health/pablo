# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Unit tests for write-offs (``app.routes.patient_write_offs``).

These cover the behaviours that keep a write-off from being an unlogged
discount:

* the reason must be one of the fixed set the CHECK constraint enforces;
* ``courtesy`` is refused unless the practice's billing profile has opted
  in, and ``small_balance`` is refused unless the balance is at or under the
  practice's own threshold;
* the amount can never exceed the client's balance;
* a successful write-off lands a ``write_off`` row with its reason and note,
  and a disclosure-grade audit event carrying the actor, the reason, the
  amount and the claim ids behind the balance — never a diagnosis or a
  payer's member id;
* a balance a claim produced is written off only for hardship, a failed
  collection or an error, by a practice admin recorded as its approver;
* an unseen client is 404, never 403.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from app.auth.service import require_baa_acceptance
from app.models import User
from app.models.coverage import PatientCoverage, Payer
from app.models.patient import Patient
from app.models.payments import PatientCharge
from app.payments.balance import patient_balance
from app.permissions import clinician_roles
from app.repositories import (
    get_appointment_repository,
    get_appointment_type_repository,
    get_claim_repository,
    get_patient_coverage_repository,
    get_patient_payment_repository,
    get_patient_repository,
    get_payer_repository,
)
from app.repositories.audit import InMemoryAuditRepository
from app.repositories.claims import InMemoryClaimRepository
from app.repositories.patient_payment import WriteOffExceedsBalanceError
from app.routes import patient_write_offs
from app.routes.claim_access import get_billing_client_reader
from app.routes.patient_write_offs import WriteOffPolicy, get_write_off_policy
from app.services import AuditService, get_audit_service
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.billing_client_fakes import billing_reader_over
from tests.claims_fixtures import claim as claim_fixture
from tests.claims_fixtures import line as line_fixture
from tests.test_patient_payments import (
    _FakeAppointments,
    _FakeAppointmentTypes,
    _paid_charge_kinds,
)

_USER_ID = "user-1"
_PATIENT_ID = "11111111-1111-4111-8111-111111111111"
_OTHER_PATIENT_ID = "22222222-2222-4222-8222-222222222222"
_CLAIM_ID = "claim-1"


class _FakePatients:
    def __init__(self, *, visible: bool = True) -> None:
        self.visible = visible
        self.patient = Patient(
            id=_PATIENT_ID,
            first_name="A",
            last_name="B",
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )

    def get(self, patient_id: str, user_id: str) -> Patient | None:
        if not self.visible or patient_id != _PATIENT_ID or user_id != _USER_ID:
            return None
        return self.patient


class _FakePayments:
    """In-memory ledger, seeded with whatever rows a test wants outstanding."""

    def __init__(self, charges: list[PatientCharge] | None = None) -> None:
        self.charges: list[PatientCharge] = charges or []
        self._next_id = 0

    def list_charges(self, patient_id: str) -> list[PatientCharge]:
        return [c for c in self.charges if c.patient_id == patient_id]

    def add_ledger_row(
        self,
        *,
        patient_id: str,
        kind: str,
        amount_cents: int,
        currency: str,
        user_id: str,
        appointment_id: str | None = None,
        claim_id: str | None = None,
        write_off_reason: str | None = None,
        note: str | None = None,
        method: str | None = None,
        payment_reference: str | None = None,
        insured_balance: bool = False,
        approved_by: str | None = None,
    ) -> PatientCharge:
        self._next_id += 1
        charge = PatientCharge(
            id=f"charge-{self._next_id}",
            patient_id=patient_id,
            appointment_id=appointment_id,
            kind=kind,
            claim_id=claim_id,
            write_off_reason=write_off_reason,
            insured_balance=insured_balance,
            approved_by=approved_by,
            note=note,
            method=method,
            payment_reference=payment_reference,
            amount_cents=amount_cents,
            currency=currency,
            status="succeeded",
            created_by_user_id=user_id,
            created_at=datetime.now(UTC),
        )
        self.charges.append(charge)
        return charge

    def add_write_off(
        self,
        *,
        patient_id: str,
        amount_cents: int,
        user_id: str,
        reason: str,
        note: str | None,
        insured_balance: bool = False,
        approved_by: str | None = None,
    ) -> PatientCharge:
        balance_cents = patient_balance(self.list_charges(patient_id)).balance_cents
        if amount_cents > balance_cents:
            raise WriteOffExceedsBalanceError(
                patient_id, amount_cents=amount_cents, balance_cents=balance_cents
            )
        return self.add_ledger_row(
            patient_id=patient_id,
            kind="write_off",
            amount_cents=amount_cents,
            currency="usd",
            user_id=user_id,
            write_off_reason=reason,
            note=note,
            insured_balance=insured_balance,
            approved_by=approved_by,
        )

    def paid_charge_kinds(self, appointment_ids: list[str]) -> dict[str, set[str]]:
        return _paid_charge_kinds(self.charges, appointment_ids)

    def balance_cents(self, patient_id: str) -> int:
        return patient_balance(self.list_charges(patient_id)).balance_cents

    def write_offs(self, patient_id: str) -> list[PatientCharge]:
        return [c for c in self.list_charges(patient_id) if c.kind == "write_off"]


def _user() -> User:
    return User(
        id=_USER_ID,
        email="therapist@example.com",
        name="Test Therapist",
        created_at=datetime.now(UTC),
        baa_accepted_at=datetime.now(UTC),
        baa_version="2024-01-01",
    )


def _owed_row(
    amount_cents: int,
    *,
    kind: str = "session",
    claim_id: str | None = None,
    appointment_id: str | None = None,
) -> PatientCharge:
    """A bill: self-pay by default, a payer's patient share with ``kind="patient_resp"``."""
    return PatientCharge(
        id="owed-1",
        patient_id=_PATIENT_ID,
        appointment_id=appointment_id,
        kind=kind,
        claim_id=claim_id,
        amount_cents=amount_cents,
        currency="usd",
        # A declined session attempt: still the bill, nothing collected.
        status="succeeded" if kind == "patient_resp" else "failed",
        created_by_user_id=_USER_ID,
        created_at=datetime.now(UTC),
    )


class _FakeCoverage:
    """One client's active coverage, or none — which is private pay."""

    def __init__(self, coverage: PatientCoverage | None = None) -> None:
        self.coverage = coverage

    def get_active(self, patient_id: str) -> PatientCoverage | None:
        if self.coverage is not None and self.coverage.patient_id == patient_id:
            return self.coverage
        return None


class _FakePayers:
    """The practice's payers by row id."""

    def __init__(self, payer: Payer | None = None) -> None:
        self.payer = payer

    def get(self, payer_row_id: str) -> Payer | None:
        if self.payer is not None and self.payer.id == payer_row_id:
            return self.payer
        return None


def _client(
    payments: _FakePayments,
    patients: _FakePatients,
    *,
    policy: WriteOffPolicy | None = None,
    audit: AuditService | None = None,
    coverage: _FakeCoverage | None = None,
    payers: _FakePayers | None = None,
    appointments: _FakeAppointments | None = None,
    appointment_types: _FakeAppointmentTypes | None = None,
    claims: InMemoryClaimRepository | None = None,
) -> tuple[TestClient, AuditService]:
    app = FastAPI()
    app.include_router(patient_write_offs.router)
    app.dependency_overrides[require_baa_acceptance] = _user
    app.dependency_overrides[get_patient_payment_repository] = lambda: payments
    app.dependency_overrides[get_patient_repository] = lambda: patients
    app.dependency_overrides[get_billing_client_reader] = lambda: billing_reader_over(
        patients, _USER_ID
    )
    app.dependency_overrides[get_patient_coverage_repository] = lambda: coverage or _FakeCoverage()
    app.dependency_overrides[get_payer_repository] = lambda: payers or _FakePayers()
    app.dependency_overrides[get_write_off_policy] = lambda: policy or WriteOffPolicy()
    app.dependency_overrides[get_appointment_repository] = lambda: (
        appointments or _FakeAppointments()
    )
    app.dependency_overrides[get_appointment_type_repository] = lambda: (
        appointment_types or _FakeAppointmentTypes()
    )
    app.dependency_overrides[get_claim_repository] = lambda: claims or InMemoryClaimRepository()
    audit_service = audit or AuditService(InMemoryAuditRepository())
    app.dependency_overrides[get_audit_service] = lambda: audit_service
    return TestClient(app, raise_server_exceptions=False), audit_service


def _write_off(
    client: TestClient, *, amount_cents: int, reason: str, note: str | None = None
) -> Any:
    body: dict[str, Any] = {"amount_cents": amount_cents, "reason": reason}
    if note is not None:
        body["note"] = note
    return client.post(f"/api/patients/{_PATIENT_ID}/write-offs", json=body)


def _assert_written_off(
    payments: _FakePayments, response: Any, *, amount_cents: int, reason: str, remaining: int
) -> None:
    """A 200 that landed exactly one ``write_off`` row and moved the balance by it."""
    assert response.status_code == 200, response.json()
    assert response.json()["amount_cents"] == amount_cents
    assert response.json()["write_off_reason"] == reason
    rows = payments.write_offs(_PATIENT_ID)
    assert [(r.amount_cents, r.write_off_reason) for r in rows] == [(amount_cents, reason)]
    assert payments.balance_cents(_PATIENT_ID) == remaining


def _assert_refused(payments: _FakePayments, response: Any, *, status: int, balance: int) -> None:
    """A refusal that wrote nothing: no ``write_off`` row, balance untouched."""
    assert response.status_code == status, response.json()
    assert payments.write_offs(_PATIENT_ID) == []
    assert payments.balance_cents(_PATIENT_ID) == balance


class TestAccess:
    def test_foreign_client_is_404_not_403(self) -> None:
        client, _ = _client(_FakePayments([_owed_row(1000)]), _FakePatients(visible=False))
        response = _write_off(client, amount_cents=500, reason="hardship")
        assert response.status_code == 404

    def test_unknown_client_id_is_404(self) -> None:
        client, _ = _client(_FakePayments(), _FakePatients())
        response = client.post(
            f"/api/patients/{_OTHER_PATIENT_ID}/write-offs",
            json={"amount_cents": 500, "reason": "hardship"},
        )
        assert response.status_code == 404


@pytest.fixture
def as_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    """The caller is a practice admin (the suite's default clinician is not)."""
    monkeypatch.setattr(clinician_roles, "caller_is_owner_or_admin", lambda _user: True)


class TestReasonSet:
    def test_unknown_reason_is_422(self) -> None:
        client, _ = _client(_FakePayments([_owed_row(1000)]), _FakePatients())
        response = _write_off(client, amount_cents=500, reason="because")
        assert response.status_code == 422

    @pytest.mark.parametrize("reason", ["hardship", "error"])
    def test_ungated_reasons_are_allowed(self, reason: str) -> None:
        payments = _FakePayments([_owed_row(1000)])
        client, _ = _client(payments, _FakePatients())
        response = _write_off(client, amount_cents=500, reason=reason)
        _assert_written_off(payments, response, amount_cents=500, reason=reason, remaining=500)


class TestCourtesyPolicy:
    def test_refused_when_policy_disallows(self) -> None:
        payments = _FakePayments([_owed_row(1000)])
        client, _ = _client(
            payments, _FakePatients(), policy=WriteOffPolicy(allow_courtesy_writeoffs=False)
        )
        response = _write_off(client, amount_cents=500, reason="courtesy")
        _assert_refused(payments, response, status=403, balance=1000)

    def test_allowed_when_policy_permits(self) -> None:
        payments = _FakePayments([_owed_row(1000)])
        client, _ = _client(
            payments, _FakePatients(), policy=WriteOffPolicy(allow_courtesy_writeoffs=True)
        )
        response = _write_off(client, amount_cents=500, reason="courtesy")
        _assert_written_off(payments, response, amount_cents=500, reason="courtesy", remaining=500)


class TestSmallBalancePolicy:
    def test_refused_above_threshold(self) -> None:
        payments = _FakePayments([_owed_row(10_000)])
        client, _ = _client(
            payments, _FakePatients(), policy=WriteOffPolicy(small_balance_cents=500)
        )
        response = _write_off(client, amount_cents=500, reason="small_balance")
        _assert_refused(payments, response, status=403, balance=10_000)

    def test_allowed_at_or_under_threshold(self) -> None:
        payments = _FakePayments([_owed_row(500)])
        client, _ = _client(
            payments, _FakePatients(), policy=WriteOffPolicy(small_balance_cents=500)
        )
        response = _write_off(client, amount_cents=500, reason="small_balance")
        _assert_written_off(
            payments, response, amount_cents=500, reason="small_balance", remaining=0
        )


class TestSmallBalanceNeedsAKnownBalance:
    """ "Not worth chasing" is a judgement about an amount, so it needs the amount.

    For a client whose payer settles through a billing service, the ledger is
    short by whatever the 835 would have added. Short in exactly the direction
    that makes this write-off look allowed: a four-hundred-dollar debt whose
    remittance never reached us reads as nothing and sails under a five-dollar
    threshold.
    """

    def _insured(self, *, enroll_remittance: bool) -> dict[str, Any]:
        now = datetime.now(UTC)
        return {
            "coverage": _FakeCoverage(
                PatientCoverage(
                    id="cov-1",
                    patient_id=_PATIENT_ID,
                    payer_id="payer-1",
                    member_id="123456789",
                    created_at=now,
                    updated_at=now,
                )
            ),
            "payers": _FakePayers(
                Payer(
                    id="payer-1",
                    name="Aetna",
                    payer_id="60054",
                    enroll_remittance=enroll_remittance,
                    created_at=now,
                    updated_at=now,
                )
            ),
        }

    def test_refused_when_the_remittances_go_elsewhere(self) -> None:
        payments = _FakePayments([_owed_row(400)])
        client, _ = _client(
            payments,
            _FakePatients(),
            policy=WriteOffPolicy(small_balance_cents=500),
            **self._insured(enroll_remittance=False),
        )

        response = _write_off(client, amount_cents=400, reason="small_balance")

        _assert_refused(payments, response, status=403, balance=400)
        assert "isn't known here" in response.json()["detail"]

    def test_allowed_when_the_remittances_come_to_us(self) -> None:
        payments = _FakePayments([_owed_row(400)])
        client, _ = _client(
            payments,
            _FakePatients(),
            policy=WriteOffPolicy(small_balance_cents=500),
            **self._insured(enroll_remittance=True),
        )

        response = _write_off(client, amount_cents=400, reason="small_balance")

        _assert_written_off(
            payments, response, amount_cents=400, reason="small_balance", remaining=0
        )

    def test_the_other_reasons_are_untouched(self) -> None:
        """Hardship and error judge the write-off, not the size of the debt.

        And the amount-versus-balance cap needs no guard either: a short
        balance only ever makes it too strict, which is the safe direction.
        """
        payments = _FakePayments([_owed_row(400)])
        client, _ = _client(payments, _FakePatients(), **self._insured(enroll_remittance=False))

        response = _write_off(client, amount_cents=400, reason="hardship")

        _assert_written_off(payments, response, amount_cents=400, reason="hardship", remaining=0)


class TestAmountVsBalance:
    def test_amount_over_balance_is_422(self) -> None:
        payments = _FakePayments([_owed_row(1000)])
        client, _ = _client(payments, _FakePatients())
        response = _write_off(client, amount_cents=1001, reason="hardship")
        _assert_refused(payments, response, status=422, balance=1000)
        assert response.json()["detail"] == "A write-off cannot exceed the client's balance."

    def test_amount_equal_to_balance_is_allowed(self) -> None:
        payments = _FakePayments([_owed_row(1000)])
        client, _ = _client(payments, _FakePatients())
        response = _write_off(client, amount_cents=1000, reason="hardship")
        _assert_written_off(payments, response, amount_cents=1000, reason="hardship", remaining=0)

    def test_a_second_write_off_is_held_to_the_balance_the_first_left(self) -> None:
        """What the lock buys on Postgres, stated against the in-memory ledger."""
        payments = _FakePayments([_owed_row(1000)])
        client, _ = _client(payments, _FakePatients())
        assert _write_off(client, amount_cents=700, reason="hardship").status_code == 200
        response = _write_off(client, amount_cents=700, reason="hardship")
        assert response.status_code == 422
        assert sum(r.amount_cents for r in payments.write_offs(_PATIENT_ID)) == 700
        assert payments.balance_cents(_PATIENT_ID) == 300


class TestSuccess:
    def test_writes_a_ledger_row_with_reason_and_note(self) -> None:
        payments = _FakePayments([_owed_row(1000)])
        client, _ = _client(payments, _FakePatients())
        response = _write_off(
            client, amount_cents=400, reason="hardship", note="agreed on a payment plan"
        )
        assert response.status_code == 200
        body = response.json()
        assert body["kind"] == "write_off"
        assert body["write_off_reason"] == "hardship"
        assert body["note"] == "agreed on a payment plan"
        assert body["amount_cents"] == 400
        row = payments.charges[-1]
        assert row.kind == "write_off"
        assert row.write_off_reason == "hardship"

    def test_audits_actor_reason_amount_and_claim_ids(self, as_admin: None) -> None:
        payments = _FakePayments([_owed_row(1000, kind="patient_resp", claim_id=_CLAIM_ID)])
        audit = AuditService(InMemoryAuditRepository())
        client, audit_service = _client(payments, _FakePatients(), audit=audit)
        response = _write_off(client, amount_cents=400, reason="hardship", note="lost their job")
        assert response.status_code == 200

        logged = audit_service._repo.list_for_user(_USER_ID)
        entry = next(e for e in logged if e.action == "patient_write_off_created")
        assert entry.patient_id is None or entry.resource_id == _PATIENT_ID
        assert entry.changes["reason"] == "hardship"
        assert entry.changes["amount_cents"] == 400
        assert entry.changes["claim_ids"] == [_CLAIM_ID]
        assert entry.changes["insured_balance"] is True
        assert "lost their job" not in str(entry.changes)
        # No PHI — a member id, diagnosis or name never has a home in this
        # payload's keys or values.
        assert "diagnosis" not in entry.changes
        assert "member_id" not in entry.changes


_VISIT_ID = "33333333-3333-4333-8333-333333333333"


def _claims_on_visit(*, frequency_code: str = "1", state: str = "submitted") -> Any:
    claims = InMemoryClaimRepository()
    claims.create(
        claim_fixture(
            id=_CLAIM_ID,
            state=state,
            frequency_code=frequency_code,
            lines=[line_fixture(claim_id=_CLAIM_ID, appointment_id=_VISIT_ID)],
        )
    )
    return claims


def _resp_row(amount_cents: int) -> PatientCharge:
    return _owed_row(amount_cents, kind="patient_resp", claim_id=_CLAIM_ID)


class TestInsuredBalance:
    """A balance a claim produced: no standing setting waives it, and an admin approves it."""

    @pytest.mark.usefixtures("as_admin")
    def test_courtesy_is_refused_even_with_courtesy_on(self) -> None:
        payments = _FakePayments([_resp_row(1000)])
        client, _ = _client(
            payments, _FakePatients(), policy=WriteOffPolicy(allow_courtesy_writeoffs=True)
        )
        response = _write_off(client, amount_cents=500, reason="courtesy", note="regular")
        _assert_refused(payments, response, status=403, balance=1000)
        assert "insurance claim" in response.json()["detail"]

    @pytest.mark.usefixtures("as_admin")
    def test_small_balance_is_refused_even_under_the_threshold(self) -> None:
        payments = _FakePayments([_resp_row(300)])
        client, _ = _client(
            payments, _FakePatients(), policy=WriteOffPolicy(small_balance_cents=500)
        )
        response = _write_off(client, amount_cents=300, reason="small_balance")
        _assert_refused(payments, response, status=403, balance=300)

    @pytest.mark.usefixtures("as_admin")
    @pytest.mark.parametrize("reason", ["hardship", "failed_collection"])
    @pytest.mark.parametrize("note", [None, "   "])
    def test_hardship_and_failed_collection_need_a_note(
        self, reason: str, note: str | None
    ) -> None:
        payments = _FakePayments([_resp_row(1000)])
        client, _ = _client(payments, _FakePatients())
        response = _write_off(client, amount_cents=500, reason=reason, note=note)
        _assert_refused(payments, response, status=422, balance=1000)
        assert "Add a note" in response.json()["detail"]

    def test_a_clinician_who_is_not_an_admin_is_refused(self) -> None:
        payments = _FakePayments([_resp_row(1000)])
        client, _ = _client(payments, _FakePatients())
        response = _write_off(client, amount_cents=500, reason="hardship", note="lost work")
        _assert_refused(payments, response, status=403, balance=1000)
        assert "practice admin" in response.json()["detail"]

    @pytest.mark.usefixtures("as_admin")
    @pytest.mark.parametrize(
        ("reason", "note"),
        [
            ("hardship", "lost work"),
            ("failed_collection", "three statements sent"),
            ("error", None),
        ],
    )
    def test_an_admin_is_recorded_as_the_approver(self, reason: str, note: str | None) -> None:
        payments = _FakePayments([_resp_row(1000)])
        client, _ = _client(payments, _FakePatients())
        response = _write_off(client, amount_cents=1000, reason=reason, note=note)
        _assert_written_off(payments, response, amount_cents=1000, reason=reason, remaining=0)
        row = payments.write_offs(_PATIENT_ID)[0]
        assert (row.insured_balance, row.approved_by, row.note) == (True, _USER_ID, note)

    @pytest.mark.usefixtures("as_admin")
    def test_a_balance_mixing_self_pay_and_insured_parts_is_insured(self) -> None:
        mixed = [_owed_row(800), _resp_row(200).model_copy(update={"id": "owed-2"})]
        payments = _FakePayments(mixed)
        client, _ = _client(
            payments, _FakePatients(), policy=WriteOffPolicy(allow_courtesy_writeoffs=True)
        )
        response = _write_off(client, amount_cents=500, reason="courtesy")
        _assert_refused(payments, response, status=403, balance=1000)

    def test_a_settled_patient_responsibility_leaves_the_rest_self_pay(self) -> None:
        settled = _resp_row(200).model_copy(update={"id": "owed-2", "settled_by_charge_id": "paid"})
        payment = _owed_row(200).model_copy(
            update={"id": "paid", "kind": "payment", "status": "succeeded", "method": "cash"}
        )
        payments = _FakePayments([_owed_row(800), settled, payment])
        client, _ = _client(
            payments, _FakePatients(), policy=WriteOffPolicy(allow_courtesy_writeoffs=True)
        )
        response = _write_off(client, amount_cents=500, reason="courtesy")
        _assert_written_off(payments, response, amount_cents=500, reason="courtesy", remaining=300)
        assert payments.write_offs(_PATIENT_ID)[0].insured_balance is False

    def test_a_bill_on_a_visit_with_a_live_claim_is_insured(self) -> None:
        payments = _FakePayments([_owed_row(1000, appointment_id=_VISIT_ID)])
        client, _ = _client(
            payments,
            _FakePatients(),
            policy=WriteOffPolicy(allow_courtesy_writeoffs=True),
            claims=_claims_on_visit(),
        )
        response = _write_off(client, amount_cents=500, reason="courtesy")
        _assert_refused(payments, response, status=403, balance=1000)

    def test_after_an_insured_write_off_a_later_self_pay_bill_is_not_insured(self) -> None:
        claimed = _owed_row(1000, appointment_id=_VISIT_ID)
        cleared = _owed_row(1000).model_copy(
            update={
                "id": "off-1",
                "kind": "write_off",
                "write_off_reason": "hardship",
                "insured_balance": True,
                "approved_by": _USER_ID,
                "status": "succeeded",
            }
        )
        later = _owed_row(500, appointment_id="v2").model_copy(update={"id": "owed-2"})
        payments = _FakePayments([claimed, cleared, later])
        client, _ = _client(
            payments,
            _FakePatients(),
            policy=WriteOffPolicy(allow_courtesy_writeoffs=True),
            claims=_claims_on_visit(),
        )
        response = _write_off(client, amount_cents=500, reason="courtesy")
        assert response.status_code == 200, response.json()
        row = payments.write_offs(_PATIENT_ID)[-1]
        assert (row.write_off_reason, row.insured_balance) == ("courtesy", False)
        assert payments.balance_cents(_PATIENT_ID) == 0

    def test_a_voided_claim_leaves_the_visit_self_pay(self) -> None:
        payments = _FakePayments([_owed_row(1000, appointment_id=_VISIT_ID)])
        client, _ = _client(
            payments,
            _FakePatients(),
            policy=WriteOffPolicy(allow_courtesy_writeoffs=True),
            claims=_claims_on_visit(frequency_code="8"),
        )
        response = _write_off(client, amount_cents=500, reason="courtesy")
        _assert_written_off(payments, response, amount_cents=500, reason="courtesy", remaining=500)


class TestFailedCollectionOnSelfPay:
    def test_needs_a_note(self) -> None:
        payments = _FakePayments([_owed_row(1000)])
        client, _ = _client(payments, _FakePatients())
        response = _write_off(client, amount_cents=500, reason="failed_collection")
        _assert_refused(payments, response, status=422, balance=1000)

    def test_with_a_note_any_clinician_may_write_it_off(self) -> None:
        payments = _FakePayments([_owed_row(1000)])
        client, _ = _client(payments, _FakePatients())
        response = _write_off(
            client, amount_cents=500, reason="failed_collection", note="two letters, no reply"
        )
        _assert_written_off(
            payments, response, amount_cents=500, reason="failed_collection", remaining=500
        )
        row = payments.write_offs(_PATIENT_ID)[0]
        assert (row.insured_balance, row.approved_by) == (False, None)
