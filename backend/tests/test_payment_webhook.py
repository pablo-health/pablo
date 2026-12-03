# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Unit tests for the card-payment webhook (``app.routes.payment_webhooks``).

Most of these are about the authentication and idempotency contract: a request
with a bad, missing, stale or tampered signature is rejected with 401 before
the body is parsed, a malformed body is 400, and a redelivered event id is a
no-op that never touches a practice schema.

The rest cover the reconciliation the endpoint exists for: a success that
arrives after the synchronous call gave up, a failure carrying its decline
code, and a refund issued in the practice's own dashboard (the only way the
ledger learns about one).

The most consequential test here is the one that asserts an event we could NOT
reconcile is left unrecorded and answered with 503. Recording it would spend
the processor's redelivery on a failure and strand the ledger row at
``pending`` forever, which is a money-visible bug nothing else would catch.

Hermetic: the platform session and the practice engine are faked, so the SQL
the handler would issue is captured and asserted rather than executed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from app.db.platform_models import ProcessedPaymentEventRow
from app.payments import reconcile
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

# Deliberately not shaped like a real signing secret: these are only ever fed
# to hmac.new(), so any bytes do, and a fixture imitating a credential would be
# indistinguishable from a leaked one to a secret scanner.
_SECRET = "webhook-signing-secret-for-tests"
_OLD_SECRET = "previous-webhook-signing-secret-for-tests"
_PRACTICE_ID = "practice-1"
_SCHEMA = "practice_abc123"
_USER_ID = "user-1"
_CHARGE_ID = "charge-1"


class _Settings:
    """Only the fields the receiver reads."""

    def __init__(self, current: str = _SECRET, previous: str = "") -> None:
        self.stripe_patient_billing_webhook_secret = SecretStr(current)
        self.stripe_patient_billing_webhook_secret_previous = SecretStr(previous)
        self.stripe_secret_key = SecretStr("processor-key-for-tests")


class _FakeConn:
    """Records every statement the handler issues on the practice connection.

    ``current_status`` is what the ``SELECT ... FOR UPDATE`` sees; ``None``
    stands for "no ledger row is visible for this PaymentIntent" (it is not
    there, or the row policy refused it), which is the case that must NOT be
    recorded as processed. ``row_owner`` is what the UPDATE's ``RETURNING``
    hands back — the attribution the handler checks the event's claim against.
    """

    def __init__(
        self,
        current_status: str | None = "pending",
        *,
        updated: bool = True,
        row_owner: str = _USER_ID,
    ) -> None:
        self.statements: list[tuple[str, dict[str, Any] | None]] = []
        self.current_status = current_status
        self.updated = updated
        self.row_owner = row_owner

    def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        sql = str(statement)
        self.statements.append((sql, params))

        if "SELECT status FROM patient_charges" in sql:
            row = (self.current_status,) if self.current_status is not None else None
            return SimpleNamespace(first=lambda: row)

        if "UPDATE patient_charges" in sql:
            row = (self.row_owner,) if self.updated else None
            return SimpleNamespace(first=lambda: row)

        return SimpleNamespace(first=lambda: None)


class _FakeEngine:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    def begin(self) -> Any:
        conn = self._conn

        class _Ctx:
            def __enter__(self) -> _FakeConn:
                return conn

            def __exit__(self, *_: Any) -> bool:
                return False

        return _Ctx()


class _FakePractice:
    def __init__(self) -> None:
        self.id = _PRACTICE_ID
        self.schema_name = _SCHEMA
        self.is_active = True
        self.deleted_at = None


class _FakePlatformSession:
    """The platform-scoped session: practice lookup plus the dedupe ledger."""

    def __init__(self, *, practice: _FakePractice | None, processed_ids: set[str]) -> None:
        self._practice = practice
        self.processed_ids = processed_ids
        self.added: list[Any] = []
        self.commits = 0

    def __enter__(self) -> _FakePlatformSession:
        return self

    def __exit__(self, *_: Any) -> bool:
        return False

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


