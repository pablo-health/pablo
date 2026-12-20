# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which blocks of a clinician's week apply on a date, and where each can be held.

A block is a practice-wide ``working_hours`` rule. Pure functions: the engine
judges with them, and anything that explains a judgement must call them too.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Literal

from ..models.availability import RuleType
from ..models.slot_place import VIDEO, SlotPlace

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ..models.appointment_type import WhereOffered
    from ..models.availability import AvailabilityRule
    from ..models.slot_place import PlaceFacts
    from .local_day import LocalDay

#: A span of the day on ``LocalDay``'s minute axis and the ways it can be held.
PlacedRange = tuple[int, int, tuple[SlotPlace, ...]]


def week_of(value: date | str) -> date:
    """The Monday of the week ``value`` falls in."""
    day = date.fromisoformat(value) if isinstance(value, str) else value
    return day - timedelta(days=day.weekday())


def week_letter(day: date | str, week_a_start: date | str) -> Literal["a", "b"]:
    """Week A or Week B of a two-week pattern: calendar weeks only, so no clock can move it."""
    return "b" if (week_of(day) - week_of(week_a_start)).days // 7 % 2 else "a"


def applies_on(params: Mapping[str, Any], day: date) -> bool:
    """Whether a block with ``params`` is part of the clinician's hours on ``day``."""
    if params.get("day_of_week") != day.weekday():
        return False
    week = params.get("week")
    return week is None or week == week_letter(day, params["week_a_start"])


def hosting(
    params: Mapping[str, Any],
    where_offered: WhereOffered = "either",
    closed_location_ids: frozenset[str] = frozenset(),
    at: SlotPlace | None = None,
) -> tuple[SlotPlace, ...]:
    """The ways a block can hold a session of a service, office first, then video.

    An archived office holds nothing in person. ``at`` keeps only the place
    asked for.
    """
    if params.get("place", "office") == "video":
        ways = [VIDEO]
    else:
        location_id = params.get("location_id")
        ways = [] if location_id in closed_location_ids else [SlotPlace("office", location_id)]
        if params.get("video_from_office", True):
            ways.append(VIDEO)
    return tuple(way for way in ways if _suits(way, where_offered) and _asked_for(way, at))


def _suits(way: SlotPlace, where_offered: WhereOffered) -> bool:
    return where_offered == "either" or (way.kind == "office") == (where_offered == "in_person")


def _asked_for(way: SlotPlace, at: SlotPlace | None) -> bool:
    return at is None or (way.kind == at.kind and at.location_id in (None, way.location_id))


def working_ranges(
    rules: list[AvailabilityRule],
    day: LocalDay,
    appointment_type_id: str | None,
    facts: PlaceFacts,
    at: SlotPlace | None = None,
) -> list[PlacedRange]:
    """The day's bookable spans for a service, each with the places it can be held.

    A span exists where a block applying that day can hold the service and,
    if the service has its own window that weekday, inside that window too.
    Each span keeps its block's places, so a session never sits in two.
    """
    where = facts.service(appointment_type_id)
    blocks: list[PlacedRange] = []
    windows: list[tuple[int, int]] = []
    for rule in rules:
        if rule.rule_type != RuleType.WORKING_HOURS:
            continue
        if rule.appointment_type_id is None:
            if applies_on(rule.params, day.day):
                places = hosting(rule.params, where, facts.closed_location_ids, at)
                if places:
                    blocks.append((*day.span(rule.params["start"], rule.params["end"]), places))
        elif (
            rule.appointment_type_id == appointment_type_id
            and rule.params.get("day_of_week") == day.day.weekday()
        ):
            windows.append(day.span(rule.params["start"], rule.params["end"]))
    if windows:
        blocks = [
            (max(start, w_start), min(end, w_end), places)
            for start, end, places in blocks
            for w_start, w_end in _joined(windows)
            if start < w_end and w_start < end
        ]
    return sorted(blocks, key=lambda block: block[:2])


def _joined(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Overlapping spans as one, so a start inside two of them is listed once."""
    joined: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if joined and start < joined[-1][1]:
            joined[-1] = (joined[-1][0], max(joined[-1][1], end))
        else:
            joined.append((start, end))
    return joined
