# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""One session or copay charge in flight per visit, on the real charge route under RLS.

A charge is written ``pending`` before the processor is called, and a call
that times out leaves it there while the money may already have moved. A
second charge on that visit must be refused before the processor is touched,
by the route's check for the ordinary retry and by the unique index for two
requests that both pass the check. A declined row never blocks.

Run: ``make test-integration``.
"""

from __future__ import annotations

import importlib.util
import itertools
import os
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text

from tests_integration.api.test_coverage import _scoped
from tests_integration.api.test_patient_clinicians_routes import (  # noqa: F401 — fixtures
    _A,
    _B,
    _CLINICIANS,
    _OWNER,
    tenant_schema,
    x,
)
from tests_integration.api.test_practice_overview_routes import _claim

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_RATE_CENTS = 15000
#: Days back for each visit: A's calendar refuses overlapping bookings.
_VISIT_DAYS = itertools.count(1)
_INDEX = "ux_patient_charges_one_pending_visit_charge"
_REVISION = (
    Path(__file__).resolve().parents[2]
    / "alembic/versions/c5d2e8a1f3b7_one_pending_charge_per_visit.py"
)


class _Processor:
    """Counts every call that could move money, and succeeds or declines as told."""

    kind = "stripe"

    def __init__(self) -> None:
        self.creates = 0
        self.succeed = True
        self.create_fails = False
        self._lock = threading.Lock()

    def create_charge(self, _credentials: object, _charge: object) -> str:
        from fastapi import HTTPException

        with self._lock:
            self.creates += 1
            if self.create_fails:
                raise HTTPException(502, detail="The card processor could not be reached.")
            return f"pi_{uuid.uuid4().hex}"

    def confirm_charge(self, _credentials: object, _payment_id: str, **_kw: Any) -> Any:
        from app.payments.processor import ChargeAttempt

        if self.succeed:
            return ChargeAttempt(succeeded=True, detail=None)
        return ChargeAttempt(succeeded=False, detail="card_declined")


@pytest.fixture
def processor(acting: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> _Processor:
    from app.payments.provider import PaymentCredentials
    from app.routes import patient_payments

    acting["id"] = _A
    fake = _Processor()
    stub = SimpleNamespace(credentials_for_practice=lambda _pid: PaymentCredentials("sk_test"))
    monkeypatch.setattr(patient_payments, "get_payment_credential_provider", lambda: stub)
    monkeypatch.setattr(patient_payments, "_require_processor", lambda _credentials: fake)
    return fake


@pytest.fixture
def visit(engine: Engine, tenant_schema: str, x: str) -> str:  # noqa: F811
    """A visit of A's with client x, who has a rate and a card on file."""
    appointment_id = str(uuid.uuid4())
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(days=next(_VISIT_DAYS))
    with engine.begin() as conn:
        _scoped(conn, tenant_schema, _A)
        conn.execute(
            text("UPDATE patients SET rate_cents = :r WHERE id = CAST(:p AS uuid)"),
            {"r": _RATE_CENTS, "p": x},
        )
        conn.execute(
            text(
                "INSERT INTO appointments (id, user_id, patient_id, title, start_at, end_at, "
                "duration_minutes, status, session_type, is_exception, reminder_24h_sent, "
                "reminder_1h_sent, created_at) VALUES (CAST(:id AS uuid), CAST(:u AS uuid), "
                "CAST(:p AS uuid), 'Session', :start, :end, 50, 'completed', 'individual', "
                "false, false, false, now())"
            ),
            {
                "id": appointment_id,
                "u": _A,
                "p": x,
                "start": start,
                "end": start + timedelta(minutes=50),
            },
        )
        conn.execute(
            text(
                "INSERT INTO patient_payment_methods (id, patient_id, stripe_customer_id, "
                "stripe_payment_method_id, card_brand, card_last4, card_exp_month, "
                "card_exp_year, created_by_user_id, created_at) VALUES (:id, CAST(:p AS uuid), "
                "'cus_test', 'pm_test', 'visa', '4242', 12, 2030, :u, now())"
            ),
            {"id": uuid.uuid4().hex, "p": x, "u": _A},
        )
    return appointment_id


