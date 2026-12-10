# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""``slot_instant``: the one reading of an engine slot string both booking routes use."""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime

import pytest
from app.scheduling_engine.services.booking_window import slot_instant

NOON_UTC = datetime(2026, 8, 26, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "iso",
    ["2026-08-26T12:00:00Z", "2026-08-26T12:00:00+00:00", "2026-08-26T08:00:00-04:00"],
)
def test_an_offset_string_is_that_instant_in_utc(iso: str) -> None:
    got = slot_instant(iso)
    assert got == NOON_UTC
    assert got.tzinfo is UTC


@pytest.mark.parametrize("host_tz", ["UTC", "America/Chicago", "Asia/Tokyo"])
def test_an_offset_less_string_is_utc_whatever_the_host_clock(host_tz: str) -> None:
    previous = os.environ.get("TZ")
    os.environ["TZ"] = host_tz
    time.tzset()
    try:
        assert slot_instant("2026-08-26T12:00:00") == NOON_UTC
    finally:
        if previous is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = previous
        time.tzset()
