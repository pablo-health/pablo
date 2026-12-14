# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The pure half of the eligibility refresh: what a check may be sent as, and which pass is next.

No session and no client here, so every rule is tested without a database.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ..models.eligibility import EligibilitySummary
    from ..models.eligibility_refresh import PassKind
    from ..models.eligibility_wire import (
        EligibilityDependent,
        EligibilityRequest,
        EligibilitySubscriber,
    )

PRIMARY_SERVICE_TYPE = "MH"
#: The service types a run asks about outpatient mental health, in the order it tries them.
SERVICE_TYPES = ("MH", "CF", "A6")
#: The passes after the first checks, in order; each runs only if an item qualifies.
_FOLLOW_UPS: tuple[tuple[PassKind, str], ...] = (
    ("carveout", "MH"),
    *(("service_type", st) for st in SERVICE_TYPES),
)
_POLL_FIRST_SECONDS = 120.0
_POLL_MAX_SECONDS = 3600.0
_YYYYMMDD = 8


# ---------------------------------------------------------------------------
# Before a check is sent
# ---------------------------------------------------------------------------


def batch_problem(req: EligibilityRequest) -> str | None:
    """Why the vendor would refuse this check, or ``None``.

    One refused check refuses its whole batch, so a check with a problem is
    recorded failed and never sent.
    """
    people: list[EligibilitySubscriber | EligibilityDependent] = [
        req.subscriber,
        *(req.dependents or []),
    ]
    if not req.tradingPartnerServiceId:
        return "The payer has no electronic payer id."
    if not req.subscriber.memberId.strip():
        return "The member id is missing."
    for person in people:
        if not (person.firstName or "").strip() or not (person.lastName or "").strip():
            return "A first and last name are needed."
        dob = person.dateOfBirth or ""
        if len(dob) != _YYYYMMDD or not dob.isdigit():
            return "A date of birth is needed."
    return None


def for_batch(req: EligibilityRequest, service_type: str) -> EligibilityRequest:
    """The single check's inquiry, asked about ``service_type``."""
    encounter = {"serviceTypeCodes": [service_type]}
    return req.model_copy(
        update={"encounter": req.encounter.model_copy(update=encounter) if req.encounter else None}
    )


# ---------------------------------------------------------------------------
# Which pass comes next
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ItemState:
    """``lead`` and ``skip`` come from what the run has learned about the item's payer.

    ``lead`` is the service type its first check asks; ``skip`` the follow-up
    service types not worth asking. A pending item with a carve-out payer id
    is a known carve-out, sent straight to the administrator.
    """

    id: str
    status: str
    summary: EligibilitySummary | None
    carveout_payer_id: str | None
    lead: str = PRIMARY_SERVICE_TYPE
    skip: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class PassState:
    kind: PassKind
    service_type: str
    item_ids: frozenset[str]


@dataclass(frozen=True, slots=True)
class PassPlan:
    kind: PassKind
    service_type: str
    item_ids: tuple[str, ...]


def _has_numbers(summary: EligibilitySummary) -> bool:
    return (
        summary.copay_cents is not None
        or summary.coinsurance_pct is not None
        or summary.deductible_remaining_cents is not None
    )


def is_thin(summary: EligibilitySummary) -> bool:
    """Active, but with no copay, coinsurance or deductible to show."""
    return summary.status == "active" and not _has_numbers(summary)


def answers_better(summary: EligibilitySummary) -> bool:
    """Whether a follow-up pass's answer replaces the client's: active, with numbers."""
    return summary.status == "active" and _has_numbers(summary)


def _qualifies(item: ItemState, stage: tuple[PassKind, str], previous: PassState | None) -> bool:
    kind, service_type = stage
    if item.status != "done" or item.summary is None:
        return False
    if kind == "carveout":
        named = item.summary.carveout_administrator is not None
        return named and item.carveout_payer_id is not None
    unreachable_carveout = (
        item.summary.carveout_administrator is not None and item.carveout_payer_id is None
    )
    excused = {item.lead, *item.skip}
    if unreachable_carveout or not is_thin(item.summary) or service_type in excused:
        return False
    # A follow-up asks again only what the one before it left thin, or excused.
    return (
        previous is None
        or previous.kind != "service_type"
        or item.id in previous.item_ids
        or previous.service_type in excused
    )


def _known_carveout(item: ItemState) -> bool:
    return item.status == "pending" and item.carveout_payer_id is not None


def _first_check(items: Sequence[ItemState], passes: Sequence[PassState]) -> PassPlan | None:
    """The next pass of first checks: one per service type led with, known carve-outs apart.

    A known carve-out the administrator did not answer is still pending, with its
    route dropped: it gets a first check at its card's payer, once.
    """
    asked = frozenset().union(*(p.item_ids for p in passes))
    at_card = frozenset().union(*(p.item_ids for p in passes if p.kind == "primary"))
    waiting = [
        i
        for i in items
        if i.id not in asked
        or (i.status == "pending" and i.carveout_payer_id is None and i.id not in at_card)
    ]
    if not waiting:
        return None
    groups = [("primary", st) for st in SERVICE_TYPES] + [("carveout", st) for st in SERVICE_TYPES]
    for kind, service_type in groups:
        ids = tuple(
            i.id
            for i in waiting
            if i.lead == service_type and _known_carveout(i) == (kind == "carveout")
        )
        if ids:
            return PassPlan(kind, service_type, ids)  # type: ignore[arg-type]  # from groups above
    return None


def plan_next_pass(items: Sequence[ItemState], passes: Sequence[PassState]) -> PassPlan | None:
    """The next pass for a run, or ``None`` when the run is done.

    The one place a pass is chosen, so a per-payer profile changes the choice
    without reshaping the run. First checks come first; a recheck is the last
    pass of a run.
    """
    if not passes:
        return _first_check(items, passes) or PassPlan("primary", PRIMARY_SERVICE_TYPE, ())
    last = passes[-1]
    if last.kind == "recheck":
        return None
    first = _first_check(items, passes)
    if first is not None:
        return first
    seen: set[str] = set()
    done = set()
    for p in passes:
        if not p.item_ids.isdisjoint(seen):  # a pass of first checks asks nobody twice
            done.add((p.kind, p.service_type))
        seen |= p.item_ids
    start = max((n + 1 for n, stage in enumerate(_FOLLOW_UPS) if stage in done), default=0)
    previous_service_type = last if last.kind == "service_type" else None
    for stage in _FOLLOW_UPS[start:]:
        ids = tuple(i.id for i in items if _qualifies(i, stage, previous_service_type))
        if ids:
            return PassPlan(*stage, ids)
    return None


def poll_delay_seconds(attempt: int) -> float:
    """Wait before poll ``attempt`` (0-based): two minutes, doubling, capped at an hour."""
    return min(_POLL_FIRST_SECONDS * float(2**attempt), _POLL_MAX_SECONDS)
