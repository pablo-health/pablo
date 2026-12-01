# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Batch eligibility, in engine terms, and the refresh run as the API shows it.

``BatchCheck`` / ``BatchCheckResult`` / ``BatchPoll`` are what a
``ClearinghouseClient`` takes and returns for a batch. They are ours, not the
vendor's: the adapter maps its wire shape onto them.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from .claims_transport import (
    EligibilityRequest,  # noqa: TC001 — Pydantic resolves field types at runtime
    EligibilityResponse,  # noqa: TC001
)

#: The most checks one batch request may carry.
BATCH_LIMIT = 10_000


class BatchCheck(BaseModel):
    """One check in a batch. ``check_id`` comes back on its result, unchanged."""

    check_id: str
    request: EligibilityRequest


class BatchCheckResult(BaseModel):
    """A finished check: the payer's 271 (AAA errors included), or no answer.

    ``failure`` is a short code for a check that ended with no 271 at all
    (the vendor gave up, or refused the item); ``response`` is then ``None``.
    """

    check_id: str
    response: EligibilityResponse | None = None
    failure: str | None = None


class BatchPoll(BaseModel):
    """Every check of a batch finished so far; ``finished`` once none is in progress."""

    results: list[BatchCheckResult]
    finished: bool


PassKind = Literal["primary", "carveout", "service_type", "recheck"]


class RefreshPassResponse(BaseModel):
    pass_kind: PassKind
    service_type: str
    ordinal: int
    status: str
    check_count: int
    completed: int
    failed: int
    pending: int
    started_at: datetime
    finished_at: datetime | None


class RefreshRunResponse(BaseModel):
    id: str
    status: str
    total: int
    check_count: int
    started_at: datetime
    finished_at: datetime | None
    passes: list[RefreshPassResponse]