def _seed_charge(
    engine: Engine,
    schema: str,
    patient: str,
    visit: str | None,
    status: str,
    kind: str = "session",
) -> None:
    with engine.begin() as conn:
        _scoped(conn, schema, _A)
        conn.execute(
            text(
                "INSERT INTO patient_charges (id, patient_id, appointment_id, kind, amount_cents, "
                "currency, status, method, created_by_user_id, created_at) VALUES (:id, "
                "CAST(:p AS uuid), CAST(:v AS uuid), :k, :a, 'usd', :s, :m, :u, now())"
            ),
            {
                "id": uuid.uuid4().hex,
                "k": kind,
                "p": patient,
                "v": visit,
                "a": _RATE_CENTS,
                "s": status,
                "m": None if kind == "patient_resp" else "card",
                "u": _A,
            },
        )


def _session_statuses(engine: Engine, schema: str, visit: str) -> list[str]:
    with engine.begin() as conn:
        _scoped(conn, schema, _A)
        return list(
            conn.execute(
                text(
                    "SELECT status FROM patient_charges WHERE appointment_id = CAST(:v AS uuid) "
                    "ORDER BY created_at, id"
                ),
                {"v": visit},
            ).scalars()
        )


def _charge(api: TestClient, patient: str, visit: str, kind: str = "session") -> Any:
    return api.post(
        f"/api/patients/{patient}/charges", json={"appointment_id": visit, "kind": kind}
    )


