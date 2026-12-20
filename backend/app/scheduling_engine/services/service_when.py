# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""When one service is offered, read from its own rules and written back.

Each weekday is ``any`` (the clinician's full hours), ``none`` (a closed day of
the service's own) or ``times`` (its own hours, which narrow the clinician's).
Pure: no storage, no clock. Only the service's ``working_hours`` and
``block_day_of_week`` rules are read or replaced; its other rules are its
owner's limits and stay as they are.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from ..models.availability import AvailabilityRule, EnforcementLevel, RuleType
from .local_day import hhmm_to_minutes

if TYPE_CHECKING:
    from collections.abc import Iterable

Offered = Literal["any", "none", "times"]


@dataclass(frozen=True)
class Range:
    """One of a service's own times on a weekday, as stored."""

    start: str
    end: str
    only_this_service: bool = False
    enforcement: str = EnforcementLevel.HARD


@dataclass(frozen=True)
class Day:
    """One weekday. On a ``none`` day, ``ranges`` are times its closed day hides.

    They are kept so a save changes nothing: a time kept for this service still
    keeps it from the others while the day is closed.
    """

    day_of_week: int
    offered: Offered
    ranges: tuple[Range, ...] = ()


@dataclass(frozen=True)
class ServiceWhen:
    """Seven days, Monday first."""

    days: tuple[Day, ...]


@dataclass(frozen=True)
class NewRule:
    """A rule a save creates, before it has an id or an owner."""

    rule_type: RuleType
    params: dict[str, Any]
    enforcement: str
    allow_other_types: bool


def _own(
    rules: Iterable[AvailabilityRule], appointment_type_id: str, day: int, rule_type: RuleType
) -> list[AvailabilityRule]:
    return [
        r
        for r in rules
        if r.appointment_type_id == appointment_type_id
        and r.rule_type == rule_type
        and r.params.get("day_of_week") == day
    ]


def _range(rule: AvailabilityRule) -> Range:
    return Range(
        start=rule.params["start"],
        end=rule.params["end"],
        only_this_service=not rule.allow_other_types,
        enforcement=rule.enforcement,
    )


def _ordered(ranges: Iterable[Range]) -> tuple[Range, ...]:
    return tuple(sorted(ranges, key=lambda r: (hhmm_to_minutes(r.start), hhmm_to_minutes(r.end))))


def read_when(rules: Iterable[AvailabilityRule], appointment_type_id: str) -> ServiceWhen:
    """The service's week. A closed day with times on it reads ``none``, as the engine has it."""
    rules = list(rules)
    days = []
    for day in range(7):
        ranges = _ordered(
            _range(r) for r in _own(rules, appointment_type_id, day, RuleType.WORKING_HOURS)
        )
        if _own(rules, appointment_type_id, day, RuleType.BLOCK_DAY_OF_WEEK):
            days.append(Day(day, "none", ranges))
        else:
            days.append(Day(day, "times" if ranges else "any", ranges))
    return ServiceWhen(tuple(days))


def _new_hours(day: int, wanted: Range) -> NewRule:
    return NewRule(
        rule_type=RuleType.WORKING_HOURS,
        params={"day_of_week": day, "start": wanted.start, "end": wanted.end},
        enforcement=wanted.enforcement,
        allow_other_types=not wanted.only_this_service,
    )


def plan_when(
    rules: Iterable[AvailabilityRule], appointment_type_id: str, wanted: ServiceWhen
) -> tuple[list[str], list[NewRule]]:
    """The rule ids a save deletes and the rules it creates.

    A range or closed day already stored as wanted is left alone, so saving the
    week as read writes nothing.
    """
    rules = list(rules)
    delete_ids: list[str] = []
    create: list[NewRule] = []
    for want in wanted.days:
        day = want.day_of_week
        hours = _own(rules, appointment_type_id, day, RuleType.WORKING_HOURS)
        blocks = _own(rules, appointment_type_id, day, RuleType.BLOCK_DAY_OF_WEEK)
        if want.offered == "none":
            if not blocks:
                create.append(
                    NewRule(
                        RuleType.BLOCK_DAY_OF_WEEK,
                        {"day_of_week": day},
                        EnforcementLevel.HARD,
                        True,
                    )
                )
        else:
            delete_ids.extend(r.id for r in blocks)
        keep = Counter(want.ranges if want.offered != "any" else ())
        for rule in hours:
            if keep[_range(rule)] > 0:
                keep[_range(rule)] -= 1
            else:
                delete_ids.append(rule.id)
        create.extend(_new_hours(day, r) for r in _ordered(keep.elements()))
    return delete_ids, create
