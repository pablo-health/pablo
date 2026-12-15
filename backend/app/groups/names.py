# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Finding a group member's name in text, with no model: whole words, any case, any script.

The shared summary is checked against every member and each member's note
against the others, so no one's note names who else was in the room.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable

REPLACEMENT = "a group member"
_REPEATED = re.compile(rf"{re.escape(REPLACEMENT)}(?:\s+{re.escape(REPLACEMENT)})+", re.IGNORECASE)


@dataclass(frozen=True)
class Person:
    patient_id: str
    first: str
    last: str
    preferred: str | None = None

    def names(self) -> list[str]:
        """First, last and preferred name, each once, blanks dropped."""
        found: dict[str, str] = {}
        for name in (self.first, self.last, self.preferred):
            cleaned = " ".join((name or "").split())
            if cleaned:
                found.setdefault(cleaned.casefold(), cleaned)
        return list(found.values())


@dataclass(frozen=True)
class NameHit:
    """A name found in the text, as the person's record spells it."""

    name: str
    patient_id: str


def _pattern(name: str) -> re.Pattern[str]:
    # \w is Unicode in a str pattern, so "Zoë" does not match inside "Zoëlle".
    words = r"\s+".join(re.escape(word) for word in name.split())
    return re.compile(rf"(?<!\w){words}(?!\w)", re.IGNORECASE)


def name_hits(
    text: str, people: Iterable[Person], *, different_person: Collection[str] = ()
) -> list[NameHit]:
    """Each name of *people* found in *text*, in the order it first appears.

    A name in *different_person* was confirmed as someone else and is not a hit.
    """
    cleared = {name.casefold() for name in different_person}
    # A name already replaced is not found again in the replacement ("Member" in it).
    text = re.sub(re.escape(REPLACEMENT), " ", text, flags=re.IGNORECASE)
    found: list[tuple[int, NameHit]] = []
    for person in people:
        for name in person.names():
            if name.casefold() in cleared:
                continue
            match = _pattern(name).search(text)
            if match is not None:
                found.append((match.start(), NameHit(name, person.patient_id)))
    return [hit for _, hit in sorted(found, key=lambda pair: pair[0])]


def replace_name(text: str, name: str) -> str:
    """*text* with every whole-word *name* replaced by "a group member".

    A first and last name replaced one after the other read as one replacement.
    """
    replaced = _pattern(name).sub(REPLACEMENT, text)
    return _REPEATED.sub(REPLACEMENT, replaced)
