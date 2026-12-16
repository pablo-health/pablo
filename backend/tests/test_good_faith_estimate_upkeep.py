# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Re-issue reasons, a re-issue's pre-fill, and the $300 warning line."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from app.claims.good_faith_estimate import EstimateLine, Quote, over_by_300
from app.claims.good_faith_estimate_upkeep import _basis, _reason, _Series, prefill

_HELD = {"code": "90837", "cents": 15000, "rule": "FREQ=WEEKLY"}
_ME = "u1/t1"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"cents": 17500}, "fee_changed"),
        ({"rule": "FREQ=WEEKLY;INTERVAL=2"}, "frequency_changed"),
        ({"code": "90834"}, "services_changed"),
        ({"cents": 17500, "rule": "FREQ=MONTHLY"}, "frequency_changed"),
        ({"cents": 17500, "code": "90834"}, "services_changed"),
        ({"rule": "FREQ=MONTHLY", "code": "90834"}, "services_changed"),
        ({}, None),
    ],
)
def test_the_reason_names_what_moved(change: dict[str, object], reason: str | None) -> None:
    assert _reason({_ME: _HELD}, {_ME: {**_HELD, **change}}) == reason


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({}, None),  # another type at the same code, fee and rule holds nothing new
        ({"rule": "FREQ=WEEKLY;INTERVAL=2"}, "frequency_changed"),
        ({"cents": 17500}, "fee_changed"),
        ({"code": "90834"}, "services_changed"),
    ],
)
def test_a_service_under_another_type_matches_by_code(
    change: dict[str, object], reason: str | None
) -> None:
    assert _reason({_ME: _HELD}, {"u1/t2": {**_HELD, **change}}) == reason


def test_an_ended_service_or_nothing_held_is_not_a_change() -> None:
    assert _reason({_ME: _HELD, "u1/t2": {**_HELD, "code": "90834"}}, {_ME: _HELD}) is None
    assert _reason({_ME: _HELD}, {}) is None
    assert _reason({}, {_ME: _HELD}) is None  # first sight


def test_one_change_among_several_services_names_the_first_by_precedence() -> None:
    old = {_ME: _HELD, "u2/": {**_HELD, "code": "90834"}}
    new = {_ME: {**_HELD, "cents": 1}, "u2/": {**_HELD, "code": "90834", "rule": None}}
    assert _reason(old, new) == "frequency_changed"


def _series(key: str, start: date, rule: str | None, until: int, cents: int = 15000) -> _Series:
    quoted = _quote(key, start, start, cents)
    return _Series(key, quoted, rule, datetime(2027, 1, until, tzinfo=UTC))


def test_the_basis_keeps_the_series_that_runs_latest_inside_the_period() -> None:
    left = _series(_ME, date(2027, 3, 8), "FREQ=WEEKLY", until=8)  # one visit left of an old one
    rebooked = _series(_ME, date(2027, 3, 15), "FREQ=WEEKLY;INTERVAL=2", until=28)
    one_off = _series(_ME, date(2027, 3, 9), None, until=30)
    after = _series("u1/t2", date(2027, 6, 1), "FREQ=WEEKLY", until=30)
    basis = _basis([rebooked, after, one_off, left], date(2027, 5, 31))
    assert basis == {_ME: {"code": "90837", "cents": 15000, "rule": "FREQ=WEEKLY;INTERVAL=2"}}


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
    when = datetime(2027, 3, 9, tzinfo=UTC)
    series = [
        _Series("u/a", _quote("a", date(2027, 3, 8), date(2028, 3, 7), 15000), "FREQ=WEEKLY", when),
        _Series("u/b", _quote("b", date(2027, 3, 9), date(2027, 3, 9), None), None, when),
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
