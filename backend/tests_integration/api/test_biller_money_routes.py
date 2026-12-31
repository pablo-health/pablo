# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A biller works every client's money and never their chart, on the real stack.

The practice and members of ``test_biller_claims_routes``: C's client, with a
rate, coverage and a submitted claim, on whom nobody else holds a grant. Here
the client also has a balance, a saved card and an eligibility refresh item.

What each test would catch: a biller refused a client's card, charge, balance,
statement or coverage (``billing_access.read_billing_client`` or a money
table's ``rls_practice_billing`` arm missing the role); a member without the
role who reaches them; a card read that shows more than its display fields; a
biller write audited as someone else; a deleted client's money still open; and
the practice-wide balances list and report reading empty for a staff biller.

Run: ``make test-integration``.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text

from tests_integration.api import test_remove_practice_member as removal
from tests_integration.api.test_biller_claims_routes import (  # noqa: F401 — fixtures
    _BILLERS,
    _CLINICIAN_BILLER,
    _FRONT_DESK,
    _MAY_BILL,
    _STAFF_BILLER,
    _Billed,
    billed,
    joiners,
)
from tests_integration.api.test_coverage import _scoped
from tests_integration.api.test_practice_roles_routes import _as

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

pytestmark = removal.pytestmark

practice = removal.practice
acting = removal.acting

_OWNER, _ADMIN, _C, _E = removal._OWNER, removal._ADMIN, removal._C, removal._E
_MAY_NOT = pytest.mark.parametrize(
    "who", [_E, _FRONT_DESK], ids=["clinician_no_role", "front_desk"]
)
_OWED_CENTS = 9000
_MONEY_TABLES = (
    "patient_charges",
    "patient_coverage",
    "patient_payment_methods",
    "eligibility_refresh_items",
)


class _Processor:
    """Card setups succeed for the customer last set up, and every charge goes through."""

    kind = "stripe"

    def __init__(self) -> None:
        self.customer = f"cus_{uuid.uuid4().hex[:12]}"

    def create_customer(self, _credentials: object, **_kw: Any) -> str:
        return self.customer

    def start_card_setup(self, _credentials: object, *, customer_id: str) -> str:
        self.customer = customer_id
        return f"seti_secret_{customer_id}"

    def read_card_setup(self, _credentials: object, _setup_id: str) -> Any:
        from app.payments.processor import CardSetup

        return CardSetup(customer_id=self.customer, payment_method_id="pm_new")

    def read_card(self, _credentials: object, _payment_method_id: str) -> Any:
        from app.payments.processor import CardDetails

        return CardDetails(brand="visa", last4="4242", exp_month=12, exp_year=2030)

    def create_charge(self, _credentials: object, _charge: object) -> str:
        return f"pi_{uuid.uuid4().hex}"

    def confirm_charge(self, _credentials: object, _payment_id: str, **_kw: Any) -> Any:
        from app.payments.processor import ChargeAttempt

        return ChargeAttempt(succeeded=True, detail=None)


@pytest.fixture
def processor(monkeypatch: pytest.MonkeyPatch) -> _Processor:
    from types import SimpleNamespace

    from app.payments.provider import PaymentCredentials
    from app.routes import patient_payments

    fake = _Processor()
    keys = PaymentCredentials("sk_test", publishable_key="pk_test")
    stub = SimpleNamespace(credentials_for_practice=lambda _pid: keys)
    monkeypatch.setattr(patient_payments, "get_payment_credential_provider", lambda: stub)
    monkeypatch.setattr(patient_payments, "_require_processor", lambda _credentials: fake)
    return fake


@pytest.fixture
def owing(engine: Engine, practice: tuple[str, str], billed: _Billed) -> _Billed:  # noqa: F811
    """C's client owes a declined session, has a saved card and a refresh item."""
    with engine.begin() as conn:
        _scoped(conn, practice[1], _C)
        conn.execute(
            text(
                "INSERT INTO patient_charges (id, patient_id, appointment_id, kind, amount_cents,"
                " currency, status, method, created_by_user_id, created_at) VALUES (:id,"
                " CAST(:p AS uuid), NULL, 'session', :a, 'usd', 'failed', 'card', :u, now())"
            ),
            {"id": uuid.uuid4().hex, "p": billed.client, "a": _OWED_CENTS, "u": _C},
        )
        conn.execute(
            text(
                "INSERT INTO patient_payment_methods (id, patient_id, stripe_customer_id,"
                " stripe_payment_method_id, card_brand, card_last4, card_exp_month,"
                " card_exp_year, created_by_user_id, created_at) VALUES (:id, CAST(:p AS uuid),"
                " 'cus_saved', 'pm_saved', 'mastercard', '4444', 1, 2031, :u, now())"
            ),
            {"id": uuid.uuid4().hex, "p": billed.client, "u": _C},
        )
        run = str(uuid.uuid4())
        conn.execute(
            text(
                "INSERT INTO eligibility_refresh_runs (id, started_by_user_id, started_at,"
                " status, total, check_count) VALUES (CAST(:r AS uuid), CAST(:u AS uuid), now(),"
                " 'complete', 1, 0)"
            ),
            {"r": run, "u": _C},
        )
        conn.execute(
            text(
                "INSERT INTO eligibility_refresh_items (id, run_id, coverage_id, patient_id,"
                " status) SELECT gen_random_uuid(), CAST(:r AS uuid), c.id, c.patient_id, 'done'"
                " FROM patient_coverage c WHERE c.patient_id = CAST(:p AS uuid)"
            ),
            {"r": run, "p": billed.client},
        )
    return billed


def _rows(engine: Engine, schema: str, who: str, table: str, client: str) -> int:
    with engine.begin() as conn:
        _scoped(conn, schema, who)
        return int(
            conn.execute(
                text(f"SELECT count(*) FROM {table} WHERE patient_id = CAST(:p AS uuid)"),  # noqa: S608 — fixed names
                {"p": client},
            ).scalar_one()
        )


def _audited(engine: Engine, schema: str, client: str) -> list[tuple[str, str]]:
    """Every (action, actor) audited against the client, oldest first."""
    with engine.connect() as conn:
        conn.execute(text("SET LOCAL app.allow_audit_purge = 'on'"))
        rows = conn.execute(
            text(
                f"SELECT action, user_id FROM {schema}.audit_logs"  # noqa: S608 — schema name
                " WHERE resource_id = :p ORDER BY timestamp"
            ),
            {"p": client},
        ).all()
        conn.rollback()
    return [(str(a), str(u)) for a, u in rows]


def _money_calls(client: str) -> list[tuple[str, str, dict[str, Any] | None]]:
    base = f"/api/patients/{client}"
    return [
        ("POST", f"{base}/payment-method/setup", None),
        ("POST", f"{base}/payment-method", {"setup_intent_id": "seti_1"}),
        ("GET", f"{base}/payment-method", None),
        ("POST", f"{base}/charges", {"amount_cents": 2500}),
        ("POST", f"{base}/charge-balance", None),
        ("GET", f"{base}/charges", None),
        ("GET", f"{base}/balance", None),
        ("GET", f"{base}/coverage", None),
        ("GET", f"{base}/statement", None),
        ("POST", f"{base}/payments", {"amount_cents": 1000, "method": "check"}),
        ("POST", f"{base}/write-offs", {"amount_cents": 100, "reason": "courtesy"}),
    ]


def _delete(engine: Engine, schema: str, client: str) -> None:
    """Soft-delete the client as C, who holds them."""
    with engine.begin() as conn:
        _scoped(conn, schema, _C)
        conn.execute(
            text("UPDATE patients SET deleted_at = now() WHERE id = CAST(:p AS uuid)"),
            {"p": client},
        )


class TestTheArms:
    @_MAY_BILL
    @pytest.mark.parametrize("table", _MONEY_TABLES)
    def test_whoever_may_bill_reads_each_money_table(
        self, engine: Engine, practice: tuple[str, str], owing: _Billed, who: str, table: str
    ) -> None:
        assert _rows(engine, practice[1], who, table, owing.client) >= 1

    @_MAY_NOT
    @pytest.mark.parametrize("table", _MONEY_TABLES)
    def test_a_member_who_may_not_bill_reads_none(
        self, engine: Engine, practice: tuple[str, str], owing: _Billed, who: str, table: str
    ) -> None:
        assert _rows(engine, practice[1], who, table, owing.client) == 0

    def test_a_biller_writes_a_charge_and_a_member_without_the_role_cannot(
        self, engine: Engine, practice: tuple[str, str], owing: _Billed
    ) -> None:
        from sqlalchemy.exc import ProgrammingError

        insert = text(
            "INSERT INTO patient_charges (id, patient_id, kind, amount_cents, currency, status,"
            " method, created_by_user_id, created_at) VALUES (:id, CAST(:p AS uuid), 'payment',"
            " 100, 'usd', 'succeeded', 'cash', :u, now())"
        )
        with engine.begin() as conn:
            _scoped(conn, practice[1], _STAFF_BILLER)
            conn.execute(insert, {"id": uuid.uuid4().hex, "p": owing.client, "u": _STAFF_BILLER})
        with engine.begin() as conn:
            _scoped(conn, practice[1], _E)
            with pytest.raises(ProgrammingError, match="row-level security"):
                conn.execute(insert, {"id": uuid.uuid4().hex, "p": owing.client, "u": _E})


class TestCards:
    @_MAY_BILL
    def test_whoever_may_bill_saves_reads_and_charges_a_card(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        owing: _Billed,
        processor: _Processor,
        who: str,
    ) -> None:
        client = _as(api, acting, who)
        base = f"/api/patients/{owing.client}"

        assert client.post(f"{base}/payment-method/setup").status_code == 200
        stored = client.post(f"{base}/payment-method", json={"setup_intent_id": "seti_1"})
        card = client.get(f"{base}/payment-method")
        charged = client.post(f"{base}/charges", json={"amount_cents": 2500})
        paid = client.post(f"{base}/charge-balance")

        assert stored.status_code == 200, stored.text
        assert card.status_code == 200, card.text
        assert card.json() == {
            "brand": "visa",
            "last4": "4242",
            "exp_month": 12,
            "exp_year": 2030,
            "chargeable": True,
        }
        assert charged.status_code == 200, charged.text
        assert charged.json()["status"] == "succeeded"
        assert paid.status_code == 200, paid.text
        assert paid.json()["amount_cents"] == _OWED_CENTS
        mine = [a for a, actor in _audited(engine, practice[1], owing.client) if actor == who]
        assert mine == [
            "patient_payment_setup_started",
            "patient_payment_method_stored",
            "patient_payment_method_viewed",
            "patient_charge_created",
            "patient_charge_created",
        ]

    @_MAY_NOT
    def test_a_member_who_may_not_bill_reaches_none_of_it(
        self,
        api: TestClient,
        acting: dict[str, str],
        owing: _Billed,
        processor: _Processor,
        who: str,
    ) -> None:
        client = _as(api, acting, who)
        for method, path, body in _money_calls(owing.client):
            response = client.request(method, path, json=body)
            assert response.status_code in {403, 404}, (path, response.text)

    @pytest.mark.parametrize(
        "who", [_STAFF_BILLER, _C], ids=["staff_biller", "clinician_with_grant"]
    )
    def test_a_deleted_client_is_refused_on_every_money_route(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        owing: _Billed,
        processor: _Processor,
        who: str,
    ) -> None:
        _delete(engine, practice[1], owing.client)
        client = _as(api, acting, who)
        for method, path, body in _money_calls(owing.client):
            response = client.request(method, path, json=body)
            assert response.status_code == 404, (path, response.text)


class TestReads:
    @_MAY_BILL
    def test_whoever_may_bill_reads_the_balance_ledger_coverage_and_statement(
        self, api: TestClient, acting: dict[str, str], owing: _Billed, who: str
    ) -> None:
        client = _as(api, acting, who)
        base = f"/api/patients/{owing.client}"

        balance = client.get(f"{base}/balance")
        ledger = client.get(f"{base}/charges")
        coverage = client.get(f"{base}/coverage")
        statement = client.get(f"{base}/statement")

        assert balance.status_code == 200, balance.text
        assert balance.json()["balance_cents"] == _OWED_CENTS
        assert [row["amount_cents"] for row in ledger.json()] == [_OWED_CENTS]
        assert coverage.status_code == 200, coverage.text
        assert statement.status_code == 200, statement.text
        assert statement.headers["content-type"] == "application/pdf"

    @_MAY_BILL
    def test_whoever_may_bill_records_a_payment_the_practice_took(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        owing: _Billed,
        who: str,
    ) -> None:
        client = _as(api, acting, who)
        recorded = client.post(
            f"/api/patients/{owing.client}/payments",
            json={"amount_cents": 1000, "method": "check", "reference": "1001"},
        )

        assert recorded.status_code == 200, recorded.text
        assert client.get(f"/api/patients/{owing.client}/balance").json()["balance_cents"] == (
            _OWED_CENTS - 1000
        )
        assert ("patient_payment_recorded", who) in _audited(engine, practice[1], owing.client)

    @_BILLERS
    def test_a_biller_lists_a_colleagues_client_among_the_balances(
        self, api: TestClient, acting: dict[str, str], owing: _Billed, who: str
    ) -> None:
        listed = _as(api, acting, who).get("/api/billing/balances")

        assert listed.status_code == 200, listed.text
        mine = [i for i in listed.json()["items"] if i["patient_id"] == owing.client]
        assert [(i["patient_name"], i["balance_cents"]) for i in mine] == [
            ("Billy Client", _OWED_CENTS)
        ]

    def test_a_staff_biller_reads_the_reports_figures(
        self, api: TestClient, acting: dict[str, str], owing: _Billed
    ) -> None:
        from datetime import date, timedelta

        today = date.today()
        report = _as(api, acting, _STAFF_BILLER).get(
            "/api/billing/report",
            params={"from": (today - timedelta(days=30)).isoformat(), "to": today.isoformat()},
        )

        assert report.status_code == 200, report.text
        assert sum(b["cents"] for b in report.json()["aging"]["buckets"]) >= _OWED_CENTS

    @pytest.mark.parametrize("who", [_ADMIN, _STAFF_BILLER], ids=["admin", "staff_biller"])
    def test_money_opens_but_the_chart_stays_closed(
        self, api: TestClient, acting: dict[str, str], owing: _Billed, who: str
    ) -> None:
        client = _as(api, acting, who)
        assert client.get(f"/api/patients/{owing.client}/balance").status_code == 200
        for path in (f"/api/patients/{owing.client}", f"/api/patients/{owing.client}/notes"):
            assert client.get(path).status_code in {403, 404}, path


def test_the_billing_read_returns_a_name_and_a_rate_and_nothing_else(
    engine: Engine,
    practice: tuple[str, str],
    owing: _Billed,
) -> None:
    from app.db.practice_directory import BILLING_CLIENT_FUNCTION

    with engine.begin() as conn:
        _scoped(conn, practice[1], _STAFF_BILLER)
        row = (
            conn.execute(
                text(f"SELECT * FROM {BILLING_CLIENT_FUNCTION}(CAST(:p AS uuid))"),  # noqa: S608 — a constant
                {"p": owing.client},
            )
            .mappings()
            .one()
        )
    assert set(row) == {"id", "first_name", "last_name", "rate_cents"}
    assert row["rate_cents"] == 12000


def test_the_billing_read_returns_no_row_for_a_deleted_client(
    engine: Engine,
    practice: tuple[str, str],
    owing: _Billed,
) -> None:
    from app.db.practice_directory import BILLING_CLIENT_FUNCTION

    _delete(engine, practice[1], owing.client)
    with engine.begin() as conn:
        _scoped(conn, practice[1], _STAFF_BILLER)
        rows = conn.execute(
            text(f"SELECT * FROM {BILLING_CLIENT_FUNCTION}(CAST(:p AS uuid))"),  # noqa: S608 — a constant
            {"p": owing.client},
        ).all()
    assert rows == []
