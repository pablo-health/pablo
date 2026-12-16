# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Draft the Good Faith Estimates the intake packet did not deliver in time.

Once a day, for every active practice and each of its clinicians in their own tenant
session: a self-pay client's booking with no estimate covering it gets a draft on the start
of its due-by day (or at once when the practice has no fee for the service), and an issued
estimate the schedule or fee has moved away from, or whose period is ending, gets a
re-issue draft. The clinician's Inbox lists both. Safe to run twice; see
:func:`app.claims.good_faith_estimate_records.draft_due_estimates` and
:func:`app.claims.good_faith_estimate_upkeep.reconcile_all`.

Invoked from repo ``backend/``::

    python -m app.jobs.good_faith_estimate_drafts [--max-tenants N]
"""

from __future__ import annotations

import argparse
import logging
import sys
from typing import TYPE_CHECKING

from ..claims.fanout import practice_user_ids
from ..claims.good_faith_estimate_records import draft_due_estimates
from ..claims.good_faith_estimate_upkeep import reconcile_all
from ..db import get_engine
from ..db.migrate_tenants import list_active_practice_registry
from ..db.tenant_session import tenant_db_session
from ..logging_config import configure_job_logging
from ..repositories.postgres.user import PostgresUserRepository
from ..routes.claims import _practice_timezone
from ..utcnow import utc_now

if TYPE_CHECKING:
    from datetime import datetime

logger = logging.getLogger(__name__)

DEFAULT_MAX_TENANTS = 500


def draft_for_clinician(schema: str, user_id: str, now: datetime) -> int:
    """One clinician's sweep in their own session; returns how many drafts it made."""
    with tenant_db_session(schema, user_id) as session:
        users = PostgresUserRepository(session)
        # Re-issues first: one the sweep would also draft for a re-booking then holds it.
        created = reconcile_all(session, now=now, tz=_practice_timezone(users, user_id))
        created += draft_due_estimates(
            session, now=now, tz_for=lambda uid: _practice_timezone(users, uid)
        )
        session.commit()
    return len(created)


def run(argv: list[str] | None = None) -> int:
    configure_job_logging()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-tenants", type=int, default=DEFAULT_MAX_TENANTS)
    args = parser.parse_args(argv)
    now = utc_now()
    drafted = 0
    for schema, practice_id in list_active_practice_registry(get_engine())[: args.max_tenants]:
        for user_id in practice_user_ids(practice_id):
            try:
                drafted += draft_for_clinician(schema, user_id, now)
            except Exception:  # one clinician's failure must not stop the next
                logger.exception(
                    "good_faith_estimate_drafts_failed schema=%s user_id=%s", schema, user_id
                )
    logger.info("good_faith_estimate_drafts_done drafted=%s", drafted)
    return 0


if __name__ == "__main__":
    sys.exit(run())