def _sign(body: bytes, secret: str = _SECRET, *, timestamp: int | None = None) -> str:
    stamp = int(time.time()) if timestamp is None else timestamp
    payload = f"{stamp}.".encode() + body
    digest = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    return f"t={stamp},v1={digest}"


def _event(event_type: str, obj: dict[str, Any], *, event_id: str = "evt_1") -> dict[str, Any]:
    return {
        "id": event_id,
        "type": event_type,
        "created": 1_760_000_000,
        "data": {"object": obj},
    }


def _ours(obj: dict[str, Any]) -> dict[str, Any]:
    """Stamp the metadata the charge route puts on every PaymentIntent.

    Stripe copies it onto the charge too, so a ``charge.refunded`` event for one
    of our charges carries it exactly like a ``payment_intent.*`` one.
    """
    return {
        **obj,
        "metadata": {
            "pablo_charge_id": _CHARGE_ID,
            "pablo_user_id": _USER_ID,
            "pablo_practice_id": _PRACTICE_ID,
        },
    }


_OUR_METADATA = {
    "pablo_charge_id": _CHARGE_ID,
    "pablo_user_id": _USER_ID,
    "pablo_practice_id": _PRACTICE_ID,
}


def _ours_dispute(obj: dict[str, Any], *, payment_intent: str = "pi_ours") -> dict[str, Any]:
    """A Dispute on one of our charges, as an event delivers it: unexpanded.

    It carries none of our metadata; the harness's processor answers for
    ``pi_ours`` with it, the way the PaymentIntent the charge route made does.
    """
    return {**obj, "charge": "ch_1", "payment_intent": payment_intent, "metadata": {}}


