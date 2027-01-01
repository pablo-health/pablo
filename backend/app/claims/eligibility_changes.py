# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What changed between a coverage's previous eligibility answer and its latest.

Data only: which field, before and after. How a change is worded, and what
it sets in motion, is the caller's.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, get_args

from ..models.eligibility import EligibilityChange, EligibilityField, EligibilitySummary
from ..models.eligibility_wire import EligibilityResponse
from ..repositories.coverage import is_rejection
from .eligibility import summarize_271

if TYPE_CHECKING:
    from datetime import datetime

    from ..models.coverage import PatientCoverage

_SUMMARY_FIELDS: tuple[EligibilityField, ...] = tuple(
    name for name in get_args(EligibilityField) if name != "member_id"
)


def eligibility_changes(
    previous: EligibilitySummary | None,
    latest: EligibilitySummary | None,
    previous_member_id: str | None,
    latest_member_id: str | None,
) -> list[EligibilityChange]:
    """One entry per field that differs; a field missing from either side is not compared."""
    if previous is None or latest is None:
        return []
    pairs: list[tuple[EligibilityField, object, object]] = [
        (name, getattr(previous, name), getattr(latest, name)) for name in _SUMMARY_FIELDS
    ]
    pairs.append(("member_id", previous_member_id, latest_member_id))
    changes = []
    for name, before, after in pairs:
        if before is None or after is None or before == after:
            continue
        kind = "changed"
        if name == "deductible_remaining_cents":
            rose = isinstance(before, int) and isinstance(after, int) and after > before
            kind = "deductible_reset" if rose else "deductible_changed"
        entry = {"field": name, "kind": kind, "before": before, "after": after}
        changes.append(EligibilityChange.model_validate(entry))
    return changes


def changes_for_coverage(coverage: PatientCoverage) -> list[EligibilityChange]:
    """The coverage's stored latest answer compared with the one before it.

    Nothing while the latest is a rejection: its status already says so.
    """
    if is_rejection(coverage.last_271):
        return []
    previous, previous_member = _read(coverage.previous_271, coverage.previous_verified_at)
    latest, latest_member = _read(coverage.last_271, coverage.verified_at)
    return eligibility_changes(previous, latest, previous_member, latest_member)


def _read(
    stored: dict | None, checked_at: datetime | None
) -> tuple[EligibilitySummary | None, str | None]:
    if stored is None or checked_at is None:
        return None, None
    response = EligibilityResponse.model_validate(stored)
    member_id = response.subscriber.memberId if response.subscriber else None
    return summarize_271(response, checked_at=checked_at), member_id
