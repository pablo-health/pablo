# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The error code a refresh report row carries when the payer gave no answer."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.claims.eligibility_refresh_report import _error_code
from app.db.eligibility_refresh_models import (
    EligibilityRefreshCheckRow,
    EligibilityRefreshItemRow,
)
from app.models.eligibility import EligibilitySummary

_ANSWER = EligibilitySummary(status="unknown", checked_at=datetime(2027, 1, 4, tzinfo=UTC))


def _item(status: str, error_code: str | None) -> EligibilityRefreshItemRow:
    return EligibilityRefreshItemRow(status=status, error_code=error_code)


def _check(status: str, batch_id: str | None) -> EligibilityRefreshCheckRow:
    return EligibilityRefreshCheckRow(status=status, batch_id=batch_id)


@pytest.mark.parametrize(
    ("item", "check", "reported"),
    [
        (("pending", None), ("pending", None), "not_sent"),  # the run stopped before the submit
        (("failed", "no_answer"), ("failed", None), "not_sent"),  # failed unanswered on stopping
        (("failed", "no_answer"), ("failed", "batch-1"), "no_answer"),
        (("pending", None), ("pending", "batch-1"), "no_answer"),
        (("failed", "invalid_request"), ("failed", None), "invalid_request"),
        (("failed", "72"), ("failed", "batch-1"), "72"),
    ],
)
def test_a_check_never_sent_is_not_reported_as_unanswered(
    item: tuple[str, str | None], check: tuple[str, str | None], reported: str
) -> None:
    assert _error_code(_item(*item), None, _check(*check)) == reported


@pytest.mark.parametrize(
    ("item", "check"),
    [
        (("failed", "no_answer"), ("failed", None)),  # the run stopped, failing it unanswered
        (("failed", "72"), ("pending", None)),  # refused, so the older answer's code stayed
    ],
)
def test_a_recheck_never_sent_is_not_reported_by_the_older_answer(
    item: tuple[str, str | None], check: tuple[str, str]
) -> None:
    assert _error_code(_item(*item), _ANSWER, _check(*check)) == "not_sent"


def test_a_row_with_an_answer_keeps_its_own_code() -> None:
    assert _error_code(_item("done", None), _ANSWER, _check("done", "batch-1")) == "unknown_status"
