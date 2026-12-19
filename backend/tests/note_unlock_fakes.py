# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A practice roster for the unlock rule, with no database behind it."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class FakePracticeRoster:
    """``owner`` owns the practice; the accounts in ``departed`` have left it."""

    owner: str | None = None
    departed: set[str] = field(default_factory=set)

    def owner_id(self) -> str | None:
        return self.owner

    def has_left(self, user_id: str) -> bool:
        return user_id in self.departed
