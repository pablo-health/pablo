#!/usr/bin/env python3
# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Regenerate the painted-week cases the calendar's schedule is pinned to.

Settings draws the week the server folds (``painted_week``); the calendar
draws its own reading of the rules (``schedule.ts``). Both are held to this
file, so the two pictures stay one. Each case is a rule set and, per weekday,
the working minutes it folds to. Run after changing ``painted_week`` or
:data:`CASES` and commit the result; ``test_painted_week_cases.py`` fails if
it is stale.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.scheduling_engine.models.availability import AvailabilityRule
from app.scheduling_engine.services.local_day import hhmm_to_minutes as minutes
from app.scheduling_engine.services.painted_week import painted_week

CASES_PATH = (
    Path(__file__).resolve().parents[2] / "frontend" / "src" / "types" / "paintedWeekCases.json"
)
WEST = "0c6a1f6e-0000-4000-8000-00000000000a"
MIDTOWN = "0c6a1f6e-0000-4000-8000-00000000000b"


def _hours(day: int, start: str, end: str, **place: Any) -> dict[str, Any]:
    return {"rule_type": "working_hours", "params": {"day_of_week": day, "start": start,
            "end": end, **place}}  # fmt: skip


def _weekdays(start: str, end: str) -> list[dict[str, Any]]:
    return [_hours(day, start, end) for day in range(5)]


CASES: dict[str, list[dict[str, Any]]] = {
    "one range a day": _weekdays("09:00", "17:00"),
    "a split day": [_hours(0, "09:00", "12:00"), _hours(0, "13:00", "17:00")],
    "a lunch block": [
        *_weekdays("09:00", "17:00"),
        {"rule_type": "block_time_range", "params": {"start": "12:00", "end": "13:00"}},
    ],
    "a blocked weekday": [
        *_weekdays("09:00", "17:00"),
        {"rule_type": "block_day_of_week", "params": {"day_of_week": 2}},
    ],
    "overlapping hours rules": [_hours(1, "09:00", "13:00"), _hours(1, "12:00", "18:00")],
    "a type-scoped window": [
        _hours(0, "09:00", "17:00"),
        {
            "rule_type": "working_hours",
            "appointment_type_id": "type-intake",
            "params": {"day_of_week": 0, "start": "10:00", "end": "12:00"},
        },
        {
            "rule_type": "block_time_range",
            "appointment_type_id": "type-intake",
            "params": {"start": "14:00", "end": "15:00"},
        },
    ],
    "two places in one day": [
        _hours(0, "09:00", "12:00", place="office", location_id=WEST, video_from_office=True),
        _hours(0, "12:00", "17:00", place="office", location_id=MIDTOWN, video_from_office=False),
        _hours(3, "08:15", "11:45", place="video"),
    ],
    "a break that splits a day off-grid": [
        _hours(4, "08:00", "18:00"),
        {"rule_type": "block_time_range", "params": {"start": "11:15", "end": "12:40"}},
        {"rule_type": "block_time_range", "params": {"start": "17:30", "end": "19:00"}},
    ],
}


def _rule(index: int, fields: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": f"rule-{index}",
        "user_id": "clinician-1",
        "enforcement": "hard",
        "appointment_type_id": None,
        "allow_other_types": True,
        **fields,
    }


def _ranges(rules: list[dict[str, Any]]) -> dict[str, list[dict[str, int]]]:
    """Each weekday's working minutes, overlapping blocks of any place joined."""
    week = painted_week([AvailabilityRule.from_dict(rule) for rule in rules])
    out: dict[str, list[dict[str, int]]] = {}
    for day in range(7):
        joined: list[dict[str, int]] = []
        for block in sorted(
            (b for b in week.blocks if b.day_of_week == day), key=lambda b: minutes(b.start)
        ):
            start, end = minutes(block.start), minutes(block.end)
            if joined and start <= joined[-1]["endMin"]:
                joined[-1]["endMin"] = max(joined[-1]["endMin"], end)
            else:
                joined.append({"startMin": start, "endMin": end})
        out[str(day)] = joined
    return out


def cases() -> list[dict[str, Any]]:
    result = []
    for name, fields in CASES.items():
        rules = [_rule(index, rule) for index, rule in enumerate(fields)]
        result.append({"name": name, "rules": rules, "ranges": _ranges(rules)})
    return result


def render() -> str:
    return json.dumps(cases(), indent=2, sort_keys=True) + "\n"


def main() -> None:
    CASES_PATH.write_text(render())
    print(f"Wrote {CASES_PATH}")


if __name__ == "__main__":
    main()
