# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The Authorize.Net webhook: signature, dedupe, ours-or-foreign, and what each event writes."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from app.db.platform_models import PracticeRow
from app.payments import reconcile
from app.payments.provider import register_payment_credential_provider
from app.routes import payment_webhooks
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.authorizenet_fakes import (
    CREDENTIALS,
    OLD_SIGNATURE_KEY,
    SIGNATURE_KEY,
    TRANSACTION_KEY,
    FakeGateway,
    error,
    gateway_fixture,
    ok,
)
from tests.payment_webhook_fakes import (
    OUR_METADATA,
    PRACTICE_ID,
    FakeConn,
    FakeEngine,
    FakePlatformSession,
    FakePractice,
    Settings,
    update_call,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

__all__ = ["gateway_fixture"]

_CHARGE = "60000000001"
_REFUND = "60000000002"
_INVOICE = "pb0123456789abcdef01"
_AUTHCAPTURE = "net.authorize.payment.authcapture.created"


_OTHER_PRACTICE = "practice-2"


class _TwoPracticeSession(FakePlatformSession):
    """Knows ``PRACTICE_ID`` and one other practice, and no third."""

    def get(self, model: type, key: Any) -> Any:
        if model is PracticeRow and key not in (PRACTICE_ID, _OTHER_PRACTICE):
            return None
        return super().get(model, key)


class _Provider:
    def __init__(self) -> None:
        self.credentials = CREDENTIALS

    def credentials_for_practice(self, practice_id: str | None) -> Any:
        return self.credentials


class _Harness:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, gateway: FakeGateway) -> None:
        self.conn = FakeConn("pending")
        self.session = _TwoPracticeSession(practice=FakePractice(), processed_ids=set())
        self.gateway = gateway
        self.provider = _Provider()
        self.transactions: dict[str, dict[str, Any]] = {}
        monkeypatch.setattr(payment_webhooks, "get_settings", Settings)
        monkeypatch.setattr(reconcile, "get_engine", lambda: FakeEngine(self.conn))
        monkeypatch.setattr(reconcile, "create_standalone_session", lambda: self.session)
        register_payment_credential_provider(self.provider)
        gateway.on("getTransactionDetailsRequest", self._details)
        app = FastAPI()
        app.include_router(payment_webhooks.router)
        self.client = TestClient(app, raise_server_exceptions=False)

    def _details(self, sent: dict[str, Any]) -> dict[str, Any]:
        return ok(transaction=self.transactions[sent["transId"]])

    def charge(self, *, fields: dict[str, str] | None = OUR_METADATA, reason: int = 1) -> None:
        transaction: dict[str, Any] = {
            "transId": _CHARGE,
            "responseReasonCode": reason,
            "order": {"invoiceNumber": _INVOICE},
        }
        if fields is not None:
            transaction["userFields"] = {
                "userField": [{"name": k, "value": v} for k, v in fields.items()]
            }
        self.transactions[_CHARGE] = transaction

    def post(
        self,
        event_type: str,
        *,
        notification_id: str = "n-1",
        transaction_id: str = _CHARGE,
        response_code: int = 1,
        key: str = SIGNATURE_KEY,
        signature: str | None = None,
        practice_id: str = PRACTICE_ID,
        tamper: bool = False,
        lowercase: bool = False,
    ) -> Any:
        body = json.dumps(
            {
                "notificationId": notification_id,
                "eventType": event_type,
                "eventDate": "2026-12-14T17:00:00.000Z",
                "webhookId": "webhook-1",
                "payload": {
                    "responseCode": response_code,
                    "entityName": "transaction",
                    "id": transaction_id,
                },
            }
        ).encode()
        if signature is None:
            digest = hmac.new(key.encode(), body, hashlib.sha512).hexdigest().upper()
            signature = f"sha512={digest.lower() if lowercase else digest}"
        if tamper:
            body = body.replace(b'"n-1"', b'"n-2"')
        headers = {"X-ANET-Signature": signature} if signature else {}
        path = payment_webhooks.AUTHORIZENET_WEBHOOK_PATH.format(practice_id=practice_id)
        return self.client.post(path, content=body, headers=headers)


@pytest.fixture(name="harness")
def harness_fixture(monkeypatch: pytest.MonkeyPatch, gateway: FakeGateway) -> Iterator[_Harness]:
    harness = _Harness(monkeypatch, gateway)
    yield harness
    register_payment_credential_provider(None)


class TestSignature:
    def test_a_signed_delivery_settles_the_charge(self, harness: _Harness) -> None:
        harness.charge()
        response = harness.post(_AUTHCAPTURE)
        assert response.status_code == 200, response.text
        _, params = update_call(harness.conn)
        assert (params["processor"], params["pi"], params["new_status"]) == (
            "authorizenet",
            _INVOICE,
            "succeeded",
        )
        assert params["fee_cents"] is None
        assert params["net_cents"] is None
        assert harness.session.processed_ids == {"authorizenet:n-1"}

    def test_lowercase_hex_and_the_previous_key_verify(self, harness: _Harness) -> None:
        harness.charge()
        assert harness.post(_AUTHCAPTURE, key=OLD_SIGNATURE_KEY).status_code == 200
        assert harness.post(_AUTHCAPTURE, notification_id="n-9", lowercase=True).status_code == 200

    @pytest.mark.parametrize(
        "knobs",
        [
            {"tamper": True},
            {"signature": ""},
            {"signature": "sha256=ABC"},
            {"key": "some-other-key"},
            {"practice_id": "practice-unknown"},
        ],
        ids=["one-byte", "missing", "malformed", "wrong-key", "unknown-practice"],
    )
    def test_everything_else_is_the_same_401(self, harness: _Harness, knobs: Any) -> None:
        harness.charge()
        response = harness.post(_AUTHCAPTURE, **knobs)
        assert response.status_code == 401
        assert response.json() == {"detail": "invalid webhook signature"}
        assert harness.conn.statements == []
        assert harness.gateway.sent == []

    def test_an_empty_previous_key_verifies_nothing(self, harness: _Harness) -> None:
        harness.provider.credentials = replace(CREDENTIALS, webhook_signing_key_previous="")
        harness.charge()
        assert harness.post(_AUTHCAPTURE, key="some-other-key").status_code == 401
        assert harness.post(_AUTHCAPTURE).status_code == 200

    def test_a_practice_not_on_authorizenet_is_the_same_401(self, harness: _Harness) -> None:
        harness.provider.credentials = replace(CREDENTIALS, processor="stripe")
        response = harness.post(_AUTHCAPTURE)
        assert response.status_code == 401
        assert response.json() == {"detail": "invalid webhook signature"}


