# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Settle card charges left ``pending`` because no outcome ever came back.

Fans out over every active practice and runs
:func:`app.payments.sweep.sweep_practice_charges` with the practice's own
payment credentials. A deployment schedules this, hourly is a good cadence.

``patient_charges`` is row-secured on patient access, so under the ordinary
application role this job sees no rows and does nothing. Run it under a
database role that bypasses row security, as a deployment's other maintenance
jobs are.

Invoked from repo ``backend/``::

    python -m app.jobs.patient_charge_reconcile --dry-run
    python -m app.jobs.patient_charge_reconcile --grace-seconds 900

Exit codes:
    * 0 — the run finished; per-row and per-practice failures are counted
    * 1 — the practice registry could not be read
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import timedelta

from ..db import get_engine
from ..db.migrate_tenants import list_active_practice_registry
from ..logging_config import configure_job_logging
from ..payments.provider import get_payment_credential_provider
from ..payments.sweep import (
    DEFAULT_GRACE_SECONDS,
    DEFAULT_STUCK_AFTER_SECONDS,
    MIN_GRACE_SECONDS,
    ChargeSweepSummary,
    sweep_practice_charges,
)
from .audit_retention_cron import _parse_as_of

logger = logging.getLogger(__name__)


def _grace_seconds(raw: str) -> int:
    value = int(raw)
    if value < MIN_GRACE_SECONDS:
        raise argparse.ArgumentTypeError(
            f"must be at least {MIN_GRACE_SECONDS}, or the sweep can race a charge in flight"
        )
    return value


def _positive_seconds(raw: str) -> int:
    value = int(raw)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return value


def build_parser() -> argparse.ArgumentParser:
    """The job's flags, shared by any deployment wrapper that runs the same sweep."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--dry-run", action="store_true", help="read and log; write nothing")
    parser.add_argument("--as-of", default=None, help="ISO-8601 'now' (UTC)")
    parser.add_argument("--grace-seconds", type=_grace_seconds, default=DEFAULT_GRACE_SECONDS)
    parser.add_argument(
        "--stuck-after-seconds", type=_positive_seconds, default=DEFAULT_STUCK_AFTER_SECONDS
    )
    return parser


def log_summary(summary: ChargeSweepSummary, **extra: object) -> None:
    """The run's one summary line: counts only."""
    counts = " ".join(f"{name}={value}" for name, value in extra.items())
    logger.info(
        "patient_charge_reconcile_done %s checked=%d corrected=%d still_pending=%d stale=%d "
        "skipped_no_intent=%d stuck=%d errors=%d",
        counts,
        summary.checked,
        summary.corrected,
        summary.still_pending,
        summary.stale,
        summary.skipped_no_intent,
        summary.stuck,
        summary.errors,
    )


def run(argv: list[str] | None = None) -> int:
    configure_job_logging()
    args = build_parser().parse_args(argv)
    now = _parse_as_of(args.as_of)

    try:
        practices = list_active_practice_registry(get_engine())
    except Exception:
        logger.exception("patient_charge_reconcile_bootstrap_failed")
        return 1

    provider = get_payment_credential_provider()
    total = ChargeSweepSummary()
    skipped_no_credentials = 0
    for schema_name, practice_id in practices:
        try:
            credentials = provider.credentials_for_practice(practice_id)
            if credentials is None:
                skipped_no_credentials += 1
                continue
            total.add(
                sweep_practice_charges(
                    schema_name=schema_name,
                    credentials=credentials,
                    now=now,
                    grace=timedelta(seconds=args.grace_seconds),
                    stuck_after=timedelta(seconds=args.stuck_after_seconds),
                    dry_run=args.dry_run,
                )
            )
        except Exception:
            total.errors += 1
            logger.exception("patient_charge_reconcile_practice_failed schema=%s", schema_name)

    log_summary(
        total,
        tenants=len(practices),
        skipped_no_credentials=skipped_no_credentials,
        dry_run=args.dry_run,
    )
    return 0


def main() -> None:
    sys.exit(run())


if __name__ == "__main__":
    main()
