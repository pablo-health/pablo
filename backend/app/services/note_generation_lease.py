# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which delivery of a generate-soap job may draft a session's note.

A queue can deliver the job more than once: a retry, or a redelivery after
its dispatch deadline while the first attempt still runs. So an attempt drafts
only once it holds the session. It stamps ``processing_started_at`` in one
conditional write, and that hold lasts the dispatch deadline plus a margin. A
transient failure releases it.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from ..models import SessionStatus
from ..settings import get_settings

if TYPE_CHECKING:
    from datetime import datetime

    from ..models import TherapySession
    from ..repositories import TherapySessionRepository

#: How long past the queue's dispatch deadline a drafting attempt's hold on its
#: session lasts, so a delivery that arrives as the deadline passes still waits.
LEASE_MARGIN_SECONDS = 60

#: How recent a stamp no later than the session's last write must be to read
#: as the one older releases wrote when they queued the job. Their first
#: delivery follows the queueing within seconds. A drafting attempt's own
#: stamp is never that recent by the time a redelivery reaches it (the request
#: timeout comes first), so an edit made while the note drafts cannot free it.
QUEUE_STAMP_WINDOW_SECONDS = 120


class NoteGenerationLeasedError(Exception):
    """Another attempt is drafting this session's note; check back later."""

    def __init__(self, held_until: datetime) -> None:
        self.held_until = held_until
        super().__init__(held_until.isoformat())


class NoteGenerationSettledError(Exception):
    """The session is no longer ``PROCESSING``: an earlier attempt settled it."""

    def __init__(self, status: str) -> None:
        self.status = status
        super().__init__(status)


def hold_seconds() -> int:
    """How long one drafting attempt holds its session."""
    return get_settings().soap_generation_dispatch_deadline_seconds + LEASE_MARGIN_SECONDS


def take_generation_lease(
    session_repo: TherapySessionRepository, session: TherapySession, now: datetime
) -> None:
    """Hold ``session`` for this attempt, or say why it can't be held.

    Raises:
        NoteGenerationSettledError: The session is no longer ``PROCESSING``.
        NoteGenerationLeasedError: Another attempt holds it, until ``held_until``.
    """
    if session.status != SessionStatus.PROCESSING:
        raise NoteGenerationSettledError(session.status)
    hold = timedelta(seconds=hold_seconds())
    if not session_repo.take_generation_lease(
        session.id,
        now=now,
        stale_before=now - hold,
        queued_after=now - timedelta(seconds=QUEUE_STAMP_WINDOW_SECONDS),
    ):
        raise NoteGenerationLeasedError((session.processing_started_at or now) + hold)
    session.processing_started_at = now
