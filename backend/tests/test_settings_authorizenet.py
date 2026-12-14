# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""PAYMENT_PROCESSOR=authorizenet refuses to start without what it needs."""

from __future__ import annotations

import pytest
from app.payments.provider import SettingsPaymentCredentialProvider
from app.settings import Settings

_KEYS = {
    "authorizenet_api_login_id": "api-login",
    "authorizenet_transaction_key": "transaction-key-for-tests",
    "authorizenet_client_key": "public-client-key",
    "authorizenet_signature_key": "signature-key-for-tests",
    "authorizenet_environment": "sandbox",
}


def _make(**overrides: object) -> Settings:
    return Settings(
        database_url="postgresql://x:x@localhost:5432/x",
        **overrides,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize("missing", sorted(_KEYS))
def test_each_setting_is_required_and_named(missing: str) -> None:
    keys = {name: value for name, value in _KEYS.items() if name != missing}
    with pytest.raises(ValueError, match=missing.upper()):
        _make(payment_processor="authorizenet", **keys)


def test_a_sandbox_gateway_refuses_production() -> None:
    with pytest.raises(ValueError, match="sandbox must not run in production"):
        _make(environment="production", payment_processor="authorizenet", **_KEYS)
    settings = _make(
        environment="production",
        payment_processor="authorizenet",
        **(_KEYS | {"authorizenet_environment": "production"}),
    )
    assert settings.authorizenet_environment == "production"


@pytest.mark.parametrize("name", ["authorizenet_api_base_url", "authorizenet_accept_js_url"])
@pytest.mark.parametrize("environment", ["staging", "production"])
def test_the_fake_gateway_overrides_are_development_only(name: str, environment: str) -> None:
    with pytest.raises(ValueError, match=f"{name.upper()} must not be set"):
        _make(environment=environment, **{name: "http://fake-authorizenet:8090"})
    assert getattr(_make(environment="development", **{name: "http://f"}), name) == "http://f"


def test_stripe_needs_none_of_it() -> None:
    assert _make().payment_processor == "stripe"


def test_the_default_provider_hands_out_the_gateway_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _make(
        payment_processor="authorizenet",
        authorizenet_signature_key_previous="old-signature-key-for-tests",
        **_KEYS,
    )
    monkeypatch.setattr("app.payments.provider.get_settings", lambda: settings)
    credentials = SettingsPaymentCredentialProvider().credentials_for_practice("practice-1")
    assert credentials is not None
    assert (credentials.processor, credentials.api_login_id, credentials.sandbox) == (
        "authorizenet",
        "api-login",
        True,
    )
    assert (credentials.secret_key, credentials.publishable_key) == (
        "transaction-key-for-tests",
        "public-client-key",
    )
    assert (credentials.webhook_signing_key, credentials.webhook_signing_key_previous) == (
        "signature-key-for-tests",
        "old-signature-key-for-tests",
    )
    assert "key-for-tests" not in repr(credentials)
