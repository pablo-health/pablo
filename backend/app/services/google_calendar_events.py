# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What one Google Calendar event says, read from its JSON alone.

Its times, whether Pablo wrote it, and whether the calendar's owner made or
accepted it. No API calls here; ``google_calendar_service`` does the reading.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

# The private property every event Pablo writes carries, naming the
# appointment behind it.
PABLO_APPOINTMENT_KEY = "pablo_appointment_id"


def parse_event_time(slot: dict[str, Any]) -> datetime | None:
    """A Google event boundary as an instant; None for an all-day date."""
    raw = slot.get("dateTime")
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def event_to_change(event: dict[str, Any]) -> dict[str, Any]:
    """Map a Google event to the change dict the sync scheduler consumes."""
    return {
        "google_event_id": event.get("id"),
        "summary": event.get("summary", ""),
        "start": event.get("start", {}),
        "end": event.get("end", {}),
        "status": event.get("status", ""),
    }


def _owners_answer(event: Mapping[str, Any]) -> str | None:
    """How the calendar's owner answered the event, when invited to it."""
    return next(
        (a.get("responseStatus") for a in event.get("attendees") or [] if a.get("self")), None
    )


def _unaccepted_invitation(event: Mapping[str, Any]) -> bool:
    """Whether someone else organized this event and the owner hasn't said yes.

    Anyone can put an invitation on a calendar, so it is never booked from.
    """
    if (event.get("organizer") or {}).get("self"):
        return False
    answer = _owners_answer(event)
    # No organizer and no answer on record: nothing says anyone else made it.
    return answer != "accepted" and ("organizer" in event or answer is not None)


def _pablo_appointment_id(event: Mapping[str, Any]) -> str | None:
    private = (event.get("extendedProperties") or {}).get("private") or {}
    value = private.get(PABLO_APPOINTMENT_KEY)
    return str(value) if value else None


def main_calendar_change(
    event: dict[str, Any], *, ours: Callable[[str], bool] | None = None
) -> dict[str, Any] | None:
    """A change on the clinician's own calendar, for following outside sessions.

    None for an event Pablo wrote itself (followed as Pablo's own) and for an
    all-day event, which is never a session. A declined event reads as gone:
    the clinician is not going. A deletion carries no times or properties, so
    it passes as a deletion and whoever holds its id decides what it was.
    An invitation the clinician hasn't accepted is marked, and never booked.

    ``ours`` decides whether an event Pablo wrote is this practice's. Given
    when the calendar read is one another Pablo setup writes to: its events
    carry Pablo's property too, but name appointments this practice doesn't
    have, so they are outside sessions here. Without it, every event Pablo
    wrote is left out.
    """
    written_for = _pablo_appointment_id(event)
    if written_for is not None and (ours is None or ours(written_for)):
        return None
    change = event_to_change(event)
    change["series_id"] = event.get("recurringEventId")
    change["unaccepted_invitation"] = _unaccepted_invitation(event)
    if change["status"] == "cancelled":
        return change
    if _owners_answer(event) == "declined":
        change["status"] = "cancelled"
        return change
    if parse_event_time(change["start"]) is None or parse_event_time(change["end"]) is None:
        return None
    return change
