# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A deployment's defaults for a practice hold (``app.practice_hold``); part of ``Settings``."""

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings


class PracticeHoldSettings(BaseSettings):
    practice_hold_message: str = Field(
        default=(
            "Your practice's access to Pablo is paused. "
            "Contact whoever manages your Pablo installation."
        ),
        min_length=1,
        description="What a held practice's members see when the hold names no message.",
    )
    practice_hold_later_message: str | None = Field(
        default=None,
        description=(
            "Shown instead of the message once practice_hold_later_after_business_days "
            "have passed, when the hold names neither. Unset keeps the first message."
        ),
    )
    practice_hold_later_after_business_days: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Business days (Monday to Friday, less US federal holidays) before the later message."
        ),
    )
    practice_hold_timezone: str = Field(
        default="America/New_York",
        description="The zone a hold's business days are counted in.",
    )

    @model_validator(mode="after")
    def _validate_practice_hold(self) -> "PracticeHoldSettings":
        """Refuse a later message without its business days, the reverse, or an unknown zone."""
        if (self.practice_hold_later_message is None) != (
            self.practice_hold_later_after_business_days is None
        ):
            raise ValueError(
                "practice_hold_later_message and practice_hold_later_after_business_days "
                "are set together or not at all"
            )
        try:
            ZoneInfo(self.practice_hold_timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(
                f"unknown practice_hold_timezone {self.practice_hold_timezone}"
            ) from exc
        return self