class _FakeProcessor:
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
        return {"id": intent_id, "metadata": _OUR_METADATA if intent_id in self.ours else {}}


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Wire the handler onto fakes and hand back the pieces to assert on.

    An event built WITHOUT ``_ours(...)`` carries no metadata of ours, which is
    what a charge the practice raised in its own Stripe dashboard looks like.
    """
    conn = _FakeConn()
    session = _FakePlatformSession(practice=_FakePractice(), processed_ids=set())
    settings = _Settings()
    monkeypatch.setattr(payment_webhooks, "get_settings", lambda: settings)
    # ``reconcile`` no longer calls ``get_settings`` — settings reach it as a
    # parameter from the route. Patching a name it does not import would fail.
    monkeypatch.setattr(reconcile, "get_engine", lambda: _FakeEngine(conn))
    monkeypatch.setattr(reconcile, "create_standalone_session", lambda: session)
    processor = _FakeProcessor()
    monkeypatch.setattr(reconcile, "stripe_request", processor)

    app = FastAPI()
    app.include_router(payment_webhooks.router)
    return {
        "client": TestClient(app, raise_server_exceptions=False),
        "conn": conn,
        "session": session,
        "settings": settings,
        "processor": processor,
    }


def _post(harness: dict[str, Any], event: dict[str, Any], *, signature: str | None = None) -> Any:
    body = json.dumps(event).encode()
    headers = {"content-type": "application/json"}
    if signature is None:
        signature = _sign(body)
    if signature != "":
        headers["Stripe-Signature"] = signature
    return harness["client"].post(
        payment_webhooks.PAYMENT_WEBHOOK_PATH, content=body, headers=headers
    )


# ---------------------------------------------------------------------------
# Signature verification
# ---------------------------------------------------------------------------


class TestSignature:
    def test_missing_signature_is_401(self, harness: dict[str, Any]) -> None:
        response = _post(harness, _event("payment_intent.succeeded", {"id": "pi_1"}), signature="")
        assert response.status_code == 401
        assert harness["conn"].statements == []

    def test_bad_signature_is_401(self, harness: dict[str, Any]) -> None:
        response = _post(
            harness,
            _event("payment_intent.succeeded", {"id": "pi_1"}),
            signature="t=1760000000,v1=deadbeef",
        )
        assert response.status_code == 401
        assert harness["conn"].statements == []

    def test_a_signature_over_a_different_body_is_401(self, harness: dict[str, Any]) -> None:
        """Tampering with the body after signing must not verify."""
        signed_for = json.dumps(_event("payment_intent.succeeded", {"id": "pi_other"})).encode()
        response = _post(
            harness,
            _event("payment_intent.succeeded", {"id": "pi_1"}),
            signature=_sign(signed_for),
        )
        assert response.status_code == 401

    def test_a_stale_timestamp_is_401(self, harness: dict[str, Any]) -> None:
        """A replay of an old but correctly signed delivery is refused."""
        event = _event("payment_intent.succeeded", {"id": "pi_1"})
        body = json.dumps(event).encode()
        old = int(time.time()) - (reconcile.SIGNATURE_TOLERANCE_SECONDS + 60)
        response = _post(harness, event, signature=_sign(body, timestamp=old))
        assert response.status_code == 401

    def test_an_unconfigured_secret_rejects_everything(self, harness: dict[str, Any]) -> None:
        harness["settings"].stripe_patient_billing_webhook_secret = SecretStr("")
        response = _post(harness, _event("payment_intent.succeeded", {"id": "pi_1"}))
        assert response.status_code == 401

    def test_the_previous_secret_is_accepted_during_rotation(self, harness: dict[str, Any]) -> None:
        harness["settings"].stripe_patient_billing_webhook_secret_previous = SecretStr(_OLD_SECRET)
        event = _event("payment_intent.succeeded", _ours({"id": "pi_ours"}))
        body = json.dumps(event).encode()
        response = _post(harness, event, signature=_sign(body, secret=_OLD_SECRET))
        assert response.status_code == 200

    def test_a_malformed_body_is_400(self, harness: dict[str, Any]) -> None:
        body = b"not json at all"
        response = harness["client"].post(
            payment_webhooks.PAYMENT_WEBHOOK_PATH,
            content=body,
            headers={"Stripe-Signature": _sign(body), "content-type": "application/json"},
        )
        assert response.status_code == 400


# ---------------------------------------------------------------------------
# Idempotency — and the one case that is deliberately not recorded
# ---------------------------------------------------------------------------


class TestIdempotency:
    def test_a_duplicate_event_id_is_a_no_op(self, harness: dict[str, Any]) -> None:
        harness["session"].processed_ids.add("evt_dupe")
        event = _event("payment_intent.succeeded", _ours({"id": "pi_ours"}), event_id="evt_dupe")

        response = _post(harness, event)

        assert response.status_code == 200
        assert response.json()["deduped"] == "true"
        assert harness["conn"].statements == []

    def test_an_applied_event_is_recorded(self, harness: dict[str, Any]) -> None:
        response = _post(harness, _event("payment_intent.succeeded", _ours({"id": "pi_ours"})))

        assert response.status_code == 200
        assert [row.event_id for row in harness["session"].added] == ["evt_1"]
        assert harness["session"].added[0].practice_id == _PRACTICE_ID

        # Armed from the event's user id so the row policy admits the write.
        armed = next(
            params
            for sql, params in harness["conn"].statements
            if "app.current_user_id" in sql and params is not None
        )
        assert armed["uid"] == _USER_ID

    def test_a_foreign_charge_is_recorded_and_200s(self, harness: dict[str, Any]) -> None:
        """A charge the practice raised in its own dashboard, through a payment
        link, or on an invoice carries none of our metadata. That is ordinary
        traffic, not an error: a non-2xx here would have the processor retrying
        for days and eventually disabling the endpoint, which would stop the
        real charges reconciling too."""
        response = _post(harness, _event("payment_intent.succeeded", {"id": "pi_theirs"}))

        assert response.status_code == 200
        assert [row.event_id for row in harness["session"].added] == ["evt_1"]
        assert harness["session"].added[0].practice_id is None
        # Not ours, so no practice schema is touched.
        assert harness["conn"].statements == []

    def test_a_refund_of_a_foreign_charge_is_recorded_and_200s(
        self, harness: dict[str, Any]
    ) -> None:
        """Same rule via the charge object: the processor copies PaymentIntent
        metadata onto the charge, so a refund with none was never ours."""
        response = _post(
            harness, _event("charge.refunded", {"id": "ch_theirs", "payment_intent": "pi_theirs"})
        )

        assert response.status_code == 200
        assert [row.event_id for row in harness["session"].added] == ["evt_1"]
        assert harness["conn"].statements == []

    def test_an_unmatched_ledger_row_is_not_recorded_and_asks_for_a_retry(
        self, harness: dict[str, Any]
    ) -> None:
        """The event carries our metadata, so the charge IS ours — and the
        ledger row is not there. A genuine anomaly. The processor took the
        money; recording this event would leave the row at ``pending`` forever
        with only a log line to show for it. The redelivery is the safety net,
        so do not spend it on a failure."""
        harness["conn"].current_status = None

        response = _post(harness, _event("payment_intent.succeeded", _ours({"id": "pi_ours"})))

        assert response.status_code == 503
        assert harness["session"].added == []

    def test_an_update_matching_nothing_is_not_recorded(self, harness: dict[str, Any]) -> None:
        """The guard admitted the row a statement ago under FOR UPDATE, so an
        UPDATE returning nothing is an anomaly, not a stale transition."""
        harness["conn"].updated = False

        response = _post(harness, _event("payment_intent.succeeded", _ours({"id": "pi_ours"})))

        assert response.status_code == 503
        assert harness["session"].added == []

    def test_an_unreconciled_charge_logs_the_alertable_marker(
        self, harness: dict[str, Any], caplog: pytest.LogCaptureFixture
    ) -> None:
        harness["conn"].current_status = None

        with caplog.at_level("ERROR", logger=reconcile.logger.name):
            _post(harness, _event("payment_intent.succeeded", _ours({"id": "pi_ours"})))

        assert "charge_unreconciled" in caplog.text
        # Processor ids only — no client id, no amount.
        assert "pi_ours" in caplog.text

    def test_an_attribution_mismatch_still_applies_and_records_but_alerts(
        self, harness: dict[str, Any], caplog: pytest.LogCaptureFixture
    ) -> None:
        """The event claimed one clinician; the row actually updated was created
        by another. The write STANDS and the event IS recorded — the row was
        pinned by the signed PaymentIntent id inside a schema resolved from the
        signed practice id, so the ledger outcome is right either way and a
        retry would change nothing — but it alerts, because the event's claim
        about WHO disagreed with our own record."""
        harness["conn"].row_owner = "user-someone-else"

        with caplog.at_level("ERROR", logger=reconcile.logger.name):
            response = _post(harness, _event("payment_intent.succeeded", _ours({"id": "pi_ours"})))

        assert response.status_code == 200
        assert [row.event_id for row in harness["session"].added] == ["evt_1"]
        assert any("UPDATE patient_charges" in sql for sql, _ in harness["conn"].statements)
        assert "charge_unreconciled" in caplog.text

    def test_matching_attribution_does_not_alert(
        self, harness: dict[str, Any], caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level("ERROR", logger=reconcile.logger.name):
            response = _post(harness, _event("payment_intent.succeeded", _ours({"id": "pi_ours"})))

        assert response.status_code == 200
        assert "charge_unreconciled" not in caplog.text

    def test_a_stale_transition_is_recorded_and_not_retried(self, harness: dict[str, Any]) -> None:
        """A late failure against an already-succeeded row is the status guard
        doing its job, not a failure — a retry could only produce the same
        refusal, so this one DOES record."""
        harness["conn"].current_status = "succeeded"
        event = _event(
            "payment_intent.payment_failed",
            _ours({"id": "pi_ours", "last_payment_error": {"decline_code": "insufficient_funds"}}),
        )

        response = _post(harness, event)

        assert response.status_code == 200
        assert [row.event_id for row in harness["session"].added] == ["evt_1"]
        # Refused before any write — no UPDATE was issued.
        assert not any("UPDATE patient_charges" in sql for sql, _ in harness["conn"].statements)


# ---------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------


def _update_call(conn: _FakeConn) -> tuple[str, dict[str, Any]]:
    for sql, params in conn.statements:
        if "UPDATE patient_charges" in sql:
            assert params is not None
            return sql, params
    raise AssertionError(f"no ledger UPDATE issued; saw {[s for s, _ in conn.statements]}")


class TestReconciliation:
    def test_a_success_event_marks_the_row_succeeded(self, harness: dict[str, Any]) -> None:
        response = _post(harness, _event("payment_intent.succeeded", _ours({"id": "pi_ours"})))

        assert response.status_code == 200
        _, params = _update_call(harness["conn"])
        assert params["new_status"] == "succeeded"
        assert params["pi"] == "pi_ours"
        # Only a still-open (or won-back) row may be flipped — a refund is
        # never un-refunded.
        assert params["allowed"] == ["pending", "failed", "disputed"]

        # The practice schema is bound and the row policy armed before the write.
        seen = [sql for sql, _ in harness["conn"].statements]
        assert any("search_path" in sql for sql in seen)
        assert any(_SCHEMA in sql for sql in seen)
        assert any("app.current_user_id" in sql for sql in seen)

    def test_a_failure_event_records_the_decline_code(self, harness: dict[str, Any]) -> None:
        event = _event(
            "payment_intent.payment_failed",
            _ours(
                {
                    "id": "pi_ours",
                    "last_payment_error": {
                        "code": "card_declined",
                        "decline_code": "insufficient_funds",
                    },
                }
            ),
        )

        response = _post(harness, event)

        assert response.status_code == 200
        _, params = _update_call(harness["conn"])
        assert params["new_status"] == "failed"
        assert params["status_detail"] == "insufficient_funds"
        # A failure may only overwrite a pending row — never un-succeed one.
        assert params["allowed"] == ["pending"]

    def test_a_refund_event_flips_the_row_to_refunded(self, harness: dict[str, Any]) -> None:
        """A refund issued in the practice's own dashboard is the ONLY way the
        ledger learns about one."""
        harness["conn"].current_status = "succeeded"
        event = _event("charge.refunded", _ours({"id": "ch_1", "payment_intent": "pi_ours"}))

        response = _post(harness, event)

        assert response.status_code == 200
        _, params = _update_call(harness["conn"])
        assert params["new_status"] == "refunded"
        assert params["pi"] == "pi_ours"
        assert params["status_detail"] is None

    def test_an_unhandled_event_type_is_acknowledged_without_touching_a_practice(
        self, harness: dict[str, Any]
    ) -> None:
        response = _post(harness, _event("payment_intent.created", {"id": "pi_1"}))
        assert response.status_code == 200
        assert harness["conn"].statements == []

    def test_an_unknown_practice_is_acknowledged(self, harness: dict[str, Any]) -> None:
        harness["session"]._practice = None

        response = _post(harness, _event("payment_intent.succeeded", _ours({"id": "pi_ours"})))

        assert response.status_code == 200
        assert harness["conn"].statements == []
        assert [row.event_id for row in harness["session"].added] == ["evt_1"]

    def test_a_refund_of_a_charge_with_no_payment_intent_is_recorded(
        self, harness: dict[str, Any]
    ) -> None:
        """This application only ever charges through a PaymentIntent, so a
        charge with none can never match a ledger row. Nothing a redelivery
        could fix, so this one IS recorded."""
        response = _post(
            harness, _event("charge.refunded", {"id": "ch_legacy", "payment_intent": None})
        )

        assert response.status_code == 200
        assert harness["conn"].statements == []
        assert [row.event_id for row in harness["session"].added] == ["evt_1"]


# ---------------------------------------------------------------------------
# Tenant resolution
# ---------------------------------------------------------------------------


class TestPracticeResolution:
    def test_a_multi_practice_deployment_refuses_to_guess(self, harness: dict[str, Any]) -> None:
        """With several practices in one deployment, an event that names none
        cannot be placed. Acknowledge it rather than picking a schema."""
        event = _event(
            "payment_intent.succeeded",
            {
                "id": "pi_ours",
                "metadata": {"pablo_charge_id": _CHARGE_ID, "pablo_user_id": _USER_ID},
            },
        )

        response = _post(harness, event)

        assert response.status_code == 200
        assert harness["conn"].statements == []


class TestProcessedEventRow:
    def test_the_processor_event_time_is_recorded(self, harness: dict[str, Any]) -> None:
        _post(harness, _event("payment_intent.succeeded", _ours({"id": "pi_ours"})))

        row = harness["session"].added[0]
        assert row.event_type == "payment_intent.succeeded"
        assert row.event_created_at == datetime.fromtimestamp(1_760_000_000, tz=UTC)
        assert row.processed_at is not None


# ---------------------------------------------------------------------------
# Disputes
# ---------------------------------------------------------------------------


class TestDisputes:
    def test_a_dispute_created_event_marks_the_row_disputed(self, harness: dict[str, Any]) -> None:
        harness["conn"].current_status = "succeeded"
        event = _event(
            "charge.dispute.created", _ours_dispute({"id": "dp_1", "reason": "fraudulent"})
        )

        response = _post(harness, event)

        assert response.status_code == 200
        _, params = _update_call(harness["conn"])
        assert params["new_status"] == "disputed"
        assert params["status_detail"] == "fraudulent"
        assert params["pi"] == "pi_ours"
        # A dispute can only ever open against a charge that succeeded — never
        # un-refund or re-dispute a row.
        assert params["allowed"] == ["succeeded"]

    def test_a_dispute_closed_won_returns_the_row_to_succeeded(
        self, harness: dict[str, Any]
    ) -> None:
        """Won is still a successful payment — the row must not stay
        ``disputed`` or, worse, read as ``refunded``."""
        harness["conn"].current_status = "disputed"
        event = _event("charge.dispute.closed", _ours_dispute({"id": "dp_1", "status": "won"}))

        response = _post(harness, event)

        assert response.status_code == 200
        _, params = _update_call(harness["conn"])
        assert params["new_status"] == "succeeded"
        assert params["status_detail"] == "won"

    def test_a_dispute_closed_lost_records_funds_gone(self, harness: dict[str, Any]) -> None:
        """Lost is money gone, but it is not a refund: nobody at the practice
        issued one, and the ledger should say so distinctly."""
        harness["conn"].current_status = "disputed"
        event = _event("charge.dispute.closed", _ours_dispute({"id": "dp_1", "status": "lost"}))

        response = _post(harness, event)

        assert response.status_code == 200
        _, params = _update_call(harness["conn"])
        assert params["new_status"] == "dispute_lost"
        assert params["status_detail"] == "lost"
        assert params["allowed"] == ["disputed"]

    def test_a_dispute_on_a_foreign_charge_is_recorded_and_200s(
        self, harness: dict[str, Any]
    ) -> None:
        """A dispute with no expanded charge (or one that carries none of our
        metadata) discloses no owner — the cardholder's bank raised it, not a
        call this application made — so it reads exactly like any other charge
        this application never touched."""
        response = _post(
            harness,
            _event("charge.dispute.created", {"id": "dp_1", "payment_intent": "pi_theirs"}),
        )

        assert response.status_code == 200
        assert [row.event_id for row in harness["session"].added] == ["evt_1"]
        assert harness["conn"].statements == []

    def test_a_dispute_matching_no_ledger_row_is_not_recorded(
        self, harness: dict[str, Any]
    ) -> None:
        harness["conn"].current_status = None
        event = _event(
            "charge.dispute.created", _ours_dispute({"id": "dp_1", "reason": "duplicate"})
        )

        response = _post(harness, event)

        assert response.status_code == 503
        assert harness["session"].added == []


# ---------------------------------------------------------------------------
# Processor fees
# ---------------------------------------------------------------------------


class TestFees:
    def test_a_success_event_captures_the_fee_when_the_balance_transaction_is_expanded(
        self, harness: dict[str, Any]
    ) -> None:
        event = _event(
            "payment_intent.succeeded",
            _ours(
                {
                    "id": "pi_ours",
                    "latest_charge": {
                        "balance_transaction": {"amount": 15000, "fee": 465, "net": 14535},
                    },
                }
            ),
        )

        response = _post(harness, event)

        assert response.status_code == 200
        _, params = _update_call(harness["conn"])
        assert params["fee_cents"] == 465
        assert params["net_cents"] == 14535

    def test_a_success_event_leaves_the_fee_null_when_not_yet_settled(
        self, harness: dict[str, Any]
    ) -> None:
        """Some payment methods settle their balance transaction after the
        charge itself succeeds. That must not be recorded as a zero fee, and
        must not fail the reconciliation — the charge really did succeed."""
        event = _event(
            "payment_intent.succeeded", _ours({"id": "pi_ours", "latest_charge": "ch_pending"})
        )

        response = _post(harness, event)

        assert response.status_code == 200
        _, params = _update_call(harness["conn"])
        assert params["new_status"] == "succeeded"
        assert params["fee_cents"] is None
        assert params["net_cents"] is None

    def test_a_refund_event_captures_the_fee_from_its_own_balance_transaction(
        self, harness: dict[str, Any]
    ) -> None:
        """``charge.refunded``'s ``data.object`` already is the Charge, so the
        balance transaction is one level shallower than on a PaymentIntent
        event."""
        harness["conn"].current_status = "succeeded"
        event = _event(
            "charge.refunded",
            _ours(
                {
                    "id": "ch_1",
                    "payment_intent": "pi_ours",
                    "balance_transaction": {"amount": 15000, "fee": 465, "net": 14535},
                }
            ),
        )

        response = _post(harness, event)

        assert response.status_code == 200
        _, params = _update_call(harness["conn"])
        assert params["fee_cents"] == 465
        assert params["net_cents"] == 14535

    def test_a_dispute_event_does_not_touch_the_fee(self, harness: dict[str, Any]) -> None:
        harness["conn"].current_status = "succeeded"
        event = _event(
            "charge.dispute.created", _ours_dispute({"id": "dp_1", "reason": "fraudulent"})
        )

        response = _post(harness, event)

        assert response.status_code == 200
        _, params = _update_call(harness["conn"])
        assert params["fee_cents"] is None
        assert params["net_cents"] is None


# ---------------------------------------------------------------------------
# Dispute ownership and the dispute hook
# ---------------------------------------------------------------------------


@pytest.fixture
def dispute_events() -> Any:
    received: list[PaymentDisputeEvent] = []
    clear_payment_dispute_hooks()
    register_payment_dispute_hook(received.append)
    yield received
    clear_payment_dispute_hooks()


def _dispute(payment_intent: str = "pi_ours", **fields: Any) -> dict[str, Any]:
    return _ours_dispute(
        {
            "id": "dp_1",
            "object": "dispute",
            "amount": 15000,
            "currency": "usd",
            "reason": "fraudulent",
            "status": "needs_response",
            "evidence_details": {"due_by": 1_761_000_000, "has_evidence": False},
            **fields,
        },
        payment_intent=payment_intent,
    )


class TestDisputeOwnership:
    def test_ownership_is_read_off_the_payment_intent_on_the_events_account(
        self, harness: dict[str, Any]
    ) -> None:
        harness["conn"].current_status = "succeeded"
        event = {**_event("charge.dispute.created", _dispute()), "account": "acct_practice"}

        response = _post(harness, event)

        assert response.status_code == 200
        assert harness["processor"].calls == [("/v1/payment_intents/pi_ours", "acct_practice")]
        _, params = _update_call(harness["conn"])
        assert params["new_status"] == "disputed"

    def test_a_processor_that_cannot_answer_leaves_the_event_for_redelivery(
        self, harness: dict[str, Any], dispute_events: list[PaymentDisputeEvent]
    ) -> None:
        harness["processor"].down = True

        response = _post(harness, _event("charge.dispute.created", _dispute()))

        assert response.status_code == 503
        assert harness["session"].added == []
        assert harness["conn"].statements == []
        assert dispute_events == []


class TestDisputeHook:
    def test_an_opened_dispute_reaches_the_hook_once(
        self, harness: dict[str, Any], dispute_events: list[PaymentDisputeEvent]
    ) -> None:
        harness["conn"].current_status = "succeeded"

        response = _post(harness, _event("charge.dispute.created", _dispute()))

        assert response.status_code == 200
        assert dispute_events == [
            PaymentDisputeEvent(
                kind="opened",
                practice_id=_PRACTICE_ID,
                practice_schema=_SCHEMA,
                charge_id=_CHARGE_ID,
                dispute_id="dp_1",
                payment_intent_id="pi_ours",
                amount_cents=15000,
                currency="usd",
                reason="fraudulent",
                evidence_due_by=datetime.fromtimestamp(1_761_000_000, tz=UTC),
                outcome=None,
            )
        ]

    def test_a_closed_dispute_carries_its_outcome(
        self, harness: dict[str, Any], dispute_events: list[PaymentDisputeEvent]
    ) -> None:
        harness["conn"].current_status = "disputed"

        _post(harness, _event("charge.dispute.closed", _dispute(status="lost")))

        [event] = dispute_events
        assert (event.kind, event.outcome) == ("closed", "lost")

    def test_a_redelivered_event_fires_nothing(
        self, harness: dict[str, Any], dispute_events: list[PaymentDisputeEvent]
    ) -> None:
        harness["conn"].current_status = "succeeded"
        event = _event("charge.dispute.created", _dispute())

        _post(harness, event)
        _post(harness, event)

        assert len(dispute_events) == 1

    def test_a_stale_event_fires_nothing(
        self, harness: dict[str, Any], dispute_events: list[PaymentDisputeEvent]
    ) -> None:
        harness["conn"].current_status = "refunded"

        response = _post(harness, _event("charge.dispute.created", _dispute()))

        assert response.status_code == 200
        assert dispute_events == []

    def test_a_dispute_on_a_charge_we_did_not_make_fires_nothing(
        self, harness: dict[str, Any], dispute_events: list[PaymentDisputeEvent]
    ) -> None:
        event = _event("charge.dispute.created", _dispute(payment_intent="pi_theirs"))

        response = _post(harness, event)

        assert response.status_code == 200
        assert harness["conn"].statements == []
        assert dispute_events == []

    def test_a_raising_hook_changes_neither_the_answer_nor_the_ledger(
        self,
        harness: dict[str, Any],
        dispute_events: list[PaymentDisputeEvent],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        def _explode(event: PaymentDisputeEvent) -> None:
            raise RuntimeError(f"mail is down: {event.amount_cents} {event.currency}")

        register_payment_dispute_hook(_explode)
        harness["conn"].current_status = "succeeded"

        with caplog.at_level(logging.WARNING):
            response = _post(harness, _event("charge.dispute.created", _dispute()))

        assert response.status_code == 200
        _, params = _update_call(harness["conn"])
        assert params["new_status"] == "disputed"
        assert len(dispute_events) == 1
        assert f"charge_id={_CHARGE_ID}" in caplog.text
        assert "15000" not in caplog.text
        assert "mail is down" not in caplog.text


# ---------------------------------------------------------------------------
# Captured processor events
# ---------------------------------------------------------------------------

_CAPTURED = Path(__file__).parent / "fixtures" / "stripe_disputes"


def _captured(name: str) -> dict[str, Any]:
    event: dict[str, Any] = json.loads((_CAPTURED / name).read_text())
    return event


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
        assert _post(harness, created).status_code == 200
        _, opened_update = _update_call(harness["conn"])
        assert opened_update["new_status"] == "disputed"
        assert len(dispute_events) == 1

        harness["conn"].statements.clear()
        harness["conn"].current_status = "disputed"
        assert _post(harness, closed).status_code == 200
        _, closed_update = _update_call(harness["conn"])
        assert closed_update["new_status"] == "succeeded"

        assert harness["processor"].calls == [(f"/v1/payment_intents/{intent_id}", None)] * 2
        opened, resolved = dispute_events
        assert (opened.kind, opened.outcome, opened.reason) == ("opened", None, "fraudulent")
        assert (resolved.kind, resolved.outcome) == ("closed", "won")
        for event in (opened, resolved):
            assert event.charge_id == _CHARGE_ID
            assert event.dispute_id == "du_test_dispute"
            assert event.payment_intent_id == intent_id
            assert (event.amount_cents, event.currency) == (1500, "usd")
        due_by = created["data"]["object"]["evidence_details"]["due_by"]
        assert opened.evidence_due_by == datetime.fromtimestamp(due_by, tz=UTC)
