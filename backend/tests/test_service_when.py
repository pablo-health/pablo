# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A service's own week: each day read as any, none or times, and written back."""

from __future__ import annotations

import itertools
from dataclasses import replace
from typing import Any

from app.models.availability_rule_params import validate_rule_params
from app.scheduling_engine.models.availability import AvailabilityRule, RuleType
from app.scheduling_engine.services.service_when import (
    Day,
    Range,
    ServiceWhen,
    plan_when,
    read_when,
)

INTAKE = "type-intake"
OTHER = "type-other"
_ids = itertools.count()


def _rule(rule_type: RuleType, params: dict[str, Any], **fields: Any) -> AvailabilityRule:
    return AvailabilityRule(
        id=f"rule-{next(_ids)}",
        user_id="clinician-1",
        rule_type=rule_type,
        enforcement=fields.pop("enforcement", "hard"),
        params=validate_rule_params(rule_type, params),
        **fields,
    )


def _hours(day: int, start: str, end: str, **fields: Any) -> AvailabilityRule:
    params = {"day_of_week": day, "start": start, "end": end}
    return _rule(RuleType.WORKING_HOURS, params, **fields)


def _closed(day: int, **fields: Any) -> AvailabilityRule:
    return _rule(RuleType.BLOCK_DAY_OF_WEEK, {"day_of_week": day}, **fields)


def _all_any() -> ServiceWhen:
    return ServiceWhen(tuple(Day(d, "any") for d in range(7)))


def _with(when: ServiceWhen, day: Day) -> ServiceWhen:
    return ServiceWhen(tuple(day if d.day_of_week == day.day_of_week else d for d in when.days))


def test_no_rules_of_its_own_is_seven_any_days() -> None:
    practice_wide = [_hours(0, "09:00", "17:00"), _closed(6)]
    assert read_when(practice_wide, INTAKE) == _all_any()


def test_each_day_reads_any_none_or_times() -> None:
    rules = [
        _hours(1, "13:00", "15:00", appointment_type_id=INTAKE),
        _hours(1, "09:00", "11:00", appointment_type_id=INTAKE),
        _closed(4, appointment_type_id=INTAKE),
        _hours(2, "09:00", "12:00", appointment_type_id=OTHER),
        _closed(3, appointment_type_id=OTHER),
    ]
    days = read_when(rules, INTAKE).days
    assert [d.offered for d in days] == ["any", "times", "any", "any", "none", "any", "any"]
    assert days[1].ranges == (Range("09:00", "11:00"), Range("13:00", "15:00"))
    assert days[4].ranges == ()


def test_a_closed_day_with_times_reads_none_and_keeps_them() -> None:
    rules = [
        _closed(2, appointment_type_id=INTAKE),
        _hours(2, "09:00", "12:00", appointment_type_id=INTAKE, allow_other_types=False),
    ]
    day = read_when(rules, INTAKE).days[2]
    assert day.offered == "none"
    assert day.ranges == (Range("09:00", "12:00", only_this_service=True),)


def test_soft_and_only_this_service_survive_a_read_and_a_write() -> None:
    rules = [
        _hours(
            0, "09:00", "12:00", appointment_type_id=INTAKE,
            enforcement="soft", allow_other_types=False,
        ),
    ]  # fmt: skip
    when = read_when(rules, INTAKE)
    assert when.days[0].ranges == (Range("09:00", "12:00", True, "soft"),)

    delete_ids, create = plan_when([], INTAKE, when)
    assert delete_ids == []
    assert [(c.rule_type, c.params, c.enforcement, c.allow_other_types) for c in create] == [
        (
            RuleType.WORKING_HOURS,
            {"day_of_week": 0, "start": "09:00", "end": "12:00"},
            "soft",
            False,
        )
    ]


