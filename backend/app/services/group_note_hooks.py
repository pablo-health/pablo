# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Deployment-configurable drafting of a group member's note from the leader's lines.

The same seam as :mod:`app.services.refill_request_hooks`: a deployment may
register one drafter at startup; **the default is none**, and then the
leader's lines are the note fields as written. A drafter may also return
``None`` for a member, with the same result.

What a drafter is handed is the privacy rule, so it is the whole contract:
the shared summary, that one member's lines and the leader's name. Never the
member's identity, another member's lines or the roster, so a drafter has
nothing about anyone else to put in the note. The name check runs on whatever
it returns. A raising drafter never fails the save: the lines are kept as
written, and only the drafter's type is logged.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MemberLines:
    """One member's part of a group note: Took part, Response, Plan."""

    participation: str
    response: str
    plan: str


@dataclass(frozen=True)
class GroupSummary:
    topics: str
    exercises: str
    plan: str


@dataclass(frozen=True)
class MemberDraftRequest:
    """Everything a drafter may see for one member's note.

    ``practice_schema`` lets a deployment decide per practice whether to draft.
    """

    practice_schema: str
    summary: GroupSummary
    lines: MemberLines
    leader_name: str


@runtime_checkable
class GroupNoteDrafter(Protocol):
    def __call__(self, request: MemberDraftRequest) -> MemberLines | None:
        """The member's note fields, or None to keep the leader's lines as written."""


class GroupNoteDrafterRegistry:
    def __init__(self) -> None:
        self._drafter: GroupNoteDrafter | None = None

    def register(self, drafter: GroupNoteDrafter) -> None:
        self._drafter = drafter

    def clear(self) -> None:
        """Back to no drafter. For test isolation."""
        self._drafter = None

    @property
    def drafter(self) -> GroupNoteDrafter | None:
        return self._drafter


_registry = GroupNoteDrafterRegistry()


def get_group_note_drafter_registry() -> GroupNoteDrafterRegistry:
    """The process-wide registry. A startup handle."""
    return _registry


def draft_member_note(request: MemberDraftRequest) -> MemberLines | None:
    """The registered drafter's fields for one member; None when there is none or it failed."""
    drafter = _registry.drafter
    if drafter is None:
        return None
    try:
        return drafter(request)
    except Exception:
        # Type name only (guardrail #5): the request is clinical text.
        logger.warning("group note drafter failed: drafter=%s", type(drafter).__name__)
        return None
