# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which practices the log review reads, and the window it reads for each.

A practice's daily review starts where its last one ended; its monthly review
is the previous calendar month in ``REVIEW_TIMEZONE``. Where each kind of
review last ended is kept in ``platform.system_config``.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta, tzinfo
from typing import NamedTuple
from zoneinfo import ZoneInfo

# A daily review reaches back at most this far, so a long outage cannot hand
# one run a month of rows; the report names the time it left out.
DAILY_CATCH_UP = timedelta(hours=72)


def practice_schemas_for_review() -> tuple[list[str], list[str]]:
    """``(ready, not_ready)`` practice schemas, synthetic practices left out.

    Ready means a live registry row whose provisioning finished. Any other
    ``practice_*`` schema (no row, deleted, half provisioned) is listed so the
    run can name it; it may have no tables to review.
    """
    from sqlalchemy import text  # noqa: PLC0415

    from ..db import get_engine  # noqa: PLC0415
    from ..db.platform_models import SCHEMA_READY  # noqa: PLC0415

    with get_engine().connect() as conn:
        rows = conn.execute(
            text(
                r"SELECT s.schema_name,"
                r"  p.provisioning_status = :ready AND p.deleted_at IS NULL"
                r" FROM information_schema.schemata s"
                r" LEFT JOIN platform.practices p ON p.schema_name = s.schema_name"
                r" WHERE s.schema_name LIKE 'practice\_%' ESCAPE '\'"
                r"   AND p.is_pentest IS NOT TRUE"
                r" ORDER BY s.schema_name"
            ),
            {"ready": SCHEMA_READY},
        ).fetchall()
    return [r[0] for r in rows if r[1]], [r[0] for r in rows if not r[1]]


class ReviewWindow(NamedTuple):
    start: datetime
    end: datetime
    # Set when a daily review had to start later than the last one ended.
    uncovered_from: datetime | None = None

    def uncovered_note(self) -> str:
        """The report's line for time between the last review's end and this start."""
        if self.uncovered_from is None:
            return ""
        return (
            f"\nNot covered by a daily review: {self.uncovered_from:%Y-%m-%d %H:%M} to"
            f" {self.start:%Y-%m-%d %H:%M} UTC. The last daily review ended more than"
            f" {DAILY_CATCH_UP.total_seconds() / 3600:g} hours before this one.\n"
        )


def window_for(review_mode: str, schema: str, now: datetime) -> ReviewWindow | None:
    """The window this run reviews for ``schema``; None when already reviewed."""
    last = reviewed_until(review_mode, schema)
    if review_mode == "monthly":
        start, end = monthly_window(now, review_timezone())
        return None if last is not None and last >= end else ReviewWindow(start, end)
    return daily_window(last, now)


def daily_window(last: datetime | None, now: datetime) -> ReviewWindow:
    """From where the last daily review ended, at most ``DAILY_CATCH_UP`` back."""
    if last is None:
        return ReviewWindow(now - timedelta(hours=24), now)
    earliest = now - DAILY_CATCH_UP
    if last < earliest:
        return ReviewWindow(earliest, now, uncovered_from=last)
    return ReviewWindow(min(last, now), now)


def monthly_window(now: datetime, zone: tzinfo) -> tuple[datetime, datetime]:
    """The calendar month before ``now``'s, first to first at midnight in ``zone``."""
    end = now.astimezone(zone).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    start = (end - timedelta(days=1)).replace(day=1)
    return start.astimezone(UTC), end.astimezone(UTC)


def review_timezone() -> tzinfo:
    return ZoneInfo(os.environ.get("REVIEW_TIMEZONE") or "UTC")


def watermark_key(review_mode: str, schema: str) -> str:
    return f"hipaa_log_review.{review_mode}.{schema}"


def reviewed_until(review_mode: str, schema: str) -> datetime | None:
    """Where the last review of this kind for ``schema`` ended, if one was recorded."""
    from sqlalchemy import text  # noqa: PLC0415

    from ..db import get_engine  # noqa: PLC0415

    with get_engine().connect() as conn:
        value = conn.execute(
            text("SELECT value FROM platform.system_config WHERE key = :key"),
            {"key": watermark_key(review_mode, schema)},
        ).scalar()
    return datetime.fromisoformat(value) if value else None


def mark_reviewed(review_mode: str, schema: str, until: datetime) -> None:
    from sqlalchemy import text  # noqa: PLC0415

    from ..db import get_engine  # noqa: PLC0415

    with get_engine().begin() as conn:
        conn.execute(
            text(
                "INSERT INTO platform.system_config (key, value, description, updated_at)"
                " VALUES (:key, :value, 'End of the last audit log review', now())"
                " ON CONFLICT (key) DO UPDATE"
                " SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at"
            ),
            {"key": watermark_key(review_mode, schema), "value": until.isoformat()},
        )
