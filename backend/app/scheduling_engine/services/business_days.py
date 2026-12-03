# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Business days: Monday to Friday, less US federal holidays on their observed dates.

The federal timing rules for a Good Faith Estimate count in these days. Callers
turn an instant into a local date in the practice's zone first (:func:`local_date`);
everything else here works on dates.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from ...services.working_days import WorkingCalendar, nth_working_day_after

if TYPE_CHECKING:
    from datetime import tzinfo

_MONDAY, _THURSDAY, _SATURDAY, _SUNDAY = 0, 3, 5, 6


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    last = date(year, month + 1, 1) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(day: date) -> date:
    # A Saturday holiday is observed the Friday before, a Sunday one the Monday after.
    if day.weekday() == _SATURDAY:
        return day - timedelta(days=1)
    if day.weekday() == _SUNDAY:
        return day + timedelta(days=1)
    return day


def federal_holidays(year: int) -> frozenset[date]:
    """The observed dates of the eleven federal holidays falling in ``year``."""
    fixed = [(1, 1), (6, 19), (7, 4), (11, 11), (12, 25)]
    observed = {_observed(date(y, m, d)) for y in (year, year + 1) for m, d in fixed}
    observed |= {
        _nth_weekday(year, 1, _MONDAY, 3),  # Birthday of Martin Luther King, Jr.
        _nth_weekday(year, 2, _MONDAY, 3),  # Washington's Birthday
        _last_weekday(year, 5, _MONDAY),  # Memorial Day
        _nth_weekday(year, 9, _MONDAY, 1),  # Labor Day
        _nth_weekday(year, 10, _MONDAY, 2),  # Columbus Day
        _nth_weekday(year, 11, _THURSDAY, 4),  # Thanksgiving Day
    }
    return frozenset(d for d in observed if d.year == year)


def _calendar(start: date, end: date) -> WorkingCalendar:
    holidays: frozenset[date] = frozenset()
    for year in range(start.year, end.year + 1):
        holidays |= federal_holidays(year)
    return WorkingCalendar(away_dates=holidays)


def is_business_day(day: date) -> bool:
    return _calendar(day, day).is_working_day(day)


def add_business_days(day: date, n: int) -> date:
    """The ``n``-th business day after ``day``, not counting ``day`` itself."""
    # n business days never span more than n weeks plus a few holidays.
    return nth_working_day_after(day, n, _calendar(day, day + timedelta(days=7 * n + 14)))


def business_days_between(start: date, end: date) -> int:
    """Business days after ``start`` up to and including ``end`` (0 when ``end <= start``)."""
    calendar = _calendar(start, end)
    return sum(
        calendar.is_working_day(start + timedelta(days=i)) for i in range(1, (end - start).days + 1)
    )


def local_date(instant: datetime, tz: tzinfo) -> date:
    """The calendar date ``instant`` falls on in ``tz``; a naive instant is UTC."""
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=UTC)
    return instant.astimezone(tz).date()
