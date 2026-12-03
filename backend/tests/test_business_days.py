# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest
from app.scheduling_engine.services.business_days import (
    add_business_days,
    business_days_between,
    federal_holidays,
    is_business_day,
    local_date,
)


@pytest.mark.parametrize(
    ("day", "n", "expected"),
    [
        (date(2026, 12, 2), 1, date(2026, 12, 3)),  # Wed -> Thu
        (date(2026, 12, 4), 1, date(2026, 12, 7)),  # Fri -> Mon, over the weekend
        (date(2026, 12, 5), 1, date(2026, 12, 7)),  # Sat -> Mon
        (date(2026, 12, 2), 3, date(2026, 12, 7)),
        # Wednesday 2026-11-11 (Veterans Day) is skipped mid-week.
        (date(2026, 11, 10), 1, date(2026, 11, 12)),
        # 2026-07-04 is a Saturday: observed Friday 07-03.
        (date(2026, 7, 2), 1, date(2026, 7, 6)),
        # 2027-07-04 is a Sunday: observed Monday 07-05.
        (date(2027, 7, 2), 1, date(2027, 7, 6)),
        # Christmas 2026 (Fri) and New Year 2027 (Fri) within one count.
        (date(2026, 12, 23), 3, date(2026, 12, 29)),
        # Thanksgiving 2026 is Thursday 11-26.
        (date(2026, 11, 25), 1, date(2026, 11, 27)),
    ],
)
def test_add_business_days(day: date, n: int, expected: date) -> None:
    assert add_business_days(day, n) == expected


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (date(2026, 12, 2), date(2026, 12, 2), 0),
        (date(2026, 12, 2), date(2026, 12, 1), 0),
        (date(2026, 12, 4), date(2026, 12, 7), 1),  # Fri -> Mon
        (date(2026, 12, 2), date(2026, 12, 9), 5),
        (date(2026, 11, 9), date(2026, 11, 13), 3),  # Veterans Day Wed
        (date(2026, 6, 29), date(2026, 7, 6), 4),  # 07-03 observed
        (date(2027, 7, 1), date(2027, 7, 6), 2),  # Fri 07-02, Tue 07-06; 07-05 observed
    ],
)
def test_business_days_between(start: date, end: date, expected: int) -> None:
    assert business_days_between(start, end) == expected


def test_observed_dates() -> None:
    assert date(2026, 7, 3) in federal_holidays(2026)
    assert date(2026, 7, 4) not in federal_holidays(2026)
    assert date(2027, 7, 5) in federal_holidays(2027)
    # 2022-01-01 was a Saturday: observed Friday 2021-12-31, inside 2021.
    assert date(2021, 12, 31) in federal_holidays(2021)
    assert len(federal_holidays(2026)) == 11
    assert not is_business_day(date(2026, 1, 19))  # MLK Day
    assert not is_business_day(date(2026, 5, 25))  # Memorial Day
    assert is_business_day(date(2026, 5, 26))


def test_local_date_uses_the_zone() -> None:
    # 03:30 UTC on Thursday is still Wednesday evening in New York.
    instant = datetime(2026, 12, 3, 3, 30, tzinfo=UTC)
    assert local_date(instant, ZoneInfo("America/New_York")) == date(2026, 12, 2)
    assert local_date(instant.replace(tzinfo=None), ZoneInfo("UTC")) == date(2026, 12, 3)
