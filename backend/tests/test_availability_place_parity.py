# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""No practice loses a bookable time when its blocks are given a place.

Each rule set is offered over 14 days across the 2027 spring daylight-saving
change, for no type and for each type, once as written and once with every
practice-wide block stamped by the ``8bdceeb8d8d2`` revision. The slot lists
must be identical. This must keep passing once the engine reads places.
"""

from __future__ import annotations

import importlib.util
import itertools
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from app.models.availability_rule_params import validate_rule_params
from app.scheduling_engine.models.appointment import Appointment, AppointmentStatus
from app.scheduling_engine.models.availability import AvailabilityRule, RuleType
from app.scheduling_engine.repositories.appointment import InMemoryAppointmentRepository
from app.scheduling_engine.repositories.availability_rule import InMemoryAvailabilityRuleRepository
from app.scheduling_engine.services.availability import AvailabilityEngine

_PATH = Path(__file__).parents[1] / "alembic/versions/8bdceeb8d8d2_practice_locations.py"
_spec = importlib.util.spec_from_file_location("practice_locations_migration", _PATH)
assert _spec is not None
assert _spec.loader is not None
migration = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migration)

USER = "user-1"
OFFICE = "7b1f8a52-1c3e-4b0f-9a59-6f7f3f0a1b2c"
INTAKE = "type-intake"
SESSION = "type-session"
TZ = ZoneInfo("America/New_York")
#: Monday 2027-03-08 to Sunday 2027-03-21; clocks go forward on Sunday 2027-03-14.
DAYS = [date(2027, 3, 8) + timedelta(days=n) for n in range(14)]
_ids = itertools.count()

Spec = tuple[str, dict[str, Any], dict[str, Any]]


def _weekdays(start: str, end: str, days: range = range(5)) -> list[Spec]:
    return [("working_hours", {"day_of_week": d, "start": start, "end": end}, {}) for d in days]


RULE_SETS: dict[str, list[Spec]] = {
    "one range a day": _weekdays("09:00", "17:00"),
    "split day": _weekdays("09:00", "12:00") + _weekdays("13:00", "17:00"),
    "type-scoped window": [
        *_weekdays("09:00", "17:00"),
        ("working_hours", {"day_of_week": 1, "start": "08:00", "end": "13:00"}, {"type": INTAKE}),
    ],
    "exclusive window, hard": [
        *_weekdays("09:00", "17:00"),
        (
            "working_hours",
            {"day_of_week": 2, "start": "09:00", "end": "11:00"},
            {"type": INTAKE, "exclusive": True},
        ),
    ],
    "exclusive window, soft": [
        *_weekdays("09:00", "17:00"),
        (
            "working_hours",
            {"day_of_week": 3, "start": "14:00", "end": "16:00"},
            {"type": SESSION, "exclusive": True, "soft": True},
        ),
    ],
    "lunch": [
        *_weekdays("09:00", "17:00"),
        ("block_time_range", {"start": "12:00", "end": "13:00"}, {}),
    ],
    "floating block": [
        *_weekdays("09:00", "17:00"),
        (
            "floating_block",
            {
                "duration_minutes": 60,
                "window_start": "11:30",
                "window_end": "14:00",
                "days_of_week": [0, 1, 2, 3, 4],
                "label": "Lunch",
            },
            {},
        ),
    ],
    "buffers": [
        *_weekdays("09:00", "17:00"),
        ("buffer_before", {"minutes": 15}, {}),
        ("buffer_after", {"minutes": 10}, {}),
    ],
    "max per day": [*_weekdays("09:00", "17:00"), ("max_per_day", {"max": 2}, {"soft": True})],
    "half-hour alignment": [
        *_weekdays("08:15", "16:45"),
        ("session_defaults", {"duration_minutes": 50, "alignment": "half_hour"}, {}),
    ],
    "weekend day": _weekdays("10:00", "14:00", range(5, 7)),
    "overnight daylight-saving Sunday": _weekdays("01:00", "04:00", range(6, 7)),
}


def _rules(specs: list[Spec], *, stamp: bool) -> list[AvailabilityRule]:
    rules = []
    for rule_type, raw, scope in specs:
        params = validate_rule_params(rule_type, raw)
        type_id = scope.get("type")
        if stamp and rule_type == RuleType.WORKING_HOURS and type_id is None:
            params = validate_rule_params(rule_type, migration.stamped_params(params, OFFICE))
            assert params["place"] == "office"
        rules.append(
            AvailabilityRule(
                id=f"rule-{next(_ids)}",
                user_id=USER,
                rule_type=rule_type,
                enforcement="soft" if scope.get("soft") else "hard",
                params=params,
                appointment_type_id=type_id,
                allow_other_types=not scope.get("exclusive"),
            )
        )
    return rules


def _booked() -> InMemoryAppointmentRepository:
    """Two sessions on each weekday, so buffers and caps have something to bite on."""
    repo = InMemoryAppointmentRepository()
    for day in DAYS[:5] + DAYS[7:12]:
        for hour in (10, 14):
            start = datetime(day.year, day.month, day.day, hour, tzinfo=TZ)
            repo.create(
                Appointment(
                    id=f"appt-{next(_ids)}",
                    user_id=USER,
                    patient_id="patient-1",
                    title="Session",
                    start_at=start,
                    end_at=start + timedelta(minutes=50),
                    duration_minutes=50,
                    status=AppointmentStatus.CONFIRMED,
                    session_type="individual",
                )
            )
    return repo


def _offered(specs: list[Spec], *, stamp: bool) -> list[tuple[Any, ...]]:
    rule_repo = InMemoryAvailabilityRuleRepository()
    for rule in _rules(specs, stamp=stamp):
        rule_repo.create(rule)
    engine = AvailabilityEngine(rule_repo, _booked())
    offered = []
    for day, type_id in itertools.product(DAYS, (None, INTAKE, SESSION)):
        result = engine.get_free_slots(USER, day.isoformat(), tz=TZ, appointment_type_id=type_id)
        offered.append((day, type_id, result.configured))
        offered.extend((day, type_id, s.start, s.end, s.over_cap) for s in result.slots)
    return offered


@pytest.mark.parametrize("name", RULE_SETS)
def test_stamping_every_block_with_a_place_offers_exactly_the_same_times(name: str) -> None:
    before = _offered(RULE_SETS[name], stamp=False)
    assert any(len(entry) == 5 for entry in before), "the rule set offers nothing to compare"
    assert _offered(RULE_SETS[name], stamp=True) == before
