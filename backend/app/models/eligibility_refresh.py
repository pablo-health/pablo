# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Batch eligibility, in engine terms, and the refresh run as the API shows it.

``BatchCheck`` / ``BatchCheckResult`` / ``BatchPoll`` are what a
``ClearinghouseClient`` takes and returns for a batch. They are ours, not the
vendor's: the adapter maps its wire shape onto them.
"""

from __future__ import annotations

import statistics
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, computed_field

from .eligibility_wire import (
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


#: The report's groups, in the order a row is placed: the first that applies wins.
ReportGroup = Literal[
    "coverage_ended", "plan_changed", "check_failed", "carveout", "authorization", "active"
]


class RefreshReportRow(BaseModel):
    """One client and the fields the page writes its next step from.

    ``also`` is every other action group that applies. Amounts are from the
    answering 271; with ``answered_by == "carveout"`` they are the administrator's.
    """

    patient_id: str
    first_name: str
    last_name: str
    group: ReportGroup
    also: list[ReportGroup]
    answered_by: PassKind | None
    answered_service_type: str | None
    checked_at: datetime | None
    plan_name: str | None
    plan_on_file: str | None
    copay_cents: int | None
    coinsurance_pct: float | None
    deductible_remaining_cents: int | None
    carveout_name: str | None
    error_code: str | None
    error_detail: str | None


class ServiceTypeCount(BaseModel):
    checks: int = 0
    answered: int = 0


class CarveoutCount(BaseModel):
    administrator: str
    administrator_payer_id: str | None = None
    count: int = 0


class PayerProfile(BaseModel):
    """Counts for one payer id. ``answered`` is first checks it answered, the carve-out base.

    ``responses`` is checks of any pass it answered without a rejection.

    ``follow_ups`` holds, per follow-up service type, whether it found
    benefits in each of the last runs that asked it. ``response_seconds`` is
    the latest submit-to-answer times.
    """

    payer_id: str
    answered: int = 0
    responses: int = 0
    service_types: dict[str, ServiceTypeCount] = Field(default_factory=dict)
    carveouts: list[CarveoutCount] = Field(default_factory=list)
    pass_checks: dict[str, int] = Field(default_factory=dict)
    reject_codes: dict[str, int] = Field(default_factory=dict)
    follow_ups: dict[str, list[bool]] = Field(default_factory=dict)
    response_seconds: list[int] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]  # mypy reads a decorated property as untyped
    @property
    def median_response_seconds(self) -> int | None:
        return round(statistics.median(self.response_seconds)) if self.response_seconds else None


class RefreshReportPayer(BaseModel):
    """A payer on the cards of the run's clients, and what refreshes have learned about it."""

    payer_id: str
    name: str
    profile: PayerProfile | None = None


class RefreshReportResponse(BaseModel):
    """The report on one settled run, counted over the clients the reader may see."""

    run_id: str
    started_at: datetime
    finished_at: datetime | None
    clients_checked: int
    check_count: int
    needs_action: int
    rows: list[RefreshReportRow]
    payers: list[RefreshReportPayer] = Field(default_factory=list)
