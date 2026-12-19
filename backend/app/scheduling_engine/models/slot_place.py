# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Where a slot can be held, and what the engine needs to know to judge it."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .appointment_type import WhereOffered

PlaceKind = Literal["office", "video"]


@dataclass(frozen=True)
class SlotPlace:
    """One way a slot can be held.

    ``location_id`` names the office; it is None for video, and for an office
    block written before offices had ids. Asked for with ``at=``, an office
    with no id matches any office.
    """

    kind: PlaceKind
    location_id: str | None = None


VIDEO = SlotPlace("video")


@dataclass(frozen=True)
class PlaceFacts:
    """What judging a place needs beyond the rules. The default narrows nothing."""

    where_offered: Mapping[str, WhereOffered] = field(default_factory=dict)
    closed_location_ids: frozenset[str] = frozenset()

    def service(self, appointment_type_id: str | None) -> WhereOffered:
        """Where a service may be held; a listing for no service takes either."""
        if appointment_type_id is None:
            return "either"
        return self.where_offered.get(appointment_type_id, "either")
