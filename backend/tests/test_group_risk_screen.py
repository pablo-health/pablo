# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The risk screen on a group member's lines: what keeps a note from being drafted."""

from __future__ import annotations

import pytest
from app.groups.notes import is_risky


@pytest.mark.parametrize(
    "line",
    [
        "Disclosed suicidal thoughts last week",
        "cutting herself again",
        "has been cutting",
        "passive SI, no plan",
        "reported SI this week",
        "denies HI",
        "said she would be better off dead",
        "spoke about hurting his partner",
        "thoughts of hurting them",
        "took too many pills on Saturday",
        "not wanting to be here anymore",
        "doesn't want to wake up",
        "wants to unalive",
        "wants to kill himself",
        "reviewed the safety plan",
        "talked about wanting to die",
        "said he might end it all",
    ],
)
def test_risk_wording_is_flagged(line: str) -> None:
    assert is_risky(line)


@pytest.mark.parametrize(
    "line",
    [
        "Shared a coping skill with the group",
        "said hi to everyone and sat down",
        "felt hurt by her father's comment",
        "is cutting back on caffeine",
        "practised box breathing; plans to keep a sleep log",
    ],
)
def test_ordinary_lines_pass(line: str) -> None:
    assert not is_risky(line)
