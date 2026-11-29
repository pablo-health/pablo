# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The pure half of the eligibility refresh: what a check may be sent as, and which pass is next.

No session and no client here, so every rule is tested without a database.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ..models.claims_transport import (
        EligibilityDependent,
        EligibilityRequest,
        EligibilitySubscriber,
    )
    from ..models.eligibility import EligibilitySummary
    from ..models.eligibility_refresh import PassKind

PRIMARY_SERVICE_TYPE = "MH"
#: The passes after the primary one, in order; each runs only if an item qualifies.
_FOLLOW_UPS: tuple[tuple[PassKind, str], ...] = (
    ("carveout", "MH"),
    ("service_type", "CF"),
    ("service_type", "A6"),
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
        if person.gender not in (None, "M", "F"):
            return "Sex can only be sent as M or F."
    return None


def for_batch(req: EligibilityRequest, service_type: str) -> EligibilityRequest:
    """The single check's inquiry, asked about ``service_type``, with no ``U`` sex.

    Sex is optional on the wire and the batch accepts only M or F, so an
    unspecified sex is left off rather than failing the check.
    """
    subscriber = req.subscriber.model_copy(
        update={"gender": req.subscriber.gender if req.subscriber.gender != "U" else None}
    )
    dependents = [
        d.model_copy(update={"gender": d.gender if d.gender != "U" else None})
        for d in req.dependents or []
    ]
    encounter = {"serviceTypeCodes": [service_type]}
    return req.model_copy(
        update={
            "subscriber": subscriber,
            "dependents": dependents or None,
            "encounter": req.encounter.model_copy(update=encounter) if req.encounter else None,
        }
    )


# ---------------------------------------------------------------------------
# Which pass comes next
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ItemState:
    id: str
    status: str
    summary: EligibilitySummary | None
    carveout_payer_id: str | None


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


def _qualifies(item: ItemState, kind: PassKind, previous: PassState | None) -> bool:
    if item.status != "done" or item.summary is None:
        return False
    if kind == "carveout":
        return item.carveout_payer_id is not None
    unreachable_carveout = (
        item.summary.carveout_administrator is not None and item.carveout_payer_id is None
    )
    if unreachable_carveout or not is_thin(item.summary):
        return False
    return previous is None or previous.kind != "service_type" or item.id in previous.item_ids


def plan_next_pass(items: Sequence[ItemState], passes: Sequence[PassState]) -> PassPlan | None:
    """The next pass for a run, or ``None`` when the run is done.

    The one place a pass is chosen, so a per-payer profile can change the
    choice without reshaping the run. A recheck is the last pass of a run.
    """
    if not passes:
        return PassPlan("primary", PRIMARY_SERVICE_TYPE, tuple(i.id for i in items))
    last = passes[-1]
    if last.kind == "recheck":
        return None
    done = {(p.kind, p.service_type) for p in passes}
    start = max((n + 1 for n, stage in enumerate(_FOLLOW_UPS) if stage in done), default=0)
    previous_service_type = last if last.kind == "service_type" else None
    for kind, service_type in _FOLLOW_UPS[start:]:
        ids = tuple(i.id for i in items if _qualifies(i, kind, previous_service_type))
        if ids:
            return PassPlan(kind, service_type, ids)
    return None


def poll_delay_seconds(attempt: int) -> float:
    """Wait before poll ``attempt`` (0-based): two minutes, doubling, capped at an hour."""
    return min(_POLL_FIRST_SECONDS * float(2**attempt), _POLL_MAX_SECONDS)
