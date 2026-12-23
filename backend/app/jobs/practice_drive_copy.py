# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Copy every practice with a connected Google Drive into it: the weekly Drive copy.

A deployment schedules it weekly. Invoked from repo ``backend/``::

    python -m app.jobs.practice_drive_copy

Exits 1 when any practice's copy failed, so the scheduler shows it.
"""

from __future__ import annotations

import logging
import sys

from ..db import get_engine
from ..db.migrate_tenants import list_active_practice_registry
from ..drive_copy.run import run_drive_copy
from ..logging_config import configure_job_logging
from ..routes.drive_copy import get_drive_client
from ..services.email_sender import email_sender_from_settings
from ..settings import get_settings

logger = logging.getLogger(__name__)


def run() -> int:
    configure_job_logging()
    client = get_drive_client()
    if client is None:
        if get_settings().google_drive_client_id:
            logger.warning("drive_copy_skipped reason=no_usable_encryption_key")
        else:
            logger.info("drive_copy_not_configured")
        return 0
    sender = email_sender_from_settings(get_settings())
    counts = {"copied": 0, "skipped": 0, "failed": 0}
    for schema, practice_id in list_active_practice_registry(get_engine()):
        try:
            outcome = run_drive_copy(schema, practice_id, client=client, email_sender=sender)
        except Exception as exc:
            logger.warning("drive_copy_practice_crashed error=%s", type(exc).__name__)
            counts["failed"] += 1
            continue
        counts[outcome.status] += 1
    logger.info(
        "drive_copy_done copied=%d skipped=%d failed=%d",
        counts["copied"],
        counts["skipped"],
        counts["failed"],
    )
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    sys.exit(run())
