# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which card processor the default credential provider names, and Authorize.Net's keys.

Kept apart from ``settings.py`` so the processor's whole surface reads in one
place. ``Settings`` inherits from this. A deployment whose practices each have
their own gateway account supplies credentials from its own
``PaymentCredentialProvider`` instead, and leaves these unset.
"""

from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings


class AuthorizeNetSettings(BaseSettings):
    """``PAYMENT_PROCESSOR`` and the ``AUTHORIZENET_*`` settings."""

    payment_processor: Literal["stripe", "authorizenet"] = Field(
        default="stripe",
        description="The card processor the deployment's own credentials are for.",
    )
    authorizenet_api_login_id: str = Field(
        default="", description="The gateway account's API Login ID."
    )
    authorizenet_transaction_key: SecretStr = Field(
        default=SecretStr(""), description="The gateway account's Transaction Key."
    )
    authorizenet_client_key: str = Field(
        default="",
        description="The Public Client Key the browser's hosted card form posts with. Public.",
    )
    authorizenet_signature_key: SecretStr = Field(
        default=SecretStr(""),
        description="The Signature Key webhook deliveries are signed with.",
    )
    authorizenet_signature_key_previous: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "The outgoing Signature Key, accepted alongside the current one while "
            "rotating. Clear it once the rotation is done."
        ),
    )
    authorizenet_environment: Literal["sandbox", "production"] | None = Field(
        default=None,
        description="The gateway the keys belong to. Required with PAYMENT_PROCESSOR=authorizenet.",
    )
    authorizenet_api_base_url: str | None = Field(
        default=None,
        description="Development only: send gateway API calls here (the end-to-end fake).",
    )
    authorizenet_accept_js_url: str | None = Field(
        default=None,
        description="Development only: the hosted card form script the browser loads.",
    )

    @model_validator(mode="after")
    def _validate_authorizenet(self) -> "AuthorizeNetSettings":
        # ``environment`` is a field of the Settings class this is mixed into.
        environment = getattr(self, "environment", "development")
        if environment != "development":
            for name in ("authorizenet_api_base_url", "authorizenet_accept_js_url"):
                if getattr(self, name):
                    raise ValueError(
                        f"{name.upper()} must not be set outside ENVIRONMENT=development"
                    )
        if self.payment_processor != "authorizenet":
            return self
        required = {
            "AUTHORIZENET_API_LOGIN_ID": self.authorizenet_api_login_id,
            "AUTHORIZENET_TRANSACTION_KEY": self.authorizenet_transaction_key.get_secret_value(),
            "AUTHORIZENET_CLIENT_KEY": self.authorizenet_client_key,
            "AUTHORIZENET_SIGNATURE_KEY": self.authorizenet_signature_key.get_secret_value(),
            "AUTHORIZENET_ENVIRONMENT": self.authorizenet_environment,
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise ValueError(f"PAYMENT_PROCESSOR=authorizenet needs {', '.join(missing)}")
        if self.authorizenet_environment == "sandbox" and environment == "production":
            raise ValueError("AUTHORIZENET_ENVIRONMENT=sandbox must not run in production")
        return self
