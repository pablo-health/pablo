# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""May this time be offered: the booking-window check every booking path calls.

A start is offered when it is at least the notice and at most the horizon away,
each the stricter of the appointment type's and the practice's. With no type,
the practice's window alone applies.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from ...settings import get_settings
from ..models.appointment_type import SEED_APPOINTMENT_TYPES

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ..models.appointment_type import AppointmentType

Refusal = Literal["too_soon", "too_far"]

_SEEDED_HORIZON_DAYS = {
    seed["name"]: seed["horizon"]
    for seed in SEED_APPOINTMENT_TYPES
    if seed.get("horizon_unit") == "days"
}


@dataclass(frozen=True)
class BookingWindow:
    """The earliest and latest start a booking may have, and the limits behind them."""

    earliest: datetime
    latest: datetime
    notice_hours: int
    horizon_days: int

    def refusal(self, start_at: datetime) -> Refusal | None:
        if start_at < self.earliest:
            return "too_soon"
        if start_at > self.latest:
            return "too_far"
        return None

    def admits(self, start_at: datetime) -> bool:
        return self.refusal(start_at) is None


def slot_instant(iso: str) -> datetime:
    """One end of an engine ``TimeSlot`` as an aware UTC instant; no offset is read as UTC."""
    parsed = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _type_horizon_days(appointment_type: AppointmentType, *, seeded_follow: bool) -> int | None:
    """The type's horizon in calendar days, or None when it follows the practice."""
    seeded = _SEEDED_HORIZON_DAYS.get(appointment_type.name)
    if (
        seeded_follow
        and appointment_type.horizon_unit == "days"
        and seeded == appointment_type.horizon
    ):
        return None
    # A legacy "business" horizon of N counts as N calendar days: never wider
    # than N working days would be.
    return appointment_type.horizon


def booking_window(
    policy: Mapping[str, Any],
    appointment_type: AppointmentType | None,
    *,
    now: datetime,
    seeded_follow_practice: bool | None = None,
) -> BookingWindow:
    """The window for a booking of ``appointment_type`` under the practice ``policy``.

    ``seeded_follow_practice`` of None reads the deployment setting.
    """
    notice_hours = int(policy["min_notice_hours"])
    horizon_days = int(policy["max_horizon_days"])
    if appointment_type is not None:
        if appointment_type.min_notice_hours is not None:
            notice_hours = max(notice_hours, appointment_type.min_notice_hours)
        if seeded_follow_practice is None:
            seeded_follow_practice = get_settings().booking_type_horizon_seeded_follows_practice
        type_horizon = _type_horizon_days(appointment_type, seeded_follow=seeded_follow_practice)
        if type_horizon is not None:
            horizon_days = min(horizon_days, type_horizon)
    return BookingWindow(
        earliest=now + timedelta(hours=notice_hours),
        latest=now + timedelta(days=horizon_days),
        notice_hours=notice_hours,
        horizon_days=horizon_days,
    )
