# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A coverage and its payer as the coverage routes answer them."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..claims.eligibility import summary_for_coverage
from ..claims.eligibility_changes import changes_for_coverage
from ..models.coverage import CoverageResponse, PayerResponse

if TYPE_CHECKING:
    from ..models.coverage import PatientCoverage, Payer

#: Stored answers are vendor documents; the response carries their reading instead.
_NOT_RETURNED = {"payer_id", "last_271", "previous_271", "previous_verified_at"}


def to_payer_response(payer: Payer) -> PayerResponse:
    return PayerResponse(**payer.model_dump())


def to_coverage_response(coverage: PatientCoverage, payer: Payer) -> CoverageResponse:
    return CoverageResponse(
        payer=to_payer_response(payer),
        eligibility=summary_for_coverage(coverage),
        eligibility_changes=changes_for_coverage(coverage),
        **coverage.model_dump(exclude=_NOT_RETURNED),
    )
