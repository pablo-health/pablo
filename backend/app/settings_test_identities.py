# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The settings that let test identities past sign-in checks.

Kept apart from ``settings.py`` so the whole surface reads in one place.
``Settings`` inherits from this.
"""

from pydantic import Field
from pydantic_settings import BaseSettings


class TestIdentitySettings(BaseSettings):
    """Test-only sign-in bypasses. Every one is off unless a deployment sets it."""

    e2e_test_emails_raw: str = Field(
        default="",
        alias="E2E_TEST_EMAILS",
        description=(
            "Comma-separated emails that bypass MFA for E2E testing. "
            "Only honored in non-production environments. "
            "Example: E2E_TEST_EMAILS=test@pablo.health"
        ),
    )
    allow_reserved_test_identities: bool = Field(
        default=False,
        description=(
            "Honour the reserved e2etest-/pentestuser- addresses: they skip the "
            "sign-up allowlist and email verification. For a deployment that "
            "runs the end-to-end or pentest suites and holds no real records. "
            "Never honoured in a production project, whatever this says."
        ),
    )

    @property
    def e2e_test_emails(self) -> set[str]:
        """Parse comma-separated E2E_TEST_EMAILS into a set."""
        if not self.e2e_test_emails_raw:
            return set()
        return {e.strip() for e in self.e2e_test_emails_raw.split(",") if e.strip()}
