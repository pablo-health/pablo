# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The payments engine runs on any registered :class:`PaymentProcessor`.

An in-memory processor stands in for a second processor: a card is saved and
charged through the routes, then refunded and disputed through the webhook,
and nothing on the way knows which processor it is talking to.
"""

from __future__ import annotations

import ast
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from app.models.payments import PatientCharge
from app.payments import reconcile, registry
from app.payments.processor import (
    DEFAULT_PROCESSOR,
    CardDetails,
    CardSetup,
    ChargeAttempt,
    DisputeDetails,
    LedgerUpdate,
    PaymentEvent,
    PaymentEventKind,
)
from app.payments.provider import PaymentCredentials
from app.payments.registry import get_payment_processor
from app.routes.payment_webhooks import receive_payment_event
from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.testclient import TestClient

from tests.payment_webhook_fakes import (
    PRACTICE_ID,
    FakeConn,
    FakeEngine,
    FakePlatformSession,
    FakePractice,
    Settings,
    dispute_events_fixture,
    update_call,
)
from tests.test_patient_payments import (
    _PATIENT_ID,
    _USER_ID,
    _client,
    _FakePatients,
    _FakePayments,
    _stored_card,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from app.payments.processor import ChargeRequest
    from app.services.payment_dispute_hooks import PaymentDisputeEvent

__all__ = ["dispute_events_fixture"]

_APP = Path(__file__).resolve().parent.parent / "app"
_ADAPTER = "app.payments.stripe"

_FAKE = "in-memory"
_KEY = "key-for-tests"
_SIGNATURE = "signed-for-tests"
_EVENT_KINDS = {
    "paid": PaymentEventKind.SUCCEEDED,
    "refund": PaymentEventKind.REFUNDED,
    "dispute.open": PaymentEventKind.DISPUTE_OPENED,
    "dispute.close": PaymentEventKind.DISPUTE_CLOSED,
}
_LEDGER_STATUS = {
    PaymentEventKind.SUCCEEDED: "succeeded",
    PaymentEventKind.REFUNDED: "refunded",
    PaymentEventKind.DISPUTE_OPENED: "disputed",
}


class InMemoryProcessor:
    """A whole processor in a few dicts; its events are ``{"id", "type", "object"}``."""

    kind = _FAKE

    def __init__(self) -> None:
        self.customers: dict[str, Mapping[str, str]] = {}
        self.setups: dict[str, str] = {}
        self.payments: dict[str, ChargeRequest] = {}
        self.confirmed: list[str] = []
        self.fees_returned: list[str] = []
        self.setup_customers: list[str] = []
        self.confirmed_requests: list[ChargeRequest] = []
        self.event_credentials: list[PaymentCredentials | None] = []

    def create_customer(
        self, credentials: PaymentCredentials, *, metadata: Mapping[str, str], idempotency_key: str
    ) -> str:
        customer_id = f"customer-{len(self.customers) + 1}"
        self.customers[customer_id] = metadata
        return customer_id

    def start_card_setup(self, credentials: PaymentCredentials, *, customer_id: str) -> str:
        self.setups[f"setup-{len(self.setups) + 1}"] = customer_id
        return f"secret-for-setup-{len(self.setups)}"

    def card_form_url(self, credentials: PaymentCredentials) -> str | None:
        return "https://form.test/collect.js"

    def read_card_setup(
        self, credentials: PaymentCredentials, setup_id: str, *, customer_id: str
    ) -> CardSetup:
        self.setup_customers.append(customer_id)
        return CardSetup(customer_id=self.setups.get(setup_id), payment_method_id="card-1")

    def read_card(self, credentials: PaymentCredentials, payment_method_id: str) -> CardDetails:
        return CardDetails(brand="visa", last4="0005", exp_month=1, exp_year=2031)

    def create_charge(self, credentials: PaymentCredentials, charge: ChargeRequest) -> str:
        payment_id = f"payment-{len(self.payments) + 1}"
        self.payments[payment_id] = charge
        return payment_id

    def confirm_charge(
        self,
        credentials: PaymentCredentials,
        payment_id: str,
        charge: ChargeRequest,
        *,
        idempotency_key: str,
    ) -> ChargeAttempt:
        self.confirmed.append(payment_id)
        self.confirmed_requests.append(charge)
        return ChargeAttempt(succeeded=True, detail=None)

    def verify_event(
        self,
        body: bytes,
        headers: Mapping[str, str],
        settings: Any,
        *,
        credentials: PaymentCredentials | None = None,
    ) -> bool:
        self.event_credentials.append(credentials)
        return headers.get("x-test-signature") == _SIGNATURE

    def read_event(self, payload: dict[str, Any]) -> PaymentEvent:
        obj = payload.get("object")
        return PaymentEvent(
            event_id=str(payload.get("id") or ""),
            event_type=str(payload.get("type") or ""),
            kind=_EVENT_KINDS.get(str(payload.get("type"))),
            created=None,
            body=obj if isinstance(obj, dict) else None,
        )

    def load_event(
        self, event: PaymentEvent, credentials: PaymentCredentials | None
    ) -> PaymentEvent:
        # The delivery names only the payment; the rest is read back here.
        assert event.body is not None
        self.event_credentials.append(credentials)
        loaded = {**event.body, "loaded": True}
        return PaymentEvent(event.event_id, event.event_type, event.kind, event.created, loaded)

    def ledger_update(self, event: PaymentEvent) -> LedgerUpdate:
        assert event.body is not None
        assert event.body["loaded"], "ledger_update ran before load_event"
        if event.kind is PaymentEventKind.DISPUTE_CLOSED:
            status = "dispute_lost" if event.body["outcome"] == "lost" else "succeeded"
        else:
            assert event.kind is not None
            status = _LEDGER_STATUS[event.kind]
        return LedgerUpdate(
            payment_id=event.body["payment"],
            new_status=status,
            status_detail=event.body.get("outcome"),
            fee_cents=None,
            net_cents=None,
        )

    def event_metadata(self, event: PaymentEvent, settings: Any) -> dict[str, Any]:
        assert event.body is not None
        return dict(self.payments[event.body["payment"]].metadata)

    def return_platform_fee(self, event: PaymentEvent, settings: Any) -> int:
        if event.kind is PaymentEventKind.REFUNDED:
            assert event.body is not None
            self.fees_returned.append(event.body["payment"])
        return 0

    def dispute_details(self, event: PaymentEvent) -> DisputeDetails:
        assert event.body is not None
        return DisputeDetails(
            dispute_id="dispute-1",
            amount_cents=self.payments[event.body["payment"]].amount_cents,
            currency="usd",
            reason="fraudulent",
            evidence_due_by=datetime(2027, 1, 1, tzinfo=UTC),
            outcome=event.body.get("outcome"),
        )


@pytest.fixture(name="processor")
def processor_fixture(monkeypatch: pytest.MonkeyPatch) -> InMemoryProcessor:
    processor = InMemoryProcessor()
    monkeypatch.setitem(registry._processors, _FAKE, processor)
    return processor


def _credentials(kind: str = _FAKE) -> PaymentCredentials:
    return PaymentCredentials(secret_key=_KEY, publishable_key="pk", processor=kind)


def _saved_and_charged(processor: InMemoryProcessor) -> tuple[_FakePayments, str]:
    """Save a card and charge it through the routes; return the ledger and the payment id."""
    payments = _FakePayments()
    client = _client(payments, _FakePatients(), credentials=_credentials())

    setup = client.post(f"/api/patients/{_PATIENT_ID}/payment-method/setup")
    assert setup.status_code == 200, setup.text
    assert setup.json()["client_secret"] == "secret-for-setup-1"
    assert (setup.json()["processor"], setup.json()["accept_js_url"]) == (
        _FAKE,
        "https://form.test/collect.js",
    )
    saved = client.post(
        f"/api/patients/{_PATIENT_ID}/payment-method", json={"setup_intent_id": "setup-1"}
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["last4"] == "0005"

    charged = client.post(f"/api/patients/{_PATIENT_ID}/charges", json={"amount_cents": 12_000})
    assert charged.status_code == 200, charged.text
    assert charged.json()["status"] == "succeeded"
    [payment_id] = processor.confirmed
    return payments, payment_id


class TestChargeThroughTheInterface:
    def test_a_card_is_saved_and_charged_on_the_practices_processor(
        self, processor: InMemoryProcessor
    ) -> None:
        payments, payment_id = _saved_and_charged(processor)

        assert processor.customers == {"customer-1": {"pablo_patient_id": _PATIENT_ID}}
        [row] = payments.charges
        assert (row.processor_kind, row.stripe_payment_intent_id) == (_FAKE, payment_id)
        assert payments.card is not None
        assert payments.card.processor_kind == _FAKE
        sent = processor.payments[payment_id]
        assert (sent.amount_cents, sent.customer_id, sent.payment_method_id) == (
            12_000,
            "customer-1",
            "card-1",
        )
        assert sent.metadata[reconcile.METADATA_CHARGE_ID] == row.id
        assert sent.idempotency_key == f"patient-charge-create:{row.id}"
        assert processor.setup_customers == ["customer-1"]
        assert processor.confirmed_requests == [sent]

    def test_a_balance_is_charged_on_the_practices_processor(
        self, processor: InMemoryProcessor
    ) -> None:
        payments = _FakePayments(_stored_card())
        payments.charges.append(
            PatientCharge(
                id="owed-1",
                patient_id=_PATIENT_ID,
                amount_cents=6_200,
                currency="usd",
                status="pending",
                kind="patient_resp",
                created_by_user_id=_USER_ID,
                created_at=datetime.now(UTC),
            )
        )
        client = _client(payments, _FakePatients(), credentials=_credentials())

        response = client.post(f"/api/patients/{_PATIENT_ID}/charge-balance")

        assert response.status_code == 200, response.text
        [payment_id] = processor.confirmed
        row = next(c for c in payments.charges if c.stripe_payment_intent_id == payment_id)
        assert row.processor_kind == _FAKE
        sent = processor.payments[payment_id]
        assert (sent.amount_cents, sent.customer_id, sent.payment_method_id) == (
            6_200,
            "cus_123",
            "pm_123",
        )
        assert sent.metadata[reconcile.METADATA_CHARGE_ID] == row.id

    def test_a_processor_nobody_registered_is_not_configured(self) -> None:
        client = _client(_FakePayments(), _FakePatients(), credentials=_credentials("unknown"))

        response = client.post(f"/api/patients/{_PATIENT_ID}/payment-method/setup")

        assert response.status_code == 503


def _webhook(processor: InMemoryProcessor, monkeypatch: pytest.MonkeyPatch, conn: FakeConn) -> Any:
    """The receiver for ``processor``, on the shared fake ledger and platform session."""
    session = FakePlatformSession(practice=FakePractice(), processed_ids=set())
    monkeypatch.setattr("app.routes.payment_webhooks.get_settings", Settings)
    monkeypatch.setattr(reconcile, "get_engine", lambda: FakeEngine(conn))
    monkeypatch.setattr(reconcile, "create_standalone_session", lambda: session)

    app = FastAPI()

    @app.post("/webhook")
    async def _receive(request: Request, background_tasks: BackgroundTasks) -> dict[str, str]:
        return await receive_payment_event(processor, request, background_tasks)

    client = TestClient(app, raise_server_exceptions=False)

    def post(event_id: str, event_type: str, *, signature: str = _SIGNATURE, **obj: Any) -> Any:
        body = json.dumps({"id": event_id, "type": event_type, "object": obj})
        return client.post("/webhook", content=body, headers={"x-test-signature": signature})

    return post


class TestEventsThroughTheInterface:
    def test_a_refund_moves_the_row_and_returns_the_fee(
        self, processor: InMemoryProcessor, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, payment_id = _saved_and_charged(processor)
        conn = FakeConn("succeeded")
        post = _webhook(processor, monkeypatch, conn)

        response = post("event-1", "refund", payment=payment_id)

        assert response.status_code == 200, response.text
        _, params = update_call(conn)
        assert (params["processor"], params["pi"], params["new_status"]) == (
            _FAKE,
            payment_id,
            "refunded",
        )
        assert processor.fees_returned == [payment_id]

    def test_a_dispute_opens_and_closes_and_the_hooks_hear_both(
        self,
        processor: InMemoryProcessor,
        monkeypatch: pytest.MonkeyPatch,
        dispute_events: list[PaymentDisputeEvent],
    ) -> None:
        _, payment_id = _saved_and_charged(processor)
        conn = FakeConn("succeeded")
        post = _webhook(processor, monkeypatch, conn)

        assert post("event-1", "dispute.open", payment=payment_id).status_code == 200
        assert conn.current_status == "disputed"
        assert post("event-2", "dispute.close", payment=payment_id, outcome="lost").status_code == (
            200
        )
        assert (conn.current_status, conn.status_detail) == ("dispute_lost", "lost")

        assert [(e.kind, e.payment_intent_id, e.practice_id) for e in dispute_events] == [
            ("opened", payment_id, PRACTICE_ID),
            ("closed", payment_id, PRACTICE_ID),
        ]
        assert dispute_events[0].amount_cents == 12_000

    def test_an_unsigned_delivery_is_refused(
        self, processor: InMemoryProcessor, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        conn = FakeConn("succeeded")
        post = _webhook(processor, monkeypatch, conn)

        assert post("event-1", "refund", signature="forged", payment="payment-1").status_code == 401
        assert conn.statements == []


class TestEveryPracticeIsOnStripeByDefault:
    """Credentials that name no processor, as every provider written before
    processors existed returns, charge on Stripe. ``test_payment_credential_provider``
    pins that the settings provider returns exactly such credentials."""

    def test_credentials_name_stripe_unless_told_otherwise(self) -> None:
        assert PaymentCredentials(secret_key=_KEY).processor == "stripe"

    def test_stripe_is_registered_from_the_start(self) -> None:
        stripe = get_payment_processor(DEFAULT_PROCESSOR)

        assert stripe is not None
        assert stripe.kind == "stripe"


# ---------------------------------------------------------------------------
# The import boundary
# ---------------------------------------------------------------------------

#: Each adapter, and the only modules outside it allowed to import it, and why.
_ADAPTER_IMPORTERS = {
    "app.payments.stripe": {
        "payments/registry.py": "registers the built-in processor",
        "payments/reconcile.py": "keeps two functions importable where callers found them",
    },
    "app.payments.authorizenet": {"payments/registry.py": "registers the built-in processor"},
}


def _imports_adapter(source: str, package: tuple[str, ...], adapter: str = _ADAPTER) -> bool:
    """Does ``source``, a module in ``package``, import ``adapter``?"""
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = list(package[: len(package) - node.level + 1]) if node.level else []
            module = ".".join([*base, *(node.module or "").split(".")]).strip(".")
            names = [module, *(f"{module}.{alias.name}" for alias in node.names)]
        if any(name == adapter or name.startswith(f"{adapter}.") for name in names):
            return True
    return False


def _package(path: Path) -> tuple[str, ...]:
    return path.relative_to(_APP.parent).parts[:-1]


@pytest.mark.parametrize("adapter", sorted(_ADAPTER_IMPORTERS))
def test_only_the_registry_imports_an_adapter(adapter: str) -> None:
    adapter_dir = _APP.parent.joinpath(*adapter.split("."))
    importers = {
        str(path.relative_to(_APP))
        for path in _APP.rglob("*.py")
        if adapter_dir not in path.parents
        if _imports_adapter(path.read_text(), _package(path), adapter)
    }

    allowed = set(_ADAPTER_IMPORTERS[adapter])
    assert importers == allowed, (
        "Reach the card processor through app.payments.processor and the registry, "
        f"not the {adapter} adapter: {sorted(importers - allowed)}"
    )


@pytest.mark.parametrize(
    "source",
    [
        "from ..payments.stripe import StripeProcessor",
        "from ..payments.stripe.client import stripe_request",
        "from ..payments import stripe",
        "import app.payments.stripe.client",
        "from app.payments.stripe.events import verify_signature",
    ],
)
def test_the_boundary_check_sees_every_import_form(source: str) -> None:
    assert _imports_adapter(source, ("app", "routes"))
    assert _imports_adapter(
        source.replace("stripe", "authorizenet"), ("app", "routes"), "app.payments.authorizenet"
    )


def test_the_boundary_check_passes_the_interface() -> None:
    assert not _imports_adapter(
        "from ..payments.processor import PaymentProcessor\n"
        "from ..payments.registry import get_payment_processor\n"
        "from ..payments import reconcile",
        ("app", "routes"),
    )
