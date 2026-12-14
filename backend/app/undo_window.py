# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The soft-delete undo window for sessions, and the listing switch.

A deleted session, and the held client of a lapsed booking, can be restored
for 30 days. An archived patient has no window: it can be reactivated until
the hard-purge cron removes it. Kept here rather than in settings so the
window cannot be widened via env vars.
"""

from enum import StrEnum
from typing import Final

#: Days a soft-deleted session stays restorable.
UNDO_WINDOW_DAYS: Final = 30


class IncludeDeletedMode(StrEnum):
    """Soft-delete visibility for a listing route.

    Default behavior (``include_deleted`` omitted) lists only live rows —
    soft-deleted rows are hidden by the repository's ``deleted_at IS NULL``
    filter (THERAPY-nyb).

    ``recent`` switches the listing to soft-deleted rows: for sessions those
    inside ``UNDO_WINDOW_DAYS``, for patients every archived one.
    """

    RECENT = "recent"
