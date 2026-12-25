# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The payment webhook wired onto fakes, shared by the webhook test files.

The platform session and the practice engine are faked, so the SQL the handler
would issue is captured and asserted rather than executed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from app.db.platform_models import ProcessedPaymentEventRow
from app.payments import reconcile
from app.payments.stripe import events as stripe_events
from app.routes import payment_webhooks
from app.services.payment_dispute_hooks import (
    PaymentDisputeEvent,
    clear_payment_dispute_hooks,
    register_payment_dispute_hook,
)
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.dialects import postgresql

if TYPE_CHECKING:
    from collections.abc import Iterator


# Deliberately not shaped like a real signing secret: these are only ever fed
# to hmac.new(), so any bytes do, and a fixture imitating a credential would be
# indistinguishable from a leaked one to a secret scanner.
SECRET = "webhook-signing-secret-for-tests"
OLD_SECRET = "previous-webhook-signing-secret-for-tests"
PRACTICE_ID = "practice-1"
SCHEMA = "practice_abc123"
USER_ID = "user-1"
CHARGE_ID = "charge-1"


class Settings:
    """Only the fields the receiver reads."""

    def __init__(self, current: str = SECRET, previous: str = "") -> None:
        self.stripe_patient_billing_webhook_secret = SecretStr(current)
        self.stripe_patient_billing_webhook_secret_previous = SecretStr(previous)
        self.stripe_secret_key = SecretStr("processor-key-for-tests")


class FakeConn:
    """Records every statement the handler issues on the practice connection.

    ``current_status`` is what the ``SELECT ... FOR UPDATE`` sees; ``None``
    stands for "no ledger row is visible for this PaymentIntent" (it is not
    there, or the row policy refused it), which is the case that must NOT be
    recorded as processed. ``row_owner`` is what the UPDATE's ``RETURNING``
    hands back — the attribution the handler checks the event's claim against.
    An applied UPDATE moves ``current_status``/``status_detail``, so a test can
    post a sequence of events and read where the row ended.
    """

    def __init__(
        self,
        current_status: str | None = "pending",
        *,
        updated: bool = True,
        row_owner: str = USER_ID,
    ) -> None:
        self.statements: list[tuple[str, dict[str, Any] | None]] = []
        self.current_status = current_status
        self.status_detail: str | None = None
        self.refunded_cents = 0
        self.updated = updated
        self.row_owner = row_owner

    def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        sql = str(statement)
        self.statements.append((sql, params))

        if "SELECT status, status_detail, refunded_cents FROM patient_charges" in sql:
            found = self.current_status is not None
            row = (self.current_status, self.status_detail, self.refunded_cents) if found else None
            return SimpleNamespace(first=lambda: row)

        if "UPDATE patient_charges" in sql:
            row = (self.row_owner,) if self.updated else None
            if self.updated and params is not None:
                self.current_status = params["new_status"]
                self.status_detail = params["status_detail"]
                self.refunded_cents = max(self.refunded_cents, params["refunded_cents"] or 0)
            return SimpleNamespace(first=lambda: row)

        return SimpleNamespace(first=lambda: None)


class FakeEngine:
    def __init__(self, conn: FakeConn) -> None:
        self._conn = conn

    def begin(self) -> Any:
        conn = self._conn

        class _Ctx:
            def __enter__(self) -> FakeConn:
                return conn

            def __exit__(self, *_: Any) -> None:
                return None

        return _Ctx()


class FakePractice:
    def __init__(self) -> None:
        self.id = PRACTICE_ID
        self.schema_name = SCHEMA
        self.is_active = True
        self.deleted_at = None