class TestChargeRoute:
    @pytest.mark.parametrize(("held", "asked"), [("session", "session"), ("copay", "session")])
    def test_a_pending_charge_refuses_a_second_without_calling_the_processor(
        self,
        api: TestClient,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        x: str,  # noqa: F811
        visit: str,
        processor: _Processor,
        held: str,
        asked: str,
    ) -> None:
        _seed_charge(engine, tenant_schema, x, visit, "pending", held)

        response = _charge(api, x, visit, asked)

        assert response.status_code == 409, response.text
        assert "already being processed" in response.json()["detail"]
        assert processor.creates == 0
        assert _session_statuses(engine, tenant_schema, visit) == ["pending"]

    def test_two_requests_at_once_reach_the_processor_once(
        self,
        api: TestClient,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        x: str,  # noqa: F811
        visit: str,
        processor: _Processor,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Both pass the route's check before either inserts; only the index is left."""
        from app.routes import patient_payments

        both_checked = threading.Barrier(2, timeout=30)
        check = patient_payments._visit_charge_in_flight

        def check_together(ledger: list[Any], appointment_id: str) -> bool:
            answer = check(ledger, appointment_id)
            both_checked.wait()
            return answer

        monkeypatch.setattr(patient_payments, "_visit_charge_in_flight", check_together)
        codes: list[int] = []

        def post() -> None:
            codes.append(_charge(api, x, visit).status_code)

        threads = [threading.Thread(target=post) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

        assert sorted(codes) == [200, 409]
        assert processor.creates == 1
        assert _session_statuses(engine, tenant_schema, visit) == ["succeeded"]

    def test_a_declined_charge_can_be_retried(
        self,
        api: TestClient,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        x: str,  # noqa: F811
        visit: str,
        processor: _Processor,
    ) -> None:
        processor.succeed = False
        declined = _charge(api, x, visit)
        assert declined.status_code == 200, declined.text
        assert declined.json()["status"] == "failed"

        processor.succeed = True
        retried = _charge(api, x, visit)

        assert retried.status_code == 200, retried.text
        assert retried.json()["status"] == "succeeded"
        assert processor.creates == 2
        assert _session_statuses(engine, tenant_schema, visit) == ["failed", "succeeded"]

    def test_a_create_that_fails_does_not_lock_the_visit(
        self,
        api: TestClient,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        x: str,  # noqa: F811
        visit: str,
        processor: _Processor,
    ) -> None:
        """No intent id was recorded, so no confirm ran and no webhook will ever name the row."""
        processor.create_fails = True
        first = _charge(api, x, visit)
        assert first.status_code == 502, first.text
        assert _session_statuses(engine, tenant_schema, visit) == ["failed"]

        processor.create_fails = False
        retried = _charge(api, x, visit)

        assert retried.status_code == 200, retried.text
        assert processor.creates == 2
        assert _session_statuses(engine, tenant_schema, visit) == ["failed", "succeeded"]

    def test_a_typed_amount_settles_a_visit_with_no_rate(
        self,
        api: TestClient,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        x: str,  # noqa: F811
        visit: str,
        processor: _Processor,
    ) -> None:
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            conn.execute(
                text("UPDATE patients SET rate_cents = NULL WHERE id = CAST(:p AS uuid)"),
                {"p": x},
            )
        typed = {"appointment_id": visit, "amount_cents": 9000}

        first = api.post(f"/api/patients/{x}/charges", json=typed)
        second = api.post(f"/api/patients/{x}/charges", json=typed)

        assert first.status_code == 200, first.text
        assert second.status_code == 409, second.text
        assert second.json()["detail"] == "This visit has already been paid."
        assert processor.creates == 1
        assert _session_statuses(engine, tenant_schema, visit) == ["succeeded"]

    @pytest.mark.parametrize(("who", "preview"), [(_A, 15000), (_B, None)])
    def test_a_type_fee_the_caller_cannot_read_still_refuses_a_typed_amount(
        self,
        api: TestClient,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        x: str,  # noqa: F811
        visit: str,
        processor: _Processor,
        acting: dict[str, str],
        who: str,
        preview: int | None,
    ) -> None:
        """The rate is A's type fee; B co-treats, cannot read A's type, and must not settle."""
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            conn.execute(
                text("UPDATE patients SET rate_cents = NULL WHERE id = CAST(:p AS uuid)"),
                {"p": x},
            )
            type_id = conn.execute(
                text(
                    "INSERT INTO appointment_types (id, user_id, name, default_fee_cents) "
                    "VALUES (gen_random_uuid(), CAST(:u AS uuid), :n, :fee) RETURNING id"
                ),
                {"u": _A, "n": f"Intake {visit[:8]}", "fee": _RATE_CENTS},
            ).scalar_one()
            conn.execute(
                text(
                    "UPDATE appointments SET appointment_type_id = :t WHERE id = CAST(:v AS uuid)"
                ),
                {"t": type_id, "v": visit},
            )
        granted = api.put(f"/api/patients/{x}/clinicians/{_B}", json={"role": "co_treating"})
        assert granted.status_code == 200, granted.text
        acting["id"] = who

        amount = api.get(f"/api/patients/{x}/charge-amount", params={"appointment_id": visit})
        typed = api.post(
            f"/api/patients/{x}/charges", json={"appointment_id": visit, "amount_cents": 9000}
        )

        assert amount.status_code == 200, amount.text
        assert amount.json()["amount_cents"] == preview
        assert amount.json()["rate_hidden"] is (preview is None)
        assert typed.status_code == 422, typed.text
        assert processor.creates == 0
        assert _session_statuses(engine, tenant_schema, visit) == []


class TestAVisitIdInAnotherCase:
    """Postgres reads a uuid back lowercase, so an uppercase id would miss every dict it keys."""

    def test_a_paid_visit_is_not_charged_again(
        self,
        api: TestClient,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        x: str,  # noqa: F811
        visit: str,
        processor: _Processor,
    ) -> None:
        _seed_charge(engine, tenant_schema, x, visit, "succeeded")

        upper = _charge(api, x, visit.upper())
        lower = _charge(api, x, visit)

        assert upper.status_code == 404, upper.text
        assert lower.status_code == 409, lower.text
        assert processor.creates == 0
        assert _session_statuses(engine, tenant_schema, visit) == ["succeeded"]

    def test_a_visit_with_an_open_claim_is_not_charged_in_full(
        self,
        api: TestClient,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        x: str,  # noqa: F811
        visit: str,
        processor: _Processor,
    ) -> None:
        from tests.claims_fixtures import billing_snapshot, subscriber_snapshot

        with engine.begin() as conn:
            claim = _claim(conn, tenant_schema, _A, x, visit, "submitted")
            conn.execute(
                text(
                    "UPDATE claims SET billing_snapshot = CAST(:b AS jsonb), "
                    "subscriber_snapshot = CAST(:s AS jsonb) WHERE id = CAST(:k AS uuid)"
                ),
                {
                    "b": billing_snapshot(user_id=_A).model_dump_json(),
                    "s": subscriber_snapshot().model_dump_json(),
                    "k": claim,
                },
            )

        def full_rate(appointment_id: str) -> Any:
            # With no amount the rate lookup refuses a claimed visit on its own (422).
            body = {"appointment_id": appointment_id, "amount_cents": _RATE_CENTS}
            return api.post(f"/api/patients/{x}/charges", json=body)

        upper = full_rate(visit.upper())
        lower = full_rate(visit)

        assert upper.status_code == 404, upper.text
        assert lower.status_code == 409, lower.text
        assert "insurance claim open" in lower.json()["detail"]
        assert processor.creates == 0
        assert _session_statuses(engine, tenant_schema, visit) == []


def _paid_kinds(engine: Engine, schema: str, visit: str) -> set[str]:
    """What the Unbilled queue and the claim guards read for the visit."""
    from app.repositories.postgres.patient_payment import PostgresPatientPaymentRepository
    from sqlalchemy.orm import Session

    with engine.connect() as conn:
        _scoped(conn, schema, _A)
        kinds = PostgresPatientPaymentRepository(Session(bind=conn)).paid_charge_kinds([visit])
    return kinds.get(visit, set())


class TestBalancePaysADeclinedVisit:
    @pytest.mark.parametrize(
        ("status", "refunded_cents", "paid"),
        [
            ("part_refunded", 5000, True),
            ("disputed", 0, True),
            ("refunded", _RATE_CENTS, False),
            ("dispute_lost", 0, False),
        ],
    )
    def test_the_visit_is_paid_while_the_payment_holds_its_money(
        self,
        api: TestClient,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        x: str,  # noqa: F811
        visit: str,
        processor: _Processor,
        status: str,
        refunded_cents: int,
        paid: bool,
    ) -> None:
        processor.succeed = False
        assert _charge(api, x, visit).json()["status"] == "failed"
        processor.succeed = True
        payment = api.post(f"/api/patients/{x}/charge-balance")
        assert payment.status_code == 200, payment.text
        assert payment.json()["status"] == "succeeded"

        again = _charge(api, x, visit)
        assert again.status_code == 409, again.text
        assert again.json()["detail"] == "This visit has already been paid."
        assert _paid_kinds(engine, tenant_schema, visit) == {"session"}

        _set_payment(engine, tenant_schema, payment.json()["id"], status, refunded_cents)

        assert _paid_kinds(engine, tenant_schema, visit) == ({"session"} if paid else set())
        assert _charge(api, x, visit).status_code == (409 if paid else 200)
        assert processor.creates == (2 if paid else 3)

    @pytest.mark.parametrize(
        ("status", "refunded_cents"), [("refunded", _RATE_CENTS), ("dispute_lost", 0)]
    )
    def test_a_second_balance_payment_pays_the_visit_the_first_lost(
        self,
        api: TestClient,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        x: str,  # noqa: F811
        visit: str,
        processor: _Processor,
        status: str,
        refunded_cents: int,
    ) -> None:
        processor.succeed = False
        assert _charge(api, x, visit).json()["status"] == "failed"
        processor.succeed = True
        first = api.post(f"/api/patients/{x}/charge-balance").json()["id"]
        _set_payment(engine, tenant_schema, first, status, refunded_cents)
        assert _paid_kinds(engine, tenant_schema, visit) == set()

        second = api.post(f"/api/patients/{x}/charge-balance")
        assert second.status_code == 200, second.text
        assert second.json()["status"] == "succeeded"

        assert _paid_kinds(engine, tenant_schema, visit) == {"session"}
        again = _charge(api, x, visit)
        assert again.status_code == 409, again.text
        assert processor.creates == 3

    def test_a_later_balance_payment_leaves_a_held_stamp_alone(
        self,
        api: TestClient,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        x: str,  # noqa: F811
        visit: str,
        processor: _Processor,
    ) -> None:
        processor.succeed = False
        assert _charge(api, x, visit).json()["status"] == "failed"
        processor.succeed = True
        assert api.post(f"/api/patients/{x}/charge-balance").json()["status"] == "succeeded"
        _seed_charge(engine, tenant_schema, x, None, "pending", kind="patient_resp")
        later = api.post(f"/api/patients/{x}/charge-balance")
        assert later.status_code == 200, later.text

        _set_payment(engine, tenant_schema, later.json()["id"], "refunded", _RATE_CENTS)
        assert _paid_kinds(engine, tenant_schema, visit) == {"session"}
        assert _charge(api, x, visit).status_code == 409


def _set_payment(engine: Engine, schema: str, payment: str, status: str, refunded: int) -> None:
    with engine.begin() as conn:
        _scoped(conn, schema, _A)
        conn.execute(
            text("UPDATE patient_charges SET status = :s, refunded_cents = :r WHERE id = :id"),
            {"s": status, "r": refunded, "id": payment},
        )


class TestIndex:
    @pytest.mark.parametrize(
        ("first", "second"), [("session", "session"), ("copay", "copay"), ("session", "copay")]
    )
    def test_refuses_a_second_pending_charge_on_one_visit(
        self,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        x: str,  # noqa: F811
        visit: str,
        first: str,
        second: str,
    ) -> None:
        from sqlalchemy.exc import IntegrityError

        _seed_charge(engine, tenant_schema, x, visit, "pending", first)
        with pytest.raises(IntegrityError) as exc:
            _seed_charge(engine, tenant_schema, x, visit, "pending", second)
        assert _INDEX in str(exc.value)

    def test_a_charge_with_no_visit_is_not_constrained(
        self,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        x: str,  # noqa: F811
    ) -> None:
        for _ in range(2):
            with engine.begin() as conn:
                _scoped(conn, tenant_schema, _A)
                conn.execute(
                    text(
                        "INSERT INTO patient_charges (id, patient_id, kind, amount_cents, "
                        "currency, status, method, created_by_user_id, created_at) VALUES "
                        "(:id, CAST(:p AS uuid), 'session', 100, 'usd', 'pending', 'card', :u, "
                        "now())"
                    ),
                    {"id": uuid.uuid4().hex, "p": x, "u": _A},
                )


class TestRevisionWithExistingDuplicates:
    def test_lists_them_and_deletes_nothing(
        self,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        x: str,  # noqa: F811
        visit: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        spec = importlib.util.spec_from_file_location("one_pending_charge", _REVISION)
        assert spec is not None
        assert spec.loader is not None
        revision = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(revision)

        with engine.connect() as conn:
            _scoped(conn, tenant_schema, _A)
            conn.execute(text(f"DROP INDEX {_INDEX}"))
            for _ in range(2):
                conn.execute(
                    text(
                        "INSERT INTO patient_charges (id, patient_id, appointment_id, kind, "
                        "amount_cents, currency, status, method, created_by_user_id, "
                        "created_at) VALUES (:id, CAST(:p AS uuid), CAST(:v AS uuid), "
                        "'session', 100, 'usd', 'pending', 'card', :u, now())"
                    ),
                    {"id": uuid.uuid4().hex, "p": x, "v": visit, "u": _A},
                )
            monkeypatch.setattr(revision, "op", SimpleNamespace(get_bind=lambda: conn))

            with pytest.raises(RuntimeError) as exc:
                revision.upgrade()
            assert "1 visit(s) hold 2 pending card charges" in str(exc.value)
            assert visit in str(exc.value)
            pending = conn.execute(
                text(
                    "SELECT count(*) FROM patient_charges WHERE appointment_id = CAST(:v AS uuid)"
                ),
                {"v": visit},
            ).scalar()
            assert pending == 2
            conn.rollback()