class TestOursOrNot:
    def test_a_redelivery_is_deduped_before_the_gateway_is_asked(self, harness: _Harness) -> None:
        harness.charge()
        assert harness.post(_AUTHCAPTURE).status_code == 200
        reads = len(harness.gateway.sent)
        again = harness.post(_AUTHCAPTURE)
        assert again.json() == {"status": "ok", "deduped": "true"}
        assert len(harness.gateway.sent) == reads

    def test_the_practices_own_charge_is_recorded_and_left_alone(self, harness: _Harness) -> None:
        harness.charge(fields=None)
        assert harness.post(_AUTHCAPTURE).status_code == 200
        assert harness.conn.statements == []
        assert harness.session.processed_ids == {"authorizenet:n-1"}

    def test_a_charge_naming_another_practice_is_foreign(
        self, harness: _Harness, caplog: pytest.LogCaptureFixture
    ) -> None:
        # The other practice exists here, so only the path's practice id keeps
        # this delivery from writing to its ledger.
        harness.charge(fields={**OUR_METADATA, "pablo_practice_id": _OTHER_PRACTICE})
        with caplog.at_level(logging.WARNING):
            assert harness.post(_AUTHCAPTURE).status_code == 200
        assert harness.conn.statements == []
        assert "payment_webhook_practice_mismatch" in caplog.text


class TestWhatEachEventWrites:
    def test_a_refund_is_read_through_to_the_charge(self, harness: _Harness) -> None:
        harness.conn.current_status = "succeeded"
        harness.charge()
        harness.transactions[_REFUND] = {"transId": _REFUND, "refTransId": _CHARGE}
        response = harness.post("net.authorize.payment.refund.created", transaction_id=_REFUND)
        assert response.status_code == 200, response.text
        _, params = update_call(harness.conn)
        assert (params["pi"], params["new_status"], params["status_detail"]) == (
            _INVOICE,
            "refunded",
            None,
        )
        asked = [sent["transId"] for name, _, sent in harness.gateway.sent]
        assert asked == [_REFUND, _CHARGE]

    def test_a_void_is_a_refund_marked_voided(self, harness: _Harness) -> None:
        harness.conn.current_status = "succeeded"
        harness.charge()
        assert harness.post("net.authorize.payment.void.created").status_code == 200
        assert (harness.conn.current_status, harness.conn.status_detail) == (
            "refunded",
            "voided",
        )

    def test_a_held_charge_succeeds_once_approved(self, harness: _Harness) -> None:
        harness.charge(reason=252)
        assert harness.post(_AUTHCAPTURE, response_code=4).status_code == 200
        assert (harness.conn.current_status, harness.conn.status_detail) == (
            "failed",
            "held_for_review",
        )
        response = harness.post("net.authorize.payment.fraud.approved", notification_id="n-2")
        assert response.status_code == 200, response.text
        assert harness.conn.current_status == "succeeded"

    def test_a_decline_carries_the_uis_token(self, harness: _Harness) -> None:
        harness.charge(reason=8)
        assert harness.post(_AUTHCAPTURE, response_code=2).status_code == 200
        assert (harness.conn.current_status, harness.conn.status_detail) == (
            "failed",
            "expired_card",
        )

    def test_an_event_this_engine_does_not_act_on_is_a_200(self, harness: _Harness) -> None:
        response = harness.post("net.authorize.customer.created")
        assert response.status_code == 200
        assert harness.gateway.sent == []


class TestWhenTheGatewayCannotBeRead:
    @pytest.mark.parametrize(
        ("answer", "logged"),
        [
            (error("E00011", "Access denied."), "authorizenet_details_disabled"),
            (error("E00001", "An error occurred."), "authorizenet_api_error"),
        ],
    )
    def test_the_delivery_is_retried_and_nothing_recorded(
        self,
        harness: _Harness,
        caplog: pytest.LogCaptureFixture,
        answer: dict[str, Any],
        logged: str,
    ) -> None:
        harness.gateway.on("getTransactionDetailsRequest", answer)
        with caplog.at_level(logging.ERROR):
            response = harness.post(_AUTHCAPTURE)
        assert response.status_code == 503
        assert harness.session.processed_ids == set()
        assert harness.conn.statements == []
        assert logged in caplog.text


def test_no_key_reaches_a_log_line(harness: _Harness, caplog: pytest.LogCaptureFixture) -> None:
    harness.charge()
    with caplog.at_level(logging.DEBUG):
        harness.post(_AUTHCAPTURE)
        harness.post(_AUTHCAPTURE, key="wrong", notification_id="n-3")
    for secret in (SIGNATURE_KEY, OLD_SIGNATURE_KEY, TRANSACTION_KEY):
        assert secret not in caplog.text
    assert "payment_webhook_processed" in caplog.text
