# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The rule sets the painted-week fold is proven against.

Three sources: the rows captured from real practices
(``fixtures/captured_availability_rules.json``), the rule sets the hours parser
is graded to emit (``evals/availability_parse``), and the cases the calendar is
pinned to (``scripts/regen_painted_week_cases.py``).
"""

from __future__ import annotations

import json
from pathlib import Path

from app.scheduling_engine.models.availability import AvailabilityRule
from evals.availability_parse.cases import all_cases
from scripts.regen_painted_week_cases import cases as calendar_cases

CAPTURED = Path(__file__).parent / "fixtures" / "captured_availability_rules.json"


def _parser_sets() -> dict[str, list[AvailabilityRule]]:
    sets = {}
    for case in all_cases():
        if not case.expected:
            continue
        sets[f"parser: {case.name}"] = [
            AvailabilityRule(
                id=f"{case.name}-{index}",
                user_id="clinician-1",
                rule_type=rule.rule_type,
                enforcement=rule.enforcement,
                params=dict(rule.params),
                appointment_type_id=rule.appointment_type_id,
                allow_other_types=rule.allow_other_types,
            )
            for index, rule in enumerate(case.expected)
        ]
    return sets


def rule_sets() -> dict[str, list[AvailabilityRule]]:
    """Every rule set, by a name that says where it came from."""
    captured = json.loads(CAPTURED.read_text())
    sets = {
        f"captured: {entry['name']}": [AvailabilityRule.from_dict(r) for r in entry["rules"]]
        for entry in captured["sets"]
    }
    sets.update(_parser_sets())
    for case in calendar_cases():
        sets[f"calendar: {case['name']}"] = [AvailabilityRule.from_dict(r) for r in case["rules"]]
    return sets
