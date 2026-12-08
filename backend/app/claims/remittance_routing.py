# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which remittances need a person, and what kind of follow-up each needs.

A claim paid nothing because the charge went to the deductible and one paid
nothing because a field was missing both post as partial. Only the
adjustment reason codes tell them apart, so this reads them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from .codes.lookup import ROUTINE, Category, categorize
from .events import CodeRef
from .holds import codes_of

if TYPE_CHECKING:
    from ..models.claims_responses import RemittanceClaim
    from .remittance import RemittanceEvent


@dataclass(frozen=True, slots=True)
class Routing:
    """The claim event a posting calls for."""

    kind: Literal["denied", "partial"]
    follow_up: Category | None
    codes: tuple[CodeRef, ...]


def routing_for(event: RemittanceEvent, detail: RemittanceClaim | None) -> Routing | None:
    """The event to announce for this posting, or ``None`` when nothing needs a person.

    A denial always does. A partial does when any adjustment is outside the
    routine categories. The first listed one, in the payer's order, names the
    follow-up; an unlisted code is ``other``, never routine. With no codes to
    read (a denial known only from the timeline), there is no follow-up to name.
    """
    adjustments = codes_of(detail) if detail is not None else []
    pressing = [
        category
        for category in (categorize(a["group_code"], a["reason_code"]) for a in adjustments)
        if category not in ROUTINE
    ]
    if event == "deny":
        kind: Literal["denied", "partial"] = "denied"
    elif event == "pay_partial" and pressing:
        kind = "partial"
    else:
        return None
    listed = [category for category in pressing if category != "other"]
    codes = dict.fromkeys(
        CodeRef(system="carc", code=f"{a['group_code']}-{a['reason_code']}") for a in adjustments
    )
    follow_up: Category | None = next(iter(listed), "other") if adjustments else None
    return Routing(kind=kind, follow_up=follow_up, codes=tuple(codes))
