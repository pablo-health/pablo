# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The booking window: two controls, and a conversion that never widens it.

``_offered`` mirrors how slots are picked to offer a client: the first scan
day from the earliest working day, the scan days from the horizon (its
calendar-day cutoff includes the last day), then the notice cutoff. Times are
wall-clock, as aware datetime arithmetic is.
"""

from __future__ import annotations

import importlib.util
import itertools
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from app.main import app
from app.routes.scheduling import get_appointment_type_repository
from app.scheduling_engine.repositories.appointment_type import InMemoryAppointmentTypeRepository

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi.testclient import TestClient

_PATH = Path(__file__).parents[1] / "alembic/versions/a9d4e7c2f163_booking_window_two_controls.py"
_spec = importlib.util.spec_from_file_location("booking_window_migration", _PATH)
assert _spec is not None
assert _spec.loader is not None
migration = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migration)

MON_FRI = frozenset(range(5))
MON_WED_FRI = frozenset({0, 2, 4})
TUESDAY = frozenset({1})
WEEKS = {"mon-fri": MON_FRI, "mon-wed-fri": MON_WED_FRI, "tuesday": TUESDAY}


@pytest.mark.parametrize(
    ("working", "expected"),
    [
        # Mon-Fri: day 2 from a Friday is Tuesday, so Monday (3 days on) must be passed.
        (MON_FRI, {0: 0, 1: 24, 2: 97, 5: 169}),
        (MON_WED_FRI, {0: 0, 1: 24, 2: 97, 5: 265}),
        (TUESDAY, {0: 0, 1: 24, 2: 193, 5: 697}),
    ],
)
def test_notice_for_earliest(working: frozenset[int], expected: dict[int, int]) -> None:
    assert {n: migration.notice_for_earliest(n, working) for n in expected} == expected


def test_a_type_on_the_practice_default_stays_on_it_when_that_is_enough() -> None:
    assert migration.migrated_notice(None, 24, 1, MON_FRI) is None
    assert migration.migrated_notice(None, 24, 2, MON_FRI) == 97
    assert migration.migrated_notice(120, 24, 2, MON_FRI) == 120


def _working_days(start: datetime, working: frozenset[int]) -> Iterator[datetime]:
    day = start
    while True:
        if day.weekday() in working:
            yield day
        day += timedelta(days=1)


def _offered(
    now: datetime, working: frozenset[int], earliest: int, notice: int, horizon: int, unit: str
) -> set[tuple[object, int]]:
    """Every (date, hour) slot offered, from slots at a few hours of each day."""
    if earliest <= 0:
        first = now
    else:
        first = next(
            itertools.islice(_working_days(now + timedelta(days=1), working), earliest - 1, None)
        )
    days = _working_days(first, working)
    if unit == "business":
        scan = list(itertools.islice(days, horizon))
    else:
        scan = list(
            itertools.takewhile(lambda d, end=first + timedelta(days=horizon): d <= end, days)
        )
    cutoff = now + timedelta(hours=notice)
    return {
        (d.date(), hour)
        for d in scan
        for hour in (0, 7, 12, 18, 23)
        if datetime.combine(d.date(), datetime.min.time()) + timedelta(hours=hour) >= cutoff
    }


_NOWS = [
    datetime(2026, 12, 7, 0, 30) + timedelta(days=d, hours=h) for d in range(7) for h in (0, 9, 23)
]
_OLD_WINDOWS = [
    (5, "business"),
    (10, "business"),
    (2, "business"),
    (14, "days"),
    (21, "days"),
    (60, "days"),
]


@pytest.mark.parametrize("week", WEEKS)
@pytest.mark.parametrize("earliest", [0, 1, 2, 3, 5])
def test_the_offered_window_never_widens(week: str, earliest: int) -> None:
    working = WEEKS[week]
    practice = 24
    for own, (horizon, unit), scale in itertools.product(
        [None, 0, 4, 24, 72, 168], _OLD_WINDOWS, (1, 2)
    ):
        new_own = migration.migrated_notice(own, practice, earliest, working)
        new_horizon = migration.horizon_days(horizon, unit, earliest)
        for now in _NOWS:
            before = _offered(
                now, working, earliest, practice if own is None else own, horizon * scale, unit
            )
            after = _offered(
                now,
                working,
                0,
                practice if new_own is None else new_own,
                new_horizon * scale,
                "days",
            )
            assert after <= before, (week, earliest, own, horizon, unit, scale, now)


@pytest.mark.parametrize(
    ("notice", "horizon"),
    [(4, 60), (48, 14), (168, 10)],  # 4 hours / 2 months, 2 days / 2 weeks, 1 week / 10 days
)
def test_the_api_stores_hours_and_calendar_days(
    client: TestClient, notice: int, horizon: int
) -> None:
    repo = InMemoryAppointmentTypeRepository()
    app.dependency_overrides[get_appointment_type_repository] = lambda: repo
    created = client.post("/api/appointment-types", json={"name": "Session"}).json()

    response = client.patch(
        f"/api/appointment-types/{created['id']}",
        json={"min_notice_hours": notice, "horizon": horizon, "horizon_unit": "days"},
    )

    assert response.status_code == 200, response.text

    listed = client.get("/api/appointment-types").json()["data"]
    saved = next(t for t in listed if t["id"] == created["id"])
    assert (saved["min_notice_hours"], saved["horizon"], saved["horizon_unit"]) == (
        notice,
        horizon,
        "days",
    )
    assert saved["earliest_offer_business_days"] == 0
