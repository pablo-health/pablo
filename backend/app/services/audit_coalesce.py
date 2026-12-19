# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which audit reads collapse to one row per window, and for how long.

The gate itself lives in :class:`~app.services.audit_service.AuditService`;
this module holds the tables it reads, so a deployment can register its own.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..models.audit import AuditAction

# Read-access actions eligible for coalescing. Repeated reads of the SAME
# record by the SAME user within the configured window collapse to a single
# audit row. The *_RESTRICTED document variants are deliberately excluded —
# psychotherapy-notes / therapist-private access keeps full per-read fidelity.
_COALESCED_READ_ACTIONS: frozenset[AuditAction] = frozenset(
    {
        AuditAction.PATIENT_VIEWED,
        AuditAction.SESSION_VIEWED,
        AuditAction.CHAT_CONVERSATION_VIEWED,
        AuditAction.CHAT_CONVERSATION_LIST_VIEWED,
        AuditAction.PATIENT_DOCUMENT_VIEWED,
        # The intake card sits on the chart, so this read fires on every
        # visit to the page and refetches with it. Coalescing keeps one row
        # per clinician per patient per window, which is the granularity the
        # disclosure has anyway: the whole submission list, at once.
        AuditAction.PATIENT_INTAKE_SUBMISSION_VIEWED,
        # The artifacts section of the same card, for the same reason: it
        # fires on every visit to the chart and refetches with it, and the
        # disclosure is the whole form's files at once.
        AuditAction.PATIENT_INTAKE_ARTIFACTS_VIEWED,
        # The calendar list audits one of these per appointment it returns
        # (the payload carries the patient's display name), and refetches on
        # every mutation — without coalescing a single busy calendar session
        # would write the same rows dozens of times.
        AuditAction.APPOINTMENT_VIEWED,
        # The practice's Messages page and its nav badge refetch every minute
        # while open, and the thread list audits one of these per patient it
        # shows (the ungrouped view, one per thread). Without coalescing an
        # open tab would record the same disclosure sixty times an hour —
        # reads nobody made. Opening one thread is recorded the same way.
        AuditAction.PATIENT_MESSAGE_THREAD_VIEWED,
        AuditAction.PATIENT_MESSAGE_UNREAD_COUNTED,
        # The Inbox and its badge poll every minute while open, for the same
        # reason and with the same answer as the Messages rows above.
        AuditAction.INBOX_VIEWED,
        AuditAction.INBOX_COUNTED,
        # Cards on the chart that read on every open and refetch with it.
        # The recording refusal shares the AI-consent action but records a
        # decision, so it is written with coalesce=False.
        AuditAction.WAITLIST_VIEWED,
        AuditAction.PATIENT_AI_CONSENT_VIEWED,
        AuditAction.PATIENT_CHARGES_VIEWED,
    }
)
_COALESCED_READ_ACTION_VALUES: frozenset[str] = frozenset(a.value for a in _COALESCED_READ_ACTIONS)

# A per-day key is dated, so it only has to outlive its own day.
_CALENDAR_DAY_KEY_TTL_SECONDS = 2 * 24 * 60 * 60


@dataclass(frozen=True)
class CoalesceWindow:
    """How long repeat reads of one record by one user collapse to one audit row.

    Exactly one of the two: ``seconds`` is a fixed window from the first read
    (the same rule as ``audit_read_coalesce_seconds``); ``calendar_day`` is
    one row per record per user per UTC day, whatever the time of the read.
    """

    seconds: int = 0
    calendar_day: bool = False

    def __post_init__(self) -> None:
        if (self.seconds > 0) == self.calendar_day:
            msg = "CoalesceWindow needs exactly one of seconds > 0 or calendar_day"
            raise ValueError(msg)


# Read actions registered with their own window (``register_coalesced_read``).
# Independent of ``audit_read_coalesce_seconds``: registering one action never
# changes how any other action is recorded.
_REGISTERED_WINDOWS: dict[str, CoalesceWindow] = {}


def register_coalesced_read(action: AuditAction | str, window: CoalesceWindow) -> None:
    """Coalesce repeat reads recorded as ``action`` within ``window``.

    For a read that discloses identifiers or short facts, not record content,
    and repeats on every page load: a screen listing who needs attention
    today, say, which would otherwise record the same disclosure each time it
    refreshes. Never register an action that discloses record content; those
    keep one row per read. Applies only where Redis is configured, and fails
    open like the built-in gate: a Redis problem writes every row.
    """
    value = _action_value(action)
    if value in _COALESCED_READ_ACTION_VALUES:
        msg = f"{value} is already coalesced by audit_read_coalesce_seconds"
        raise ValueError(msg)
    _REGISTERED_WINDOWS[value] = window


def _action_value(action: AuditAction | str) -> str:
    """The stored string for an action.

    Typed to accept a plain string as well as the enum: a deployment can
    define its own action codes in its own enum, and the column is free
    text of bounded width, so the door is deliberately open. Passing the
    enum stays the ordinary case.
    """
    return action.value if isinstance(action, AuditAction) else str(action)
