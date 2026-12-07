# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The error code a refresh report row carries when the payer gave no answer."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.claims.eligibility_refresh_report import _error_code
from app.db.eligibility_refresh_models import EligibilityRefreshItemRow
from app.models.eligibility import EligibilitySummary


def _item(status: str, error_code: str | None) -> EligibilityRefreshItemRow:
    return EligibilityRefreshItemRow(status=status, error_code=error_code)


@pytest.mark.parametrize(
    ("status", "stored", "sent", "reported"),
    [
        ("pending", None, False, "not_sent"),  # the run stopped before the submit
        ("failed", "no_answer", False, "not_sent"),  # failed as unanswered when it stopped
        ("failed", "no_answer", True, "no_answer"),
        ("pending", None, True, "no_answer"),
        ("failed", "invalid_request", False, "invalid_request"),
        ("failed", "72", True, "72"),
    ],
)
def test_a_check_never_sent_is_not_reported_as_unanswered(
    status: str, stored: str | None, sent: bool, reported: str
) -> None:
    assert _error_code(_item(status, stored), None, sent) == reported


def test_a_row_with_an_answer_keeps_its_own_code() -> None:
    summary = EligibilitySummary(status="unknown", checked_at=datetime(2027, 1, 4, tzinfo=UTC))
    assert _error_code(_item("done", None), summary, sent=False) == "unknown_status"
