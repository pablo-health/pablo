# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A group's weekly meetings stay at one local time across DST and respect its dates."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from app.groups.schedule import Weekly, first_meeting_day, meetings

_NY = ZoneInfo("America/New_York")
# Tuesdays at 6pm for 90 minutes, from Tuesday 2026-10-27; DST ends Sunday 2026-11-01.
_TUESDAYS = Weekly(1, time(18, 0), 90, date(2026, 10, 27), None)


def _utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def test_the_local_time_holds_across_the_dst_change() -> None:
    found = meetings(_TUESDAYS, _NY, _utc(2026, 10, 20), _utc(2026, 11, 11))
    assert [m.start_at for m in found] == [
        _utc(2026, 10, 27, 22, 0),  # 6pm EDT
        _utc(2026, 11, 3, 23, 0),  # 6pm EST
        _utc(2026, 11, 10, 23, 0),
    ]
    assert all(m.start_at.astimezone(_NY).time() == time(18, 0) for m in found)
    assert found[0].end_at == _utc(2026, 10, 27, 23, 30)


def test_a_meeting_overlapping_the_range_edge_counts_and_one_touching_it_does_not() -> None:
    inside = meetings(_TUESDAYS, _NY, _utc(2026, 11, 3, 23, 30), _utc(2026, 11, 4))
    assert [m.start_at for m in inside] == [_utc(2026, 11, 3, 23, 0)]
    touching = meetings(_TUESDAYS, _NY, _utc(2026, 11, 4, 0, 30), _utc(2026, 11, 10, 23, 0))
    assert touching == []


def test_no_meeting_before_the_first_day_or_after_the_last() -> None:
    ending = _TUESDAYS._replace(starts_on=date(2026, 10, 28), ends_on=date(2026, 11, 10))
    found = meetings(ending, _NY, _utc(2026, 10, 1), _utc(2026, 12, 31))
    assert [m.start_at.astimezone(_NY).date() for m in found] == [
        date(2026, 11, 3),
        date(2026, 11, 10),
    ]


def test_the_first_meeting_is_the_first_matching_weekday_on_or_after_the_start() -> None:
    assert first_meeting_day(date(2026, 10, 27), 1) == date(2026, 10, 27)
    assert first_meeting_day(date(2026, 10, 28), 1) == date(2026, 11, 3)
    assert first_meeting_day(date(2026, 10, 28), 6) == date(2026, 11, 1)
