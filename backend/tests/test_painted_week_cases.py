# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The calendar's schedule is pinned to the same week Settings folds.

``frontend/src/types/paintedWeekCases.json`` holds rule sets and the working
minutes ``painted_week`` folds them to; the calendar's ``schedule.ts`` is
tested against the same file.
"""

from __future__ import annotations

import json

from scripts.regen_painted_week_cases import CASES_PATH, render


def test_the_committed_cases_match_the_fold() -> None:
    """Regenerate with: poetry run python backend/scripts/regen_painted_week_cases.py"""
    assert CASES_PATH.read_text() == render()


def test_the_cases_cover_what_the_calendar_must_agree_on() -> None:
    names = {case["name"] for case in json.loads(CASES_PATH.read_text())}
    assert {
        "one range a day",
        "a split day",
        "a lunch block",
        "a blocked weekday",
        "overlapping hours rules",
        "a type-scoped window",
        "two places in one day",
    } <= names