def test_saving_the_week_as_read_writes_nothing() -> None:
    rules = [
        _hours(0, "09:00", "17:00"),
        _hours(1, "09:00", "11:00", appointment_type_id=INTAKE),
        _hours(1, "09:00", "11:00", appointment_type_id=INTAKE),
        _hours(3, "10:00", "12:00", appointment_type_id=INTAKE, allow_other_types=False),
        _closed(4, appointment_type_id=INTAKE),
        _closed(4, appointment_type_id=INTAKE),
        _hours(4, "09:00", "10:00", appointment_type_id=INTAKE),
    ]
    assert plan_when(rules, INTAKE, read_when(rules, INTAKE)) == ([], [])


def test_only_working_hours_and_closed_days_are_ever_deleted() -> None:
    limits = [
        _rule(RuleType.MAX_PER_WEEK, {"max": 2}, appointment_type_id=INTAKE),
        _rule(RuleType.MAX_PER_DAY, {"max": 1}, appointment_type_id=INTAKE),
        _rule(RuleType.BUFFER_BEFORE, {"minutes": 15}, appointment_type_id=INTAKE),
        _rule(RuleType.BLOCK_TIME_RANGE, {"start": "12:00", "end": "13:00"},
              appointment_type_id=INTAKE),
    ]  # fmt: skip
    own = [_hours(d, "09:00", "10:00", appointment_type_id=INTAKE) for d in range(4)]
    own += [_closed(d, appointment_type_id=INTAKE) for d in range(4, 7)]
    others = [_hours(0, "09:00", "10:00"), _hours(0, "09:00", "10:00", appointment_type_id=OTHER)]
    delete_ids, create = plan_when(limits + own + others, INTAKE, _all_any())
    assert sorted(delete_ids) == sorted(r.id for r in own)
    assert create == []


def test_changing_one_day_touches_only_that_day() -> None:
    monday = _hours(0, "09:00", "12:00", appointment_type_id=INTAKE)
    tuesday = _hours(1, "09:00", "12:00", appointment_type_id=INTAKE)
    friday = _closed(4, appointment_type_id=INTAKE)
    rules = [monday, tuesday, friday]
    read = read_when(rules, INTAKE)
    wanted = _with(read, Day(1, "times", (Range("09:00", "12:00"), Range("14:00", "16:00"))))

    delete_ids, create = plan_when(rules, INTAKE, wanted)
    assert delete_ids == []
    assert [c.params for c in create] == [{"day_of_week": 1, "start": "14:00", "end": "16:00"}]


def test_a_day_set_to_any_drops_its_times_and_its_closed_day() -> None:
    rules = [
        _closed(2, appointment_type_id=INTAKE),
        _hours(2, "09:00", "12:00", appointment_type_id=INTAKE),
    ]
    delete_ids, create = plan_when(rules, INTAKE, _all_any())
    assert sorted(delete_ids) == sorted(r.id for r in rules)
    assert create == []


def test_a_day_set_to_none_closes_it_once() -> None:
    hours = _hours(5, "09:00", "12:00", appointment_type_id=INTAKE)
    delete_ids, create = plan_when([hours], INTAKE, _with(_all_any(), Day(5, "none")))
    assert delete_ids == [hours.id]
    assert [(c.rule_type, c.params) for c in create] == [
        (RuleType.BLOCK_DAY_OF_WEEK, {"day_of_week": 5})
    ]


def test_a_closed_day_given_times_opens_and_a_changed_range_is_replaced() -> None:
    closed = _closed(0, appointment_type_id=INTAKE)
    hours = _hours(1, "09:00", "12:00", appointment_type_id=INTAKE)
    wanted = _with(
        _with(_all_any(), Day(0, "times", (Range("10:00", "11:00"),))),
        Day(1, "times", (Range("09:00", "12:00", only_this_service=True),)),
    )
    delete_ids, create = plan_when([closed, hours], INTAKE, wanted)
    assert sorted(delete_ids) == sorted([closed.id, hours.id])
    assert [(c.params["day_of_week"], c.allow_other_types) for c in create] == [
        (0, True),
        (1, False),
    ]


def test_a_new_range_is_a_valid_rule() -> None:
    when = _with(
        _all_any(), Day(3, "times", (replace(Range("08:30", "09:30"), enforcement="soft"),))
    )
    _, create = plan_when([], INTAKE, when)
    for new in create:
        assert validate_rule_params(new.rule_type, new.params) == new.params
