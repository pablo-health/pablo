# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Delete the merge ledger's old values once a merge can no longer be undone.

Once a day, per practice, as its owner: the moved rows' old values of every
merge whose undo has closed (30 days passed, a claim went out, or it was undone)
are deleted; the merge row itself stays. Safe to run twice.

Invoked from repo ``backend/``::

    python -m app.jobs.client_merge_prune [--max-tenants N]
"""

from __future__ import annotations

import argparse
import logging
import sys

from sqlalchemy import select

from ..db import get_engine
from ..db.migrate_tenants import list_active_practice_registry
from ..db.platform_models import PracticeRow
from ..db.tenant_session import tenant_db_session
from ..logging_config import configure_job_logging
from ..patients.merge_undo import prune_closed_moves

logger = logging.getLogger(__name__)

DEFAULT_MAX_TENANTS = 500


def prune_practice(schema: str, owner_id: str) -> int:
    with tenant_db_session(schema, owner_id) as session:
        pruned = prune_closed_moves(session)
        session.commit()
    return pruned


def run(argv: list[str] | None = None) -> int:
    configure_job_logging()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-tenants", type=int, default=DEFAULT_MAX_TENANTS)
    args = parser.parse_args(argv)
    engine = get_engine()
    pruned = 0
    for schema, practice_id in list_active_practice_registry(engine)[: args.max_tenants]:
        with engine.connect() as conn:
            owner = conn.execute(
                select(PracticeRow.owner_user_id).where(PracticeRow.id == practice_id)
            ).scalar_one_or_none()
        if owner is None:
            continue
        try:
            pruned += prune_practice(schema, str(owner))
        except Exception:  # one practice's failure must not stop the next
            logger.exception("client_merge_prune_failed schema=%s", schema)
    logger.info("client_merge_prune_done pruned=%s", pruned)
    return 0


if __name__ == "__main__":
    sys.exit(run())
