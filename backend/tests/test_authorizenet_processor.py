# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The Authorize.Net adapter against a stand-in gateway: requests, mappings, idempotency."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from typing import Any

import httpx
import pytest
from app.payments.authorizenet import AuthorizeNetProcessor
from app.payments.authorizenet import client as anet_client
from app.payments.processor import ChargeAttempt, ChargeRequest
from fastapi import HTTPException

from tests.authorizenet_fakes import (
    BOM,
    CARD_TOKEN,
    CREDENTIALS,
    TRANSACTION_KEY,
    FakeGateway,
    error,
    gateway_fixture,
    ok,
    transaction_response,
)
from tests.test_patient_payments import _PATIENT_ID, _client, _FakePatients, _FakePayments

__all__ = ["gateway_fixture"]

_PROCESSOR = AuthorizeNetProcessor()
_CARD = "900001/800001"
_METADATA = {"pablo_charge_id": "charge-1", "pablo_user_id": "user-1"}


def _charge(**overrides: Any) -> ChargeRequest:
    fields: dict[str, Any] = {
        "amount_cents": 12_005,
        "currency": "usd",
        "customer_id": "900001",
        "payment_method_id": _CARD,
        "metadata": _METADATA,
        "application_fee_cents": 0,
        "idempotency_key": "patient-charge-create:charge-1",
    }
    return ChargeRequest(**(fields | overrides))


def _confirm(charge: ChargeRequest | None = None) -> ChargeAttempt:
    charge = charge or _charge()
    payment_id = _PROCESSOR.create_charge(CREDENTIALS, charge)
    return _PROCESSOR.confirm_charge(CREDENTIALS, payment_id, charge, idempotency_key="k")


class TestTheRequest:
    def test_keys_go_in_schema_order_with_the_merchant_first(self, gateway: FakeGateway) -> None:
        gateway.on("createTransactionRequest", transaction_response("1"))
        _confirm()
        [(name, raw, _)] = gateway.sent
        request = json.loads(raw)[name]
        assert list(request) == ["merchantAuthentication", "transactionRequest"]
        assert list(request["transactionRequest"]) == [
            "transactionType",
            "amount",
            "profile",
            "order",
            "transactionSettings",
            "userFields",
        ]
        assert request["merchantAuthentication"] == {
            "name": "api-login",
            "transactionKey": TRANSACTION_KEY,
        }

    def test_the_sandbox_and_production_go_to_their_own_gateways(
        self, gateway: FakeGateway
    ) -> None:
        gateway.on("getCustomerPaymentProfileRequest", ok(paymentProfile={}))
        _PROCESSOR.read_card(CREDENTIALS, _CARD)
        live = replace(CREDENTIALS, sandbox=False)
        _PROCESSOR.read_card(live, _CARD)
        assert gateway.urls == [
            "https://apitest.authorize.net/xml/v1/request.api",
            "https://api.authorize.net/xml/v1/request.api",
        ]

    @pytest.mark.parametrize(
        ("cents", "amount"), [(12_005, "120.05"), (5, "0.05"), (100, "1.00"), (123_456, "1234.56")]
    )
    def test_amounts_are_two_decimal_strings_from_cents(
        self, gateway: FakeGateway, cents: int, amount: str
    ) -> None:
        gateway.on("createTransactionRequest", transaction_response("1"))
        _confirm(_charge(amount_cents=cents))
        assert gateway.body("createTransactionRequest")["transactionRequest"]["amount"] == amount

    def test_the_byte_order_mark_is_read_past(self, gateway: FakeGateway) -> None:
        # The fake starts every answer with the mark, as the gateway does.
        gateway.on("createCustomerProfileRequest", ok(customerProfileId="900001"))
        assert gateway.answer_bytes("createCustomerProfileRequest").startswith(BOM)
        key = "patient-customer-create:p"
        assert _PROCESSOR.create_customer(CREDENTIALS, metadata={}, idempotency_key=key) == (
            "900001"
        )

    def test_a_charge_is_never_resent_but_a_read_is_retried_once(
        self, gateway: FakeGateway
    ) -> None:
        gateway.on("createTransactionRequest", httpx.ConnectError("down"))
        with pytest.raises(HTTPException) as charge:
            _confirm()
        assert charge.value.status_code == 502
        assert gateway.names() == ["createTransactionRequest"]

        gateway.on(
            "getCustomerPaymentProfileRequest",
            httpx.ConnectError("down"),
            ok(paymentProfile={}),
        )
        _PROCESSOR.read_card(CREDENTIALS, _CARD)
        assert gateway.names().count("getCustomerPaymentProfileRequest") == 2


