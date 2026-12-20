# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Reading a service's week and saving it back changes no time a client is offered.

For each rule set, on every date of two weeks that span a daylight-saving
change, for the service, for every other service and for none: the slots over
the original rules equal the slots after the service's own hours and closed
days are deleted and its read week written fresh.
"""

from __future__ import annotations

import itertools
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from app.models.availability_rule_params import validate_rule_params
from app.scheduling_engine.models.availability import AvailabilityRule, RuleType
from app.scheduling_engine.repositories.appointment import InMemoryAppointmentRepository
from app.scheduling_engine.repositories.availability_rule import InMemoryAvailabilityRuleRepository
from app.scheduling_engine.services.availability import AvailabilityEngine
from app.scheduling_engine.services.service_when import plan_when, read_when

from tests.painted_week_sets import rule_sets

ZONE = ZoneInfo("America/New_York")
#: 2027-03-14 is the spring change in this zone.
DATES = [date(2027, 3, 8) + timedelta(days=n) for n in range(14)]
INTAKE = "type-intake"
FOLLOW_UP = "type-follow-up"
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


def _window(
    day: int, start: str, end: str, type_id: str = INTAKE, **fields: Any
) -> AvailabilityRule:
    params = {"day_of_week": day, "start": start, "end": end}
    return _rule(RuleType.WORKING_HOURS, params, appointment_type_id=type_id, **fields)


def _practice() -> list[AvailabilityRule]:
    """Practice-wide hours, a lunch block, a flexible break, buffers and a daily cap."""
    hours = [
        _rule(RuleType.WORKING_HOURS, {"day_of_week": d, "start": "08:00", "end": "18:00"})
        for d in range(5)
    ]
    return [
        *hours,
        _rule(RuleType.BLOCK_TIME_RANGE, {"start": "12:00", "end": "12:30"}),
        _rule(
            RuleType.FLOATING_BLOCK,
            {
                "duration_minutes": 30,
                "window_start": "14:00",
                "window_end": "16:00",
                "days_of_week": [0, 2, 4],
                "label": "Notes",
            },
        ),
        _rule(RuleType.BUFFER_BEFORE, {"minutes": 10}),
        _rule(RuleType.BUFFER_AFTER, {"minutes": 5}),
        _rule(RuleType.MAX_PER_DAY, {"max": 6}),
    ]


def _cases() -> dict[str, list[AvailabilityRule]]:
    closed = RuleType.BLOCK_DAY_OF_WEEK
    own = {
        "one window on one weekday": [_window(1, "09:00", "12:00")],
        "two ranges on one day": [_window(2, "09:00", "11:00"), _window(2, "13:00", "17:00")],
        "windows on some days and none on others": [
            _window(0, "09:00", "12:00"),
            _window(3, "14:00", "18:00"),
        ],
        "kept for this service, hard": [_window(1, "09:00", "12:00", allow_other_types=False)],
        "kept for this service, soft": [
            _window(1, "09:00", "12:00", allow_other_types=False, enforcement="soft")
        ],
        "two services keep overlapping windows": [
            _window(1, "09:00", "12:00", allow_other_types=False),
            _window(1, "11:00", "14:00", FOLLOW_UP, allow_other_types=False),
        ],
        "a closed day of its own": [_rule(closed, {"day_of_week": 4}, appointment_type_id=INTAKE)],
        "a closed day and a window on it": [
            _rule(closed, {"day_of_week": 2}, appointment_type_id=INTAKE),
            _window(2, "09:00", "12:00", allow_other_types=False),
        ],
        "weekly and daily caps beside a window": [
            _window(3, "09:00", "13:00"),
            _rule(RuleType.MAX_PER_WEEK, {"max": 2}, appointment_type_id=INTAKE),
            _rule(RuleType.MAX_PER_DAY, {"max": 1}, appointment_type_id=INTAKE),
        ],
    }
    return {f"spec: {name}": _practice() + rules for name, rules in own.items()}


def _sets() -> dict[str, list[AvailabilityRule]]:
    """The spec's cases, and every known rule set that has a rule for one service."""
    known = {
        name: rules
        for name, rules in rule_sets().items()
        if any(r.appointment_type_id for r in rules)
    }
    return {**_cases(), **known}


SETS = _sets()


def _services(rules: list[AvailabilityRule]) -> list[str]:
    return sorted({r.appointment_type_id for r in rules if r.appointment_type_id})


def _resaved(rules: list[AvailabilityRule], type_id: str) -> list[AvailabilityRule]:
    when = read_when(rules, type_id)
    replaced = {RuleType.WORKING_HOURS, RuleType.BLOCK_DAY_OF_WEEK}
    kept = [r for r in rules if not (r.appointment_type_id == type_id and r.rule_type in replaced)]
    delete_ids, created = plan_when(kept, type_id, when)
    assert delete_ids == []
    return kept + [
        AvailabilityRule(
            id=f"saved-{index}",
            user_id="clinician-1",
            rule_type=new.rule_type,
            enforcement=new.enforcement,
            params=new.params,
            appointment_type_id=type_id,
            allow_other_types=new.allow_other_types,
        )
        for index, new in enumerate(created)
    ]


def _slots(rules: list[AvailabilityRule], day: date, type_id: str | None) -> list[Any]:
    repo = InMemoryAvailabilityRuleRepository()
    for rule in rules:
        repo.create(AvailabilityRule(**{**rule.to_dict(), "user_id": "clinician-1"}))
    engine = AvailabilityEngine(repo, InMemoryAppointmentRepository())
    result = engine.get_free_slots(
        "clinician-1", day.isoformat(), None, tz=ZONE, appointment_type_id=type_id
    )
    return [(s.start, s.end, s.over_cap) for s in result.slots]


def test_there_are_known_sets_with_rules_for_one_service() -> None:
    assert len(SETS) > len(_cases())


@pytest.mark.parametrize("name", sorted(SETS))
def test_saving_the_week_as_read_plans_nothing(name: str) -> None:
    rules = SETS[name]
    for type_id in _services(rules):
        assert plan_when(rules, type_id, read_when(rules, type_id)) == ([], []), type_id


@pytest.mark.parametrize("name", sorted(SETS))
def test_a_week_written_fresh_offers_the_same_times(name: str) -> None:
    before = SETS[name]
    for service in _services(before):
        after = _resaved(before, service)
        for type_id in [None, *_services(before)]:
            for day in DATES:
                assert _slots(after, day, type_id) == _slots(before, day, type_id), (
                    f"{name}: saved {service}, listed {type_id or 'no service'}, {day}"
                )
