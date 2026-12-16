# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Re-issue reasons, a re-issue's pre-fill, and the $300 warning line."""

from __future__ import annotations

from datetime import date

import pytest
from app.claims.good_faith_estimate import EstimateLine, Quote, over_by_300
from app.claims.good_faith_estimate_upkeep import _reason, prefill

_HELD = {"type": "t1", "code": "90837", "cents": 15000, "rule": "FREQ=WEEKLY"}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"cents": 17500}, "fee_changed"),
        ({"rule": "FREQ=WEEKLY;INTERVAL=2"}, "frequency_changed"),
        ({"type": "t2"}, "services_changed"),
        ({"code": "90834"}, "services_changed"),
        ({"cents": 17500, "rule": "FREQ=MONTHLY"}, "frequency_changed"),
        ({"cents": 17500, "code": "90834"}, "services_changed"),
        ({"rule": "FREQ=MONTHLY", "code": "90834"}, "services_changed"),
        ({}, None),
    ],
)
def test_the_reason_names_what_moved(change: dict[str, object], reason: str | None) -> None:
    assert _reason({"s1": _HELD}, {"s1": {**_HELD, **change}}) == reason


def test_a_series_booked_or_ended_since_is_not_a_change() -> None:
    assert _reason({"s1": _HELD}, {"s2": {**_HELD, "cents": 1}}) is None
    assert _reason({"s1": _HELD, "s2": _HELD}, {"s1": _HELD}) is None


def _quote(series: str, start: date, end: date, cents: int | None) -> Quote:
    line = EstimateLine(description="Therapy", service_code="90837", unit_cents=cents, quantity=4)
    return Quote(
        appointment_id=series,
        series_id=series,
        appointment_type_id=None,
        period_start=start,
        period_end=end,
        line=line,
    )


def test_prefill_runs_from_today_over_every_series_at_most_twelve_months() -> None:
    today = date(2027, 3, 1)
    series = [
        (_quote("a", date(2027, 3, 8), date(2028, 3, 7), 15000), "FREQ=WEEKLY"),
        (_quote("b", date(2027, 3, 9), date(2027, 3, 9), None), None),
    ]
    fields = prefill(list(reversed(series)), today)
    assert (fields["period_start"], fields["period_end"]) == (today, date(2028, 2, 29))
    assert [line["unit_cents"] for line in fields["line_items"]] == [15000, None]  # type: ignore[attr-defined]
    assert fields["appointment_id"] == "a"  # the soonest booking names the clinician
    assert prefill([], today) == {"period_start": today, "period_end": today, "line_items": []}


@pytest.mark.parametrize(("billed", "over"), [(70_000 + 29_999, False), (70_000 + 30_000, True)])
def test_over_by_300_starts_at_three_hundred_dollars(billed: int, over: bool) -> None:
    assert over_by_300(billed, 70_000) is over


def test_over_by_300_needs_a_total() -> None:
    assert over_by_300(10**9, None) is False