class TestCustomers:
    def test_no_name_or_contact_is_sent(self, gateway: FakeGateway) -> None:
        gateway.on("createCustomerProfileRequest", ok(customerProfileId="900001"))
        _PROCESSOR.create_customer(
            CREDENTIALS, metadata={"pablo_patient_id": "p-1"}, idempotency_key="key-1"
        )
        profile = gateway.body("createCustomerProfileRequest")["profile"]
        assert list(profile) == ["merchantCustomerId", "description"]
        assert profile["description"] == "p-1"
        assert len(profile["merchantCustomerId"]) == 20

    def test_a_double_click_finds_the_first_profile(self, gateway: FakeGateway) -> None:
        gateway.on(
            "createCustomerProfileRequest",
            error("E00039", "A duplicate record with ID 900001 already exists."),
        )
        assert _PROCESSOR.create_customer(CREDENTIALS, metadata={}, idempotency_key="k") == (
            "900001"
        )

    def test_another_error_is_a_502(self, gateway: FakeGateway) -> None:
        gateway.on("createCustomerProfileRequest", error("E00007", "User authentication failed"))
        with pytest.raises(HTTPException) as raised:
            _PROCESSOR.create_customer(CREDENTIALS, metadata={}, idempotency_key="k")
        assert raised.value.status_code == 502


class TestSavedCards:
    def test_the_token_becomes_a_payment_profile(self, gateway: FakeGateway) -> None:
        gateway.on(
            "createCustomerPaymentProfileRequest",
            ok(customerProfileId="900001", customerPaymentProfileId="800001"),
        )
        setup = _PROCESSOR.read_card_setup(CREDENTIALS, CARD_TOKEN, customer_id="900001")
        assert (setup.customer_id, setup.payment_method_id) == ("900001", _CARD)
        sent = gateway.body("createCustomerPaymentProfileRequest")
        assert list(sent) == [
            "merchantAuthentication",
            "customerProfileId",
            "paymentProfile",
            "validationMode",
        ]
        assert sent["paymentProfile"]["payment"]["opaqueData"] == {
            "dataDescriptor": "COMMON.ACCEPT.INAPP.PAYMENT",
            "dataValue": CARD_TOKEN,
        }
        assert sent["validationMode"] == "testMode"

    def test_the_same_card_again_returns_the_existing_profile(self, gateway: FakeGateway) -> None:
        gateway.on(
            "createCustomerPaymentProfileRequest",
            error(
                "E00039",
                "A duplicate customer payment profile already exists.",
                customerProfileId="900001",
                customerPaymentProfileId="800001",
            ),
        )
        setup = _PROCESSOR.read_card_setup(CREDENTIALS, CARD_TOKEN, customer_id="900001")
        assert setup.payment_method_id == _CARD

    def test_a_declined_validation_saves_nothing(self, gateway: FakeGateway) -> None:
        gateway.on(
            "createCustomerPaymentProfileRequest",
            error("E00027", "The transaction was unsuccessful."),
        )
        setup = _PROCESSOR.read_card_setup(CREDENTIALS, CARD_TOKEN, customer_id="900001")
        assert setup.payment_method_id is None

    @pytest.mark.parametrize(
        ("card_type", "brand"),
        [
            ("Visa", "visa"),
            ("MasterCard", "mastercard"),
            ("AmericanExpress", "amex"),
            ("Discover", "discover"),
            ("JCB", "jcb"),
            ("DinersClub", "diners"),
            ("SomethingNew", None),
        ],
    )
    def test_the_card_reads_back_in_the_uis_brand_tokens(
        self, gateway: FakeGateway, card_type: str, brand: str | None
    ) -> None:
        card = {"cardNumber": "XXXX1111", "expirationDate": "2031-07", "cardType": card_type}
        gateway.on(
            "getCustomerPaymentProfileRequest",
            ok(paymentProfile={"payment": {"creditCard": card}}),
        )
        details = _PROCESSOR.read_card(CREDENTIALS, _CARD)
        assert (details.brand, details.last4, details.exp_month, details.exp_year) == (
            brand,
            "1111",
            7,
            2031,
        )
        sent = gateway.body("getCustomerPaymentProfileRequest")
        assert sent["customerProfileId"] == "900001"
        assert sent["customerPaymentProfileId"] == "800001"
        assert sent["unmaskExpirationDate"] is True


