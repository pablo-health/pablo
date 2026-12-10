# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""When a group meets: its weekly meetings as UTC instants, held at one local time across DST."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import NamedTuple

from ..scheduling_engine.models.appointment import RecurrenceFrequency
from ..scheduling_engine.services.local_day import wall_instant
from ..scheduling_engine.services.recurrence import RecurrenceGenerator


class Weekly(NamedTuple):
    """The recurrence columns of a ``groups`` row."""

    weekday: int
    start_time: time
    duration_minutes: int
    starts_on: date
    ends_on: date | None


class Meeting(NamedTuple):
    start_at: datetime
    end_at: datetime


def first_meeting_day(starts_on: date, weekday: int) -> date:
    return starts_on + timedelta(days=(weekday - starts_on.weekday()) % 7)


def meetings(group: Weekly, zone: tzinfo, start: datetime, end: datetime) -> list[Meeting]:
    """Each meeting overlapping ``[start, end)``, oldest first."""
    first_day = first_meeting_day(group.starts_on, group.weekday)
    last_day = (end.astimezone(zone) + timedelta(days=1)).date()
    if group.ends_on is not None:
        last_day = min(last_day, group.ends_on)
    if last_day < first_day:
        return []
    first = wall_instant(datetime.combine(first_day, group.start_time), zone)
    starts = RecurrenceGenerator.generate(
        first, RecurrenceFrequency.WEEKLY, str(zone), end_date=last_day
    )
    length = timedelta(minutes=group.duration_minutes)
    found = []
    for naive in starts:
        start_at = naive.replace(tzinfo=UTC)
        if start_at < end and start_at + length > start:
            found.append(Meeting(start_at, start_at + length))
    return found
