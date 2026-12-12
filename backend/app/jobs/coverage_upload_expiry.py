# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Daily: delete the coverage CSV uploads past their keep-until date.

Walks every active practice in its own session. A file already gone from
storage is a success (deletes are idempotent), and a row a re-import holds is
skipped until the next run. A practice whose storage call fails is logged and
rolled back, so its rows are tried again next run; the run then exits 1.

Invoked from repo ``backend/``::

    python -m app.jobs.coverage_upload_expiry
    python -m app.jobs.coverage_upload_expiry --max-per-tenant 500

Exit codes:
    * 0 — success, or the deployment keeps no uploads
    * 1 — at least one practice failed
"""

from __future__ import annotations

import argparse
import logging
import sys

from ..db import _validate_schema_name, create_standalone_session, get_engine
from ..db.migrate_tenants import list_active_practice_registry
from ..logging_config import configure_job_logging
from ..services.coverage_uploads import expire_uploads
from ..services.file_storage import FileStorageProvider, file_storage_from_settings
from ..settings import get_settings
from ..utcnow import utc_now

logger = logging.getLogger(__name__)

DEFAULT_MAX_PER_TENANT = 1000


def expire_tenant(schema: str, storage: FileStorageProvider, bucket: str, *, limit: int) -> int:
    """Expire one practice's uploads in its own session; returns how many it deleted."""
    _validate_schema_name(schema)
    session = create_standalone_session(schema)
    try:
        deleted = expire_uploads(session, storage, bucket, utc_now(), limit)
        session.commit()
        return deleted
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def run(argv: list[str] | None = None) -> int:
    configure_job_logging()
    args = _parse_argv(argv)
    settings = get_settings()
    bucket = settings.patient_documents_gcs_bucket
    if not bucket:
        logger.info("coverage_upload_expiry_skipped reason=no_documents_bucket")
        return 0
    storage = file_storage_from_settings(settings)

    deleted = 0
    failed = 0
    for schema, _practice_id in list_active_practice_registry(get_engine()):
        try:
            deleted += expire_tenant(schema, storage, bucket, limit=args.max_per_tenant)
        except Exception as exc:
            failed += 1
            logger.warning(
                "coverage_upload_expiry_tenant_failed schema=%s error=%s",
                schema,
                type(exc).__name__,
            )
    logger.info("coverage_upload_expiry_done deleted=%s tenants_failed=%s", deleted, failed)
    return 1 if failed else 0


def _parse_argv(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--max-per-tenant",
        type=int,
        default=DEFAULT_MAX_PER_TENANT,
        help=f"Most files deleted per practice in one run (default {DEFAULT_MAX_PER_TENANT}).",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(run())
