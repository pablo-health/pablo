# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A clinician's week as painted blocks, read from their rules and written back.

:func:`painted_week` folds the practice-wide hours, minus the recurring breaks,
into blocks; :func:`plan_week_write` says which rules a whole-week save
replaces. Pure: no storage, no clock. Rules for one service are never read or
replaced here.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from ..models.availability import AvailabilityRule, EnforcementLevel, RuleType
from .local_day import hhmm_to_minutes as minutes

if TYPE_CHECKING:
    from collections.abc import Iterable

Week = Literal["a", "b"] | None

#: The practice-wide rules a whole-week save replaces.
REPLACED_TYPES = frozenset(
    {RuleType.WORKING_HOURS, RuleType.BLOCK_TIME_RANGE, RuleType.BLOCK_DAY_OF_WEEK}
)


@dataclass(frozen=True)
class Block:
    """Hours on one weekday in one place; ``week`` is None on every week."""

    day_of_week: int
    start: str
    end: str
    place: Literal["office", "video"]
    location_id: str | None = None
    video_from_office: bool | None = None
    week: Week = None
    enforcement: str = EnforcementLevel.HARD

    @property
    def where(self) -> tuple[str, str | None, bool | None, Week]:
        """What two blocks must share to be one."""
        return (self.place, self.location_id, self.video_from_office, self.week)


@dataclass(frozen=True)
class Band:
    """A flexible break: ``duration_minutes`` kept free inside a window."""

    rule_id: str
    label: str
    duration_minutes: int
    window_start: str
    window_end: str
    days_of_week: tuple[int, ...]


@dataclass(frozen=True)
class PaintedWeek:
    blocks: tuple[Block, ...]
    repeats: Literal["every_week", "two_weeks"]
    week_a_start: str | None
    bands: tuple[Band, ...]


def hhmm(total: int) -> str:
    return f"{total // 60:02d}:{total % 60:02d}"


def _practice_wide(
    rules: Iterable[AvailabilityRule], rule_type: RuleType
) -> list[AvailabilityRule]:
    return [r for r in rules if r.rule_type == rule_type and r.appointment_type_id is None]


def _hours_block(rule: AvailabilityRule, first_office_id: str | None) -> Block:
    params = rule.params
    if params.get("place", "office") == "video":
        return Block(
            params["day_of_week"], params["start"], params["end"], "video",
            week=params.get("week"), enforcement=rule.enforcement,
        )  # fmt: skip
    return Block(
        params["day_of_week"],
        params["start"],
        params["end"],
        "office",
        location_id=params.get("location_id", first_office_id),
        video_from_office=params.get("video_from_office", True),
        week=params.get("week"),
        enforcement=rule.enforcement,
    )


def _cut(block: Block, breaks: list[tuple[int, int]]) -> list[Block]:
    """``block`` minus every break, as the pieces left."""
    pieces = [(minutes(block.start), minutes(block.end))]
    for b_start, b_end in breaks:
        pieces = [
            part
            for start, end in pieces
            for part in ((start, min(end, b_start)), (max(start, b_end), end))
            if part[0] < part[1]
        ]
    return [replace(block, start=hhmm(start), end=hhmm(end)) for start, end in pieces]


def merge(blocks: Iterable[Block]) -> list[Block]:
    """Join blocks of one day, place and week that overlap, or touch at one level.

    A joined overlap is ``hard`` if any part was: a looser level would let a
    booking through that one of its parts refused.
    """

    def key(block: Block) -> tuple[Any, ...]:
        return (block.day_of_week, str(block.where), minutes(block.start))

    merged: list[Block] = []
    for block in sorted(blocks, key=key):
        last = merged[-1] if merged else None
        if (
            last is not None
            and (last.day_of_week, last.where) == (block.day_of_week, block.where)
            and (
                minutes(block.start) < minutes(last.end)
                or (block.start == last.end and block.enforcement == last.enforcement)
            )
        ):
            hard = EnforcementLevel.HARD in (last.enforcement, block.enforcement)
            merged[-1] = replace(
                last,
                end=max(last.end, block.end, key=minutes),
                enforcement=EnforcementLevel.HARD if hard else last.enforcement,
            )
        else:
            merged.append(block)
    return sorted(merged, key=lambda b: (b.day_of_week, minutes(b.start), str(b.where)))


def painted_week(rules: list[AvailabilityRule], first_office_id: str | None = None) -> PaintedWeek:
    """The week the clinician's rules describe, as blocks and bands.

    An office block that names no office reads as ``first_office_id``.
    """
    off_days = {r.params["day_of_week"] for r in _practice_wide(rules, RuleType.BLOCK_DAY_OF_WEEK)}
    breaks = [
        (minutes(r.params["start"]), minutes(r.params["end"]))
        for r in _practice_wide(rules, RuleType.BLOCK_TIME_RANGE)
    ]
    hours = _practice_wide(rules, RuleType.WORKING_HOURS)
    blocks = merge(
        piece
        for rule in hours
        if rule.params["day_of_week"] not in off_days
        for piece in _cut(_hours_block(rule, first_office_id), breaks)
    )
    week_a_start = next(
        (r.params["week_a_start"] for r in hours if r.params.get("week_a_start")), None
    )
    bands = tuple(
        Band(
            rule_id=r.id,
            label=r.params["label"],
            duration_minutes=r.params["duration_minutes"],
            window_start=r.params["window_start"],
            window_end=r.params["window_end"],
            days_of_week=tuple(r.params["days_of_week"]),
        )
        for r in _practice_wide(rules, RuleType.FLOATING_BLOCK)
    )
    return PaintedWeek(
        blocks=tuple(blocks),
        repeats="two_weeks" if any(b.week for b in blocks) else "every_week",
        week_a_start=week_a_start if any(b.week for b in blocks) else None,
        bands=bands,
    )


def block_params(block: Block, week_a_start: str | None) -> dict[str, Any]:
    """The ``working_hours`` params that store ``block``."""
    params: dict[str, Any] = {
        "day_of_week": block.day_of_week,
        "start": block.start,
        "end": block.end,
        "place": block.place,
    }
    if block.place == "office":
        if block.location_id is not None:
            params["location_id"] = block.location_id
        params["video_from_office"] = (
            True if block.video_from_office is None else block.video_from_office
        )
    if block.week is not None:
        params["week"] = block.week
        params["week_a_start"] = week_a_start
    return params


def plan_week_write(
    rules: list[AvailabilityRule], blocks: Iterable[Block]
) -> tuple[list[str], list[Block]]:
    """The rule ids a whole-week save deletes, and the blocks it stores.

    Every practice-wide hours rule and recurring break goes; one hours rule per
    block comes back. Time off, limits, buffers, flexible breaks and every rule
    for one service are left alone.
    """
    delete_ids = [
        r.id for r in rules if r.rule_type in REPLACED_TYPES and r.appointment_type_id is None
    ]
    return delete_ids, merge(blocks)