class FakePlatformSession:
    """The platform-scoped session: practice lookup plus the dedupe ledger."""

    def __init__(self, *, practice: FakePractice | None, processed_ids: set[str]) -> None:
        self._practice = practice
        self.processed_ids = processed_ids
        self.added: list[Any] = []
        self.commits = 0

    def __enter__(self) -> FakePlatformSession:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def get(self, model: type, key: Any) -> Any:
        if model is ProcessedPaymentEventRow:
            return object() if key in self.processed_ids else None
        return self._practice

    def add(self, row: Any) -> None:
        self.added.append(row)
        self.processed_ids.add(row.event_id)

    def execute(self, statement: Any) -> None:
        """The dedupe write, which is an INSERT ... ON CONFLICT DO NOTHING.

        Modelled on what the database does rather than on what the ORM would:
        an event already recorded is dropped silently. A fake that accepted
        every insert would let the duplicate case pass whether or not the
        conflict clause was ever written, which is the one thing these tests
        are here to notice.
        """
        params = statement.compile(dialect=postgresql.dialect()).params
        event_id = params["event_id"]
        if event_id in self.processed_ids:
            return
        self.added.append(SimpleNamespace(**params))
        self.processed_ids.add(event_id)

    def commit(self) -> None:
        self.commits += 1


def sign(body: bytes, secret: str = SECRET, *, timestamp: int | None = None) -> str:
    stamp = int(time.time()) if timestamp is None else timestamp
    payload = f"{stamp}.".encode() + body
    digest = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    return f"t={stamp},v1={digest}"


OUR_METADATA = {
    "pablo_charge_id": CHARGE_ID,
    "pablo_user_id": USER_ID,
    "pablo_practice_id": PRACTICE_ID,
}


class FakeProcessor:
    """``stripe_request`` for PaymentIntent reads: ids in ``ours`` carry our metadata."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self.down = False
        self.ours = {"pi_ours"}

    def __call__(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((path, kwargs.get("account_id")))
        if self.down:
            raise HTTPException(502, "Could not reach the card processor.")
        intent_id = path.rsplit("/", 1)[-1]
        return {"id": intent_id, "metadata": OUR_METADATA if intent_id in self.ours else {}}


@pytest.fixture(name="harness")
def harness_fixture(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Wire the handler onto fakes and hand back the pieces to assert on.

    An event built WITHOUT ``_ours(...)`` carries no metadata of ours, which is
    what a charge the practice raised in its own Stripe dashboard looks like.
    """
    conn = FakeConn()
    session = FakePlatformSession(practice=FakePractice(), processed_ids=set())
    settings = Settings()
    monkeypatch.setattr(payment_webhooks, "get_settings", lambda: settings)
    # ``reconcile`` no longer calls ``get_settings`` — settings reach it as a
    # parameter from the route. Patching a name it does not import would fail.
    monkeypatch.setattr(reconcile, "get_engine", lambda: FakeEngine(conn))
    monkeypatch.setattr(reconcile, "create_standalone_session", lambda: session)
    processor = FakeProcessor()
    monkeypatch.setattr(stripe_events, "stripe_request", processor)

    app = FastAPI()
    app.include_router(payment_webhooks.router)
    return {
        "client": TestClient(app, raise_server_exceptions=False),
        "conn": conn,
        "session": session,
        "settings": settings,
        "processor": processor,
    }


def post(harness: dict[str, Any], event: dict[str, Any], *, signature: str | None = None) -> Any:
    body = json.dumps(event).encode()
    headers = {"content-type": "application/json"}
    if signature is None:
        signature = sign(body)
    if signature != "":
        headers["Stripe-Signature"] = signature
    return harness["client"].post(
        payment_webhooks.PAYMENT_WEBHOOK_PATH, content=body, headers=headers
    )


def update_call(conn: FakeConn) -> tuple[str, dict[str, Any]]:
    for sql, params in conn.statements:
        if "UPDATE patient_charges" in sql:
            assert params is not None
            return sql, params
    raise AssertionError(f"no ledger UPDATE issued; saw {[s for s, _ in conn.statements]}")


@pytest.fixture(name="dispute_events")
def dispute_events_fixture() -> Iterator[list[PaymentDisputeEvent]]:
    """Register a hook that collects every dispute event; clear hooks after."""
    received: list[PaymentDisputeEvent] = []
    clear_payment_dispute_hooks()
    register_payment_dispute_hook(received.append)
    yield received
    clear_payment_dispute_hooks()
