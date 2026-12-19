# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A two-week pattern: Week A and Week B blocks apply on the right dates.

Zone America/New_York, Week A starting Monday 2027-01-04. The dates cross
both 2027 daylight-saving changes and the anchor itself.
"""

from __future__ import annotations

import itertools
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from app.scheduling_engine.models.availability import AvailabilityRule
from app.scheduling_engine.repositories.appointment import InMemoryAppointmentRepository
from app.scheduling_engine.repositories.availability_rule import InMemoryAvailabilityRuleRepository
from app.scheduling_engine.services.availability import AvailabilityEngine
from app.scheduling_engine.services.block_places import applies_on, week_letter
from app.scheduling_engine.services.local_day import LocalDay

USER = "user-1"
TZ = ZoneInfo("America/New_York")
ANCHOR = "2027-01-04"
_ids = itertools.count()


def _block(day_of_week: int, start: str, end: str, week: str | None = None) -> AvailabilityRule:
    params: dict[str, Any] = {
        "day_of_week": day_of_week,
        "start": start,
        "end": end,
        "place": "video",
    }
    if week is not None:
        params |= {"week": week, "week_a_start": ANCHOR}
    return AvailabilityRule(
        id=f"rule-{next(_ids)}",
        user_id=USER,
        rule_type="working_hours",
        enforcement="hard",
        params=params,
    )


def _engine(*blocks: AvailabilityRule) -> AvailabilityEngine:
    rules = InMemoryAvailabilityRuleRepository()
    for block in blocks:
        rules.create(block)
    return AvailabilityEngine(rules, InMemoryAppointmentRepository())


def _starts(engine: AvailabilityEngine, day: str, duration: int = 60) -> list[str]:
    result = engine.get_free_slots(USER, day, duration, tz=TZ)
    return [datetime.fromisoformat(s.start).astimezone(TZ).strftime("%H:%M") for s in result.slots]


@pytest.mark.parametrize(
    ("day", "letter"),
    [
        ("2027-01-04", "a"),
        ("2027-01-11", "b"),
        ("2026-12-28", "b"),
        ("2026-12-21", "a"),
        ("2027-03-08", "b"),
        ("2027-03-14", "b"),  # spring forward
        ("2027-03-15", "a"),
        ("2027-11-01", "b"),
        ("2027-11-07", "b"),  # fall back
        ("2027-11-08", "a"),
    ],
)
def test_week_letter(day: str, letter: str) -> None:
    assert week_letter(day, ANCHOR) == letter
    assert week_letter(date.fromisoformat(day), date.fromisoformat(ANCHOR)) == letter


def test_the_letter_changes_on_every_monday_and_no_other_day() -> None:
    first = date(2026, 6, 1)
    for n in range(1, 800):
        day = first + timedelta(days=n)
        changed = week_letter(day, ANCHOR) != week_letter(day - timedelta(days=1), ANCHOR)
        assert changed == (day.weekday() == 0), day


def test_an_anchor_given_mid_week_reads_as_its_monday() -> None:
    for n in range(-60, 60):
        day = date(2027, 1, 4) + timedelta(days=n)
        assert week_letter(day, "2027-01-06") == week_letter(day, ANCHOR)


def test_a_block_with_no_week_applies_every_week() -> None:
    params = {"day_of_week": 0, "start": "09:00", "end": "12:00"}
    assert applies_on(params, date(2027, 3, 8))
    assert applies_on(params, date(2027, 3, 15))
    assert not applies_on(params, date(2027, 3, 16))


def test_week_a_and_week_b_blocks_are_offered_in_their_own_weeks() -> None:
    engine = _engine(
        _block(0, "09:00", "12:00", "a"),
        _block(0, "13:00", "17:00", "b"),
        _block(0, "18:00", "19:00"),
    )
    assert _starts(engine, "2027-03-15") == ["09:00", "10:00", "11:00", "18:00"]
    assert _starts(engine, "2027-03-08") == ["13:00", "14:00", "15:00", "16:00", "18:00"]


@pytest.mark.parametrize(("day", "count"), [("2027-03-14", 2), ("2027-11-07", 4)])
def test_a_week_b_sunday_across_a_clock_change_matches_local_day(day: str, count: int) -> None:
    engine = _engine(_block(6, "01:00", "04:00", "b"), _block(6, "05:00", "06:00", "a"))
    result = engine.get_free_slots(USER, day, 60, tz=TZ)
    local = LocalDay.of(date.fromisoformat(day), TZ)
    first, last = local.span("01:00", "04:00")
    assert [s.start for s in result.slots] == [local.iso(m) for m in range(first, last - 59, 60)]
    assert len(result.slots) == count
    assert len({s.start for s in result.slots}) == count


def _conflicts(engine: AvailabilityEngine, start: str, minutes: int = 20) -> list[str]:
    start_at = datetime.fromisoformat(start)
    result = engine.check_conflicts(USER, start_at, start_at + timedelta(minutes=minutes), tz=TZ)
    return [c.message for c in result.conflicts]


#: Sunday 2027-03-14 23:30 in New York (Week B); UTC already calls it Monday.
SUNDAY_NIGHT = "2027-03-15T03:30:00+00:00"
#: Monday 2027-03-15 00:30 in New York (Week A).
MONDAY_EARLY = "2027-03-15T04:30:00+00:00"


def test_check_conflicts_reads_the_week_of_the_local_date() -> None:
    assert _conflicts(_engine(_block(6, "22:00", "23:59", "b")), SUNDAY_NIGHT) == []
    assert _conflicts(_engine(_block(0, "00:00", "02:00", "a")), MONDAY_EARLY) == []


def test_a_time_only_inside_the_other_weeks_block_is_outside_working_hours() -> None:
    sunday = _engine(_block(6, "22:00", "23:59", "a"), _block(6, "08:00", "12:00", "b"))
    assert _conflicts(sunday, SUNDAY_NIGHT) == ["Outside working hours (08:00-12:00)"]
    monday = _engine(_block(0, "00:00", "02:00", "b"), _block(0, "09:00", "12:00", "a"))
    assert _conflicts(monday, MONDAY_EARLY) == ["Outside working hours (09:00-12:00)"]


def test_a_day_with_only_the_other_weeks_block_is_left_unchecked() -> None:
    assert _conflicts(_engine(_block(6, "08:00", "12:00", "a")), SUNDAY_NIGHT) == []
    assert _conflicts(_engine(_block(0, "09:00", "12:00", "b")), MONDAY_EARLY) == []
