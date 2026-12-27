# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The scheduled re-check's new year begins at noon UTC on Jan 1: Jan 1 in every US zone."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.claims.eligibility_schedule import year_start

NOON = datetime(2027, 1, 1, 12, tzinfo=UTC)
LAST_YEAR = datetime(2026, 1, 1, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2027, 1, 1, 4, tzinfo=UTC), LAST_YEAR),  # Dec 31, 11 pm Eastern
        (datetime(2027, 1, 1, 11, 59, tzinfo=UTC), LAST_YEAR),  # Dec 31, 1:59 am in Hawaii
        (NOON, NOON),
        (datetime(2027, 1, 1, 13, tzinfo=UTC), NOON),
        (datetime(2027, 7, 15, tzinfo=UTC), NOON),
        (datetime(2027, 12, 31, 23, 59, tzinfo=UTC), NOON),
    ],
)
def test_year_start(now: datetime, expected: datetime) -> None:
    assert year_start(now) == expected
