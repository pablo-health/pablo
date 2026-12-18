# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The painted week shows exactly the hours the engine reads from the same rules.

For every known rule set and every date of two weeks, the minutes covered by
the folded blocks equal the engine's working ranges less its blocked minutes,
and nothing on a blocked weekday. Dated time off is the engine's, not the
week's, so it is left out of both.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, timedelta

import pytest
from app.scheduling_engine.models.availability import AvailabilityRule, RuleType
from app.scheduling_engine.models.slot_place import PlaceFacts
from app.scheduling_engine.repositories.appointment import InMemoryAppointmentRepository
from app.scheduling_engine.repositories.availability_rule import InMemoryAvailabilityRuleRepository
from app.scheduling_engine.services import block_places
from app.scheduling_engine.services.availability import AvailabilityEngine
from app.scheduling_engine.services.local_day import LocalDay
from app.scheduling_engine.services.local_day import hhmm_to_minutes as minutes
from app.scheduling_engine.services.painted_week import Block, painted_week

from tests.painted_week_sets import rule_sets

SETS = rule_sets()
FIRST_OFFICE = "0c6a1f6e-0000-4000-8000-0000000000f1"
DATED = {RuleType.BLOCK_DATE_RANGE, RuleType.BLOCK_SPECIFIC_DATES}
DATES = [date(2027, 3, 1) + timedelta(days=n) for n in range(14)]


def _engine_minutes(rules: list[AvailabilityRule], day: date) -> set[int]:
    rules = [r for r in rules if r.appointment_type_id is None and r.rule_type not in DATED]
    engine = AvailabilityEngine(
        InMemoryAvailabilityRuleRepository(), InMemoryAppointmentRepository()
    )
    if engine._is_date_blocked(rules, day.isoformat()):
        return set()
    local = LocalDay.of(day, UTC)
    working = {
        minute
        for start, end, _ in block_places.working_ranges(rules, local, None, PlaceFacts())
        for minute in range(start, end)
    }
    return working - engine._get_blocked_minutes(rules, local)


def _applies(block: Block, day: date, week_a_start: str | None) -> bool:
    if block.day_of_week != day.weekday():
        return False
    return block.week is None or (
        week_a_start is not None and block.week == block_places.week_letter(day, week_a_start)
    )


@pytest.mark.parametrize("name", sorted(SETS))
def test_the_week_covers_what_the_engine_offers(name: str) -> None:
    rules = SETS[name]
    week = painted_week(rules)
    for day in DATES:
        painted = {
            minute
            for block in week.blocks
            if _applies(block, day, week.week_a_start)
            for minute in range(minutes(block.start), minutes(block.end))
        }
        assert painted == _engine_minutes(rules, day), f"{name} on {day}"


@pytest.mark.parametrize("name", sorted(SETS))
def test_blocks_of_one_place_touch_only_at_two_levels(name: str) -> None:
    blocks = painted_week(SETS[name]).blocks
    for a in blocks:
        for b in blocks:
            if a is not b and (a.day_of_week, a.where) == (b.day_of_week, b.where):
                apart = minutes(a.end) < minutes(b.start) or minutes(b.end) < minutes(a.start)
                assert apart or (a.end == b.start and a.enforcement != b.enforcement)


def _hours(**params: object) -> AvailabilityRule:
    return AvailabilityRule(
        id="r1",
        user_id="u1",
        rule_type=RuleType.WORKING_HOURS,
        enforcement="soft",
        params={"day_of_week": 0, "start": "09:00", "end": "17:00", **params},
    )


def test_a_legacy_block_reads_as_office_one_with_video() -> None:
    (block,) = painted_week([_hours()], FIRST_OFFICE).blocks
    assert block == Block(0, "09:00", "17:00", "office", FIRST_OFFICE, True, None, "soft")


def test_a_video_block_names_no_office() -> None:
    (block,) = painted_week([_hours(place="video")], FIRST_OFFICE).blocks
    assert (block.place, block.location_id, block.video_from_office) == ("video", None, None)


@pytest.mark.parametrize("levels", [("soft", "hard"), ("hard", "soft")])
def test_a_joined_block_takes_the_stricter_level(levels: tuple[str, str]) -> None:
    first, second = (
        AvailabilityRule(
            id=f"r{index}", user_id="u1", rule_type=RuleType.WORKING_HOURS, enforcement=level,
            params={"day_of_week": 0, "start": start, "end": end},
        )
        for index, (level, start, end) in enumerate(
            zip(levels, ("09:00", "11:00"), ("12:00", "14:00"), strict=True)
        )
    )  # fmt: skip
    (block,) = painted_week([first, second]).blocks
    assert (block.start, block.end, block.enforcement) == ("09:00", "14:00", "hard")


def test_touching_blocks_of_one_place_and_level_are_one() -> None:
    week = painted_week([_hours(end="12:00"), _hours(start="12:00")])
    assert [(b.start, b.end) for b in week.blocks] == [("09:00", "17:00")]


def test_touching_blocks_at_two_levels_keep_their_own() -> None:
    soft = _hours(end="12:00")
    hard = replace(_hours(start="12:00"), enforcement="hard")
    assert [(b.start, b.end, b.enforcement) for b in painted_week([soft, hard]).blocks] == [
        ("09:00", "12:00", "soft"),
        ("12:00", "17:00", "hard"),
    ]


def test_two_places_side_by_side_stay_two_blocks() -> None:
    week = painted_week([_hours(end="12:00"), _hours(start="12:00", place="video")])
    assert [(b.start, b.end, b.place) for b in week.blocks] == [
        ("09:00", "12:00", "office"),
        ("12:00", "17:00", "video"),
    ]


def test_a_two_week_pattern_names_its_week_a() -> None:
    week = painted_week([_hours(week="b", week_a_start="2027-03-01")])
    assert (week.repeats, week.week_a_start) == ("two_weeks", "2027-03-01")
    assert painted_week([_hours()]).week_a_start is None