class TestCharges:
    def test_creating_a_charge_calls_nothing(self, gateway: FakeGateway) -> None:
        reference = _PROCESSOR.create_charge(CREDENTIALS, _charge())
        assert gateway.sent == []
        assert len(reference) <= 20
        assert reference == _PROCESSOR.create_charge(CREDENTIALS, _charge())

    @pytest.mark.parametrize(
        "overrides", [{"application_fee_cents": 1}, {"currency": "eur"}], ids=["fee", "currency"]
    )
    def test_a_fee_or_another_currency_is_refused_before_the_gateway(
        self, gateway: FakeGateway, overrides: dict[str, Any]
    ) -> None:
        with pytest.raises(HTTPException) as raised:
            _PROCESSOR.create_charge(CREDENTIALS, _charge(**overrides))
        assert raised.value.status_code == 502
        assert gateway.sent == []

    def test_the_invoice_and_metadata_travel_with_the_charge(self, gateway: FakeGateway) -> None:
        gateway.on("createTransactionRequest", transaction_response("1"))
        assert _confirm() == ChargeAttempt(succeeded=True, detail=None)
        sent = gateway.body("createTransactionRequest")["transactionRequest"]
        assert sent["order"]["invoiceNumber"] == _PROCESSOR.create_charge(CREDENTIALS, _charge())
        assert sent["profile"] == {
            "customerProfileId": "900001",
            "paymentProfile": {"paymentProfileId": "800001"},
        }
        assert sent["userFields"]["userField"] == [
            {"name": "pablo_charge_id", "value": "charge-1"},
            {"name": "pablo_user_id", "value": "user-1"},
        ]
        assert sent["transactionSettings"]["setting"] == [
            {"settingName": "duplicateWindow", "settingValue": "28800"}
        ]

    @pytest.mark.parametrize(
        ("reason", "token"),
        [
            ("2", "generic_decline"),
            ("8", "expired_card"),
            ("6", "incorrect_number"),
            ("44", "incorrect_cvc"),
            ("27", "incorrect_zip"),
            ("999", "processing_error"),
        ],
    )
    def test_a_decline_is_an_outcome_with_the_uis_token(
        self, gateway: FakeGateway, reason: str, token: str
    ) -> None:
        gateway.on("createTransactionRequest", transaction_response("2", reason))
        assert _confirm() == ChargeAttempt(succeeded=False, detail=token)

    def test_a_charge_held_for_review_reads_failed_held(self, gateway: FakeGateway) -> None:
        gateway.on("createTransactionRequest", transaction_response("4", "252"))
        assert _confirm() == ChargeAttempt(succeeded=False, detail="held_for_review")

    @pytest.mark.parametrize(
        ("listed_status", "attempt"),
        [
            ("capturedPendingSettlement", ChargeAttempt(succeeded=True, detail=None)),
            ("declined", ChargeAttempt(succeeded=False, detail="generic_decline")),
            ("FDSPendingReview", ChargeAttempt(succeeded=False, detail="held_for_review")),
        ],
    )
    def test_a_retried_confirm_answers_with_the_first_transaction(
        self, gateway: FakeGateway, listed_status: str, attempt: ChargeAttempt
    ) -> None:
        payment_id = _PROCESSOR.create_charge(CREDENTIALS, _charge())
        gateway.on("createTransactionRequest", transaction_response("3", "11"))
        listed = [
            {"transId": "1", "invoiceNumber": "pbsomethingelse", "transactionStatus": "declined"},
            {"transId": "2", "invoiceNumber": payment_id, "transactionStatus": listed_status},
        ]
        gateway.on("getTransactionListForCustomerRequest", ok(transactions={"transaction": listed}))
        assert _confirm() == attempt
        assert gateway.names() == [
            "createTransactionRequest",
            "getTransactionListForCustomerRequest",
        ]

    def test_a_duplicate_the_list_cannot_find_stays_unknown(self, gateway: FakeGateway) -> None:
        gateway.on("createTransactionRequest", transaction_response("3", "11"))
        gateway.on("getTransactionListForCustomerRequest", ok(transactions={"transaction": []}))
        with pytest.raises(HTTPException) as raised:
            _confirm()
        assert raised.value.status_code == 502

    @pytest.mark.parametrize("code", ["E00007", "E00008", "E00009"])
    def test_an_api_error_is_a_502_logged_by_code_only(
        self, gateway: FakeGateway, code: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        gateway.on("createTransactionRequest", error(code, "User authentication failed"))
        with caplog.at_level(logging.ERROR), pytest.raises(HTTPException) as raised:
            _confirm()
        assert raised.value.status_code == 502
        assert f"authorizenet_api_error code={code}" in caplog.text
        assert TRANSACTION_KEY not in caplog.text


def _anet_client(payments: _FakePayments) -> Any:
    return _client(payments, _FakePatients(), credentials=CREDENTIALS)


class TestThroughTheRoutes:
    def test_a_card_is_added_and_charged(self, gateway: FakeGateway) -> None:
        payments = _FakePayments()
        client = _anet_client(payments)
        gateway.on("createCustomerProfileRequest", ok(customerProfileId="900001"))
        setup = client.post(f"/api/patients/{_PATIENT_ID}/payment-method/setup")
        assert setup.status_code == 200, setup.text
        assert setup.json() == {
            "client_secret": "900001",
            "publishable_key": "public-client-key",
            "stripe_account_id": None,
            "processor": "authorizenet",
            "api_login_id": "api-login",
            "accept_js_url": "https://jstest.authorize.net/v3/AcceptUI.js",
        }

        gateway.on(
            "createCustomerPaymentProfileRequest",
            ok(customerProfileId="900001", customerPaymentProfileId="800001"),
        )
        card = {"cardNumber": "XXXX1111", "expirationDate": "2031-07", "cardType": "Visa"}
        gateway.on(
            "getCustomerPaymentProfileRequest",
            ok(paymentProfile={"payment": {"creditCard": card}}),
        )
        saved = client.post(
            f"/api/patients/{_PATIENT_ID}/payment-method", json={"setup_intent_id": CARD_TOKEN}
        )
        assert saved.status_code == 200, saved.text
        assert (saved.json()["brand"], saved.json()["last4"]) == ("visa", "1111")
        assert payments.card is not None
        assert payments.card.stripe_payment_method_id == _CARD

        def _approve_after_the_row_has_the_reference(sent: dict[str, Any]) -> dict[str, Any]:
            invoice = sent["transactionRequest"]["order"]["invoiceNumber"]
            assert [c.stripe_payment_intent_id for c in payments.charges] == [invoice]
            return transaction_response("1")

        gateway.on("createTransactionRequest", _approve_after_the_row_has_the_reference)
        charged = client.post(f"/api/patients/{_PATIENT_ID}/charges", json={"amount_cents": 9_000})
        assert charged.status_code == 200, charged.text
        assert charged.json()["status"] == "succeeded"
        [row] = payments.charges
        assert row.processor_kind == "authorizenet"

    def test_a_declined_validation_is_a_409(self, gateway: FakeGateway) -> None:
        payments = _FakePayments()
        client = _anet_client(payments)
        gateway.on("createCustomerProfileRequest", ok(customerProfileId="900001"))
        client.post(f"/api/patients/{_PATIENT_ID}/payment-method/setup")
        gateway.on("createCustomerPaymentProfileRequest", error("E00027", "declined"))
        saved = client.post(
            f"/api/patients/{_PATIENT_ID}/payment-method", json={"setup_intent_id": CARD_TOKEN}
        )
        assert saved.status_code == 409

    def test_a_timed_out_charge_stays_pending(
        self, gateway: FakeGateway, caplog: pytest.LogCaptureFixture
    ) -> None:
        payments = _FakePayments()
        client = _anet_client(payments)
        gateway.on("createCustomerProfileRequest", ok(customerProfileId="900001"))
        client.post(f"/api/patients/{_PATIENT_ID}/payment-method/setup")
        gateway.on(
            "createCustomerPaymentProfileRequest",
            ok(customerProfileId="900001", customerPaymentProfileId="800001"),
        )
        gateway.on("getCustomerPaymentProfileRequest", ok(paymentProfile={}))
        client.post(
            f"/api/patients/{_PATIENT_ID}/payment-method", json={"setup_intent_id": CARD_TOKEN}
        )
        gateway.on("createTransactionRequest", httpx.ReadTimeout("slow"))
        with caplog.at_level(logging.DEBUG):
            charged = client.post(
                f"/api/patients/{_PATIENT_ID}/charges", json={"amount_cents": 9_000}
            )
        assert charged.status_code == 502
        [row] = payments.charges
        assert row.status == "pending"
        assert row.stripe_payment_intent_id
        assert gateway.names().count("createTransactionRequest") == 1
        for secret in (CARD_TOKEN, TRANSACTION_KEY):
            assert secret not in caplog.text


def test_the_client_returns_a_502_for_a_non_json_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        anet_client,
        "_http_client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"<html>"))
        ),
    )
    with pytest.raises(HTTPException) as raised:
        anet_client.anet_request(CREDENTIALS, "getCustomerPaymentProfileRequest", {})
    assert raised.value.status_code == 502
