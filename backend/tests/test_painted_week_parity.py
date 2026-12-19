# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A first save of the painted week changes no time a client is offered.

For every known rule set, on each date of two weeks that span a daylight-saving
change, for every service and for none, the slots over the original rules equal
the slots over the rules a save of their own folded week leaves behind. One
named case pins the single known difference.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from app.scheduling_engine.models.availability import AvailabilityRule, RuleType
from app.scheduling_engine.repositories.appointment import InMemoryAppointmentRepository
from app.scheduling_engine.repositories.availability_rule import InMemoryAvailabilityRuleRepository
from app.scheduling_engine.services.availability import AvailabilityEngine
from app.scheduling_engine.services.painted_week import block_params, painted_week, plan_week_write

from tests.painted_week_sets import rule_sets

SETS = rule_sets()
ZONE = ZoneInfo("America/New_York")
#: 2027-03-14 is the spring change in this zone.
DATES = [date(2027, 3, 8) + timedelta(days=n) for n in range(14)]


def _saved(rules: list[AvailabilityRule]) -> list[AvailabilityRule]:
    week = painted_week(rules)
    delete_ids, blocks = plan_week_write(rules, week.blocks)
    kept = [r for r in rules if r.id not in delete_ids]
    return kept + [
        AvailabilityRule(
            id=f"saved-{index}",
            user_id="clinician-1",
            rule_type=RuleType.WORKING_HOURS,
            enforcement=block.enforcement,
            params=block_params(block, week.week_a_start),
        )
        for index, block in enumerate(blocks)
    ]


def _slots(
    rules: list[AvailabilityRule], day: date, type_id: str | None, duration: int | None = None
) -> list[Any]:
    repo = InMemoryAvailabilityRuleRepository()
    for rule in rules:
        repo.create(AvailabilityRule(**{**rule.to_dict(), "user_id": "clinician-1"}))
    engine = AvailabilityEngine(repo, InMemoryAppointmentRepository())
    result = engine.get_free_slots(
        "clinician-1", day.isoformat(), duration, tz=ZONE, appointment_type_id=type_id
    )
    return [(s.start, s.end, s.over_cap, s.places) for s in result.slots]


def _types(rules: list[AvailabilityRule]) -> list[str | None]:
    return [None, *sorted({r.appointment_type_id for r in rules if r.appointment_type_id})]


#: Pinned below, each by name.
KNOWN_DIFFERENCES = {"calendar: overlapping hours rules"}


@pytest.mark.parametrize("name", sorted(set(SETS) - KNOWN_DIFFERENCES))
def test_a_first_save_offers_the_same_times(name: str) -> None:
    before = SETS[name]
    after = _saved(before)
    for type_id in _types(before):
        for day in DATES:
            assert _slots(after, day, type_id) == _slots(before, day, type_id), (
                f"{name}, {type_id or 'any service'}, {day}"
            )


def test_a_save_twice_changes_nothing() -> None:
    for name, rules in SETS.items():
        once = painted_week(_saved(rules))
        assert painted_week(_saved(_saved(rules))) == once, name


def _rule(rule_type: RuleType, rule_id: str, **params: Any) -> AvailabilityRule:
    return AvailabilityRule(
        id=rule_id, user_id="clinician-1", rule_type=rule_type, enforcement="hard", params=params
    )


def _starts(rules: list[AvailabilityRule]) -> list[str]:
    """Monday 2027-03-08's hour-long times, as UTC clock times (9:00 local is 14:00Z)."""
    return [f"{start[11:16]}Z" for start, *_ in _slots(rules, date(2027, 3, 8), None, 60)]


def test_the_known_difference_a_break_shorter_than_the_buffer() -> None:
    """After 9-10 the buffer holds 30 minutes; a 10-minute break inside it used
    to push the next time to 10:30. As a gap, the next time starts when the gap
    ends, as on any split day."""
    rules = [
        _rule(RuleType.WORKING_HOURS, "hours", day_of_week=0, start="09:00", end="13:00"),
        _rule(RuleType.BLOCK_TIME_RANGE, "break", start="10:00", end="10:10"),
        _rule(RuleType.BUFFER_AFTER, "buffer", minutes=30),
    ]
    assert _starts(rules) == ["14:00Z", "15:30Z", "17:00Z"]
    assert _starts(_saved(rules)) == ["14:00Z", "15:10Z", "16:40Z"]


def test_the_known_difference_overlapping_hours() -> None:
    """Two overlapping hours rules each listed their own times, so 12:00 came
    twice. Saved, they are one block and every time is listed once."""
    rules = [
        _rule(RuleType.WORKING_HOURS, "morning", day_of_week=0, start="09:00", end="13:00"),
        _rule(RuleType.WORKING_HOURS, "afternoon", day_of_week=0, start="12:00", end="15:00"),
    ]
    assert _starts(rules) == ["14:00Z", "15:00Z", "16:00Z", "17:00Z", "17:00Z", "18:00Z", "19:00Z"]
    assert _starts(_saved(rules)) == ["14:00Z", "15:00Z", "16:00Z", "17:00Z", "18:00Z", "19:00Z"]
