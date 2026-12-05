# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Neutral speaker labels for a recording that is not a clinical session.

A recording is transcribed with clinical channel labels ("Therapist",
"Client", "Client A"). For a note type with ``neutral_speakers`` they read
"Speaker 1", "Speaker 2"... in order of first appearance; any other label,
such as a name from an uploaded transcript, is kept. Stored transcripts are
never rewritten: relabel what is shown or sent, never what is saved.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from re import Match

# A role label at the start of a line, after an optional "[MM:SS]" stamp.
_ROLE_LABEL = re.compile(
    r"^(?P<lead>[ \t]*(?:\[[\d:.]+\][ \t]*)?)(?P<label>(?:Therapist|Client)(?: [A-Z0-9]{1,3})?):",
    re.MULTILINE,
)


def neutral_speakers(content: str) -> str:
    """``content`` with each clinical role label replaced by "Speaker N"."""
    numbers: dict[str, str] = {}

    def relabel(match: Match[str]) -> str:
        label = numbers.setdefault(match["label"], f"Speaker {len(numbers) + 1}")
        return f"{match['lead']}{label}:"

    return _ROLE_LABEL.sub(relabel, content)
