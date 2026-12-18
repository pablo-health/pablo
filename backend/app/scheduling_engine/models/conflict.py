# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Conflict and time slot models for availability checking."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .availability import AvailabilityRule
    from .slot_place import SlotPlace


@dataclass
class TimeSlot:
    """A time window with start and end.

    ``over_cap`` marks a slot a SOFT rule discourages without forbidding:
    the day is past a soft max_per_day cap, or the minutes belong to another
    appointment type's soft exclusive window. Both are the same answer —
    the practice may still book here deliberately, so the slot is returned
    rather than hidden, and a surface that cannot exercise that judgement
    (a public booking page) drops it. A HARD rule never produces one of
    these; it removes the slot outright.

    ``places`` are the ways the slot can be held, office first, then video.
    """

    start: str  # ISO 8601 UTC
    end: str  # ISO 8601 UTC
    over_cap: bool = False
    places: list[SlotPlace] = field(default_factory=list)


#: ``Conflict.rule_type`` for an overlap with busy time rather than a rule.
CALENDAR_BUSY = "calendar_busy"


@dataclass
class Conflict:
    """A scheduling conflict detected by the availability engine.

    ``rule`` is None for an overlap with busy time on the clinician's
    calendar, which no rule of theirs describes. Those are always SOFT: the
    engine reports them and leaves the booking to the clinician.
    """

    rule: AvailabilityRule | None
    enforcement: str  # EnforcementLevel value
    message: str
    suggested_alternatives: list[TimeSlot] = field(default_factory=list)

    @property
    def rule_type(self) -> str:
        """The crossed rule's type, or :data:`CALENDAR_BUSY` for busy time."""
        return self.rule.rule_type if self.rule is not None else CALENDAR_BUSY


@dataclass
class ConflictCheckResult:
    """Result of checking a proposed time against a user's availability rules.

    ``configured`` is False when the user has no availability rules at all —
    a distinct state from "checked and found nothing wrong". Zero rules means
    nothing has been asserted about availability, so ``conflicts`` is always
    empty in that case; callers that need to tell "not configured" apart from
    "configured and clear" should check ``configured`` rather than treating
    an empty ``conflicts`` list as an answer either way.
    """

    configured: bool
    conflicts: list[Conflict]


@dataclass
class FreeSlotsResult:
    """Result of computing free slots for a date.

    ``configured`` is False when the user has no availability rules at all,
    which is why ``slots`` is empty — not because the day is fully booked.
    Callers must check ``configured`` before treating an empty ``slots`` list
    as "no openings"; otherwise "not set up yet" renders as "fully booked".
    """

    configured: bool
    slots: list[TimeSlot]
    duration_minutes: int = 0
