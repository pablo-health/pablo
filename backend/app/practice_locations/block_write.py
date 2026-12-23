# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The place on a block of a clinician's week, checked and filled in as it is written.

Every write of an availability rule goes through :func:`check_block_write`
before it is stored. Only practice-wide ``working_hours`` rules carry a place.
"""

from __future__ import annotations

from datetime import time
from typing import TYPE_CHECKING, Any

from ..api_errors import ConflictError, UnprocessableEntityError
from ..scheduling_engine.models.availability import RuleType
from ..scheduling_engine.services.block_places import week_letter

if TYPE_CHECKING:
    from ..scheduling_engine.models.availability import AvailabilityRule
    from ..scheduling_engine.repositories.availability_rule import AvailabilityRuleRepository
    from .repository import PracticeLocationRepository

PLACE_KEYS = ("place", "location_id", "video_from_office", "week", "week_a_start")

SERVICE_WINDOW_HAS_NO_PLACE = (
    "Hours set for one service have no place; the place comes from the clinician's own hours."
)
UNKNOWN_OFFICE = "That office does not exist."
ARCHIVED_OFFICE = "That office is closed. Choose another place."
NO_ACTIVE_OFFICE = "Every office is archived. Restore one, or make these video hours."
WEEK_OUT_OF_STEP = (
    "This two-week pattern starts on a different week from your other alternating hours."
)
TWO_PLACES_AT_ONCE = "Two places overlap on the same day. Change one, then save again."


def check_block_write(
    rule: AvailabilityRule,
    *,
    rules: AvailabilityRuleRepository,
    offices: PracticeLocationRepository,
    kept_location_id: str | None = None,
    siblings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The params to store for ``rule``, with its place filled in.

    An office block with no office goes to the practice's first active one,
    and takes video unless it says not. ``kept_location_id`` is the office the
    block named before this write: an archived office may stay, not be chosen.
    ``siblings`` are the params of the week's other blocks when a whole week is
    written; by default, the clinician's stored blocks. Raises 422 for a place
    the rule cannot have, 409 for hours that overlap the same clinician's hours
    in another place.
    """
    params = dict(rule.params)
    if rule.rule_type != RuleType.WORKING_HOURS:
        return params
    if rule.appointment_type_id is not None:
        if any(key in params for key in PLACE_KEYS):
            raise UnprocessableEntityError(SERVICE_WINDOW_HAS_NO_PLACE)
        return params

    if params.setdefault("place", "office") == "office":
        location_id = params.get("location_id")
        if location_id is None:
            params["location_id"] = _first_office_id(offices)
        else:
            office = offices.get(location_id)
            if office is None:
                raise UnprocessableEntityError(UNKNOWN_OFFICE)
            if not office.active and location_id != kept_location_id:
                raise UnprocessableEntityError(ARCHIVED_OFFICE)
        params.setdefault("video_from_office", True)

    others = (
        siblings
        if siblings is not None
        else [
            other.params
            for other in rules.list_by_user(rule.user_id)
            if other.id != rule.id
            and other.rule_type == RuleType.WORKING_HOURS
            and other.appointment_type_id is None
        ]
    )
    _refuse_week_out_of_step(params, others)
    _refuse_two_places_at_once(params, others, offices)
    return params


def legacy_office_id(offices: PracticeLocationRepository) -> str | None:
    """The office a stored block that names none reads as: the first active one."""
    active = offices.list()
    return active[0].id if active else None


def _first_office_id(offices: PracticeLocationRepository) -> str:
    offices.ensure_first_office()
    office_id = legacy_office_id(offices)
    if office_id is None:
        raise UnprocessableEntityError(NO_ACTIVE_OFFICE)
    return office_id


def _refuse_week_out_of_step(params: dict[str, Any], others: list[dict[str, Any]]) -> None:
    if "week_a_start" not in params:
        return
    for other in others:
        if (
            "week_a_start" in other
            and week_letter(other["week_a_start"], params["week_a_start"]) == "b"
        ):
            raise UnprocessableEntityError(WEEK_OUT_OF_STEP)


def _span(params: dict[str, Any]) -> tuple[time, time] | None:
    try:
        return time.fromisoformat(params["start"]), time.fromisoformat(params["end"])
    except (KeyError, TypeError, ValueError):
        return None  # a legacy block with no usable range overlaps nothing


def _weeks_meet(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return a.get("week") is None or b.get("week") is None or a["week"] == b["week"]


def _refuse_two_places_at_once(
    params: dict[str, Any], others: list[dict[str, Any]], offices: PracticeLocationRepository
) -> None:
    span = _span(params)
    if span is None:
        return
    implicit: list[str | None] = []  # looked up only if a stored block leaves its office unnamed

    def place(block: dict[str, Any]) -> tuple[str, str | None]:
        if block.get("place", "office") == "video":
            return ("video", None)
        if "location_id" in block:
            return ("office", block["location_id"])
        if not implicit:
            implicit.append(legacy_office_id(offices))
        return ("office", implicit[0])

    for other in others:
        other_span = _span(other)
        if (
            other_span is not None
            and other.get("day_of_week") == params.get("day_of_week")
            and _weeks_meet(other, params)
            and span[0] < other_span[1]
            and other_span[0] < span[1]
            and place(other) != place(params)
        ):
            raise ConflictError(TWO_PLACES_AT_ONCE)
