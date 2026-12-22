# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What the payer directory says each enrollment costs, read from captured entries.

The directory keys ``enrollment.transactionEnrollmentProcesses`` by its own
process names, not the ``transactionSupport`` names, so these tests read real
directory entries rather than ones written to match the code.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.claims.enrollment import (
    enrollment_process,
    filing_order,
    moves_every_npi_under_the_tax_id,
)
from app.models.claims_transport import Payer

_FIXTURES = Path(__file__).parent / "fixtures" / "clearinghouse"


def _directory_entry(fixture: str, payer_id: str) -> Payer:
    items = json.loads((_FIXTURES / fixture).read_text())["items"]
    return next(
        Payer.model_validate(item["payer"])
        for item in items
        if item["payer"]["primaryPayerId"] == payer_id
    )


class TestHighmarkPennsylvania:
    """A commercial payer that wants enrollment for claims, eligibility and remits."""

    def setup_method(self) -> None:
        self.entry = _directory_entry("payer_search_highmark_pa.json", "54771")

    def test_claims_and_eligibility_processes_are_found(self) -> None:
        claims = enrollment_process(self.entry, "837P")
        eligibility = enrollment_process(self.entry, "270")

        assert claims is not None
        assert (claims.type, claims.timeframe) == ("ONE_CLICK", "DAYS")
        assert eligibility is not None
        assert (eligibility.type, eligibility.timeframe) == ("ONE_CLICK", "DAYS")

    def test_remits_process_is_found(self) -> None:
        remits = enrollment_process(self.entry, "835")

        assert remits is not None
        assert (remits.type, remits.timeframe) == ("ONE_CLICK", "WEEKS")

    def test_the_days_long_waits_are_filed_before_the_weeks_long_one(self) -> None:
        assert filing_order(self.entry, ["835", "270", "837P"]) == ["837P", "270", "835"]

    def test_remits_can_be_enrolled_for_her_npi_alone(self) -> None:
        assert moves_every_npi_under_the_tax_id(self.entry, "835") is False


def test_eligibility_process_of_the_insurance_discovery_payer_is_found() -> None:
    entry = _directory_entry("payer_search_test_payer.json", "DISCOVERY")

    process = enrollment_process(entry, "270")

    assert process is not None
    assert (process.type, process.timeframe) == ("ONE_CLICK", "HOURS")
