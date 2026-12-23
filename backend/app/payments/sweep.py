# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Settling charges the processor never reported back on.

The charge path commits a row's payment id before it confirms, and the
payment webhook settles the row afterwards. When the confirm's answer and the
event are both lost, the row stays ``pending`` while the money has (or has
not) moved. :func:`sweep_practice_charges` reads each such payment back from
the processor, read-only, and writes its outcome through
:func:`~app.payments.reconcile.apply_charge_outcome`, the same guarded write
the webhook uses. A sweep and a late event on one row serialize on its row
lock, so exactly one of them writes.

``patient_charges`` is row-secured on patient access, so the listing here
must run as a database role that bypasses row security.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, fields
from typing import TYPE_CHECKING

from fastapi import HTTPException
from sqlalchemy import text

from ..db import PLATFORM_SCHEMA, _validate_schema_name, get_engine
from .processor import PaymentEventKind
from .reconcile import ChargeOutcome, apply_charge_outcome, log_unreconciled
from .registry import get_payment_processor

if TYPE_CHECKING:
    from datetime import datetime, timedelta

    from .provider import PaymentCredentials

logger = logging.getLogger(__name__)

#: Twice the longest a charge request can run, so no confirm is still in
#: flight on a row the sweep reads.
DEFAULT_GRACE_SECONDS = 600
#: The least grace a deployment may set: its request timeout.
MIN_GRACE_SECONDS = 300
#: How long a row may stay pending before the sweep reports it with the
#: ``charge_unreconciled`` alert marker. A paging threshold, not a derived bound.
DEFAULT_STUCK_AFTER_SECONDS = 86_400

_KINDS = {"succeeded": PaymentEventKind.SUCCEEDED, "failed": PaymentEventKind.FAILED}


@dataclass(frozen=True, slots=True)
class StaleCharge:
    """A pending row with a payment id, past the grace window. No client, no amount."""

    id: str
    payment_intent_id: str
    created_by_user_id: str
    created_at: datetime


@dataclass(slots=True)
class ChargeSweepSummary:
    """What one sweep did. ``corrected`` counts would-be writes on a dry run."""

    checked: int = 0
    corrected: int = 0
    still_pending: int = 0
    stale: int = 0
    skipped_no_intent: int = 0
    errors: int = 0
    stuck: int = 0

    def add(self, other: ChargeSweepSummary) -> None:
        for field in fields(self):
            setattr(self, field.name, getattr(self, field.name) + getattr(other, field.name))


def _list_pending(
    schema_name: str, *, processor_kind: str, cutoff: datetime
) -> tuple[list[StaleCharge], int]:
    """The practice's stale pending rows, and how many pending rows have no payment id."""
    _validate_schema_name(schema_name)
    with get_engine().begin() as conn:
        # Operator job: schema validated by _validate_schema_name(); not web-reachable.
        # nosemgrep
        conn.execute(text(f"SET search_path = {schema_name}, {PLATFORM_SCHEMA}, public"))
        rows = conn.execute(
            text(
                """
                SELECT id, stripe_payment_intent_id, created_by_user_id, created_at
                  FROM patient_charges
                 WHERE status = 'pending'
                   AND processor_kind = :processor
                   AND stripe_payment_intent_id IS NOT NULL
                   AND created_at < :cutoff
                 ORDER BY created_at
                """
            ),
            {"processor": processor_kind, "cutoff": cutoff},
        ).all()
        no_intent = conn.execute(
            text(
                """
                SELECT count(*) FROM patient_charges
                 WHERE status = 'pending'
                   AND stripe_payment_intent_id IS NULL
                   AND created_at < :cutoff
                """
            ),
            {"cutoff": cutoff},
        ).scalar_one()
    charges = [StaleCharge(str(r[0]), str(r[1]), str(r[2]), r[3]) for r in rows]
    return charges, int(no_intent)


def sweep_practice_charges(  # noqa: PLR0913 — keyword-only run knobs
    *,
    schema_name: str,
    credentials: PaymentCredentials,
    now: datetime,
    grace: timedelta,
    stuck_after: timedelta,
    dry_run: bool,
) -> ChargeSweepSummary:
    """Settle one practice's pending charges from what the processor says.

    Only reads from the processor. Each row is contained: a processor or
    database failure on one is counted and the sweep moves on. Rows still
    pending past ``stuck_after`` are logged with ``charge_unreconciled``.
    """
    summary = ChargeSweepSummary()
    processor = get_payment_processor(credentials.processor)
    if processor is None:
        logger.error(
            "charge_sweep_no_processor schema=%s processor=%s", schema_name, credentials.processor
        )
        summary.errors += 1
        return summary

    charges, summary.skipped_no_intent = _list_pending(
        schema_name, processor_kind=processor.kind, cutoff=now - grace
    )
    for charge in charges:
        summary.checked += 1
        settled = False
        try:
            update = processor.read_charge(credentials, charge.payment_intent_id)
            if update is None:
                summary.still_pending += 1
            elif dry_run:
                logger.info(
                    "charge_sweep_would_apply schema=%s charge_id=%s payment_intent=%s pending->%s",
                    schema_name,
                    charge.id,
                    charge.payment_intent_id,
                    update.new_status,
                )
                summary.corrected += 1
                settled = True
            else:
                # Armed as the row's own creator, so the row policy admits it.
                applied = apply_charge_outcome(
                    schema_name=schema_name,
                    kind=_KINDS[update.new_status],
                    processor_kind=processor.kind,
                    payment_intent_id=charge.payment_intent_id,
                    new_status=update.new_status,
                    status_detail=update.status_detail,
                    acting_user_id=charge.created_by_user_id,
                    fee_cents=update.fee_cents,
                    net_cents=update.net_cents,
                )
                settled = True
                if applied.outcome is ChargeOutcome.APPLIED:
                    summary.corrected += 1
                    logger.info(
                        "charge_sweep_applied schema=%s charge_id=%s payment_intent=%s pending->%s",
                        schema_name,
                        charge.id,
                        charge.payment_intent_id,
                        update.new_status,
                    )
                elif applied.outcome is ChargeOutcome.STALE:
                    # A late event settled it first, which is correct.
                    summary.stale += 1
                else:
                    summary.errors += 1
                    logger.error(
                        "charge_sweep_row_vanished schema=%s charge_id=%s payment_intent=%s "
                        "outcome=%s",
                        schema_name,
                        charge.id,
                        charge.payment_intent_id,
                        applied.outcome.value,
                    )
        except HTTPException:
            summary.errors += 1
            logger.warning(
                "charge_sweep_read_failed schema=%s charge_id=%s payment_intent=%s",
                schema_name,
                charge.id,
                charge.payment_intent_id,
            )
        except Exception:
            summary.errors += 1
            logger.exception(
                "charge_sweep_row_failed schema=%s charge_id=%s payment_intent=%s",
                schema_name,
                charge.id,
                charge.payment_intent_id,
            )

        if not settled and charge.created_at < now - stuck_after:
            summary.stuck += 1
            log_unreconciled(
                event_id="-",
                event_type="sweep",
                payment_intent_id=charge.payment_intent_id,
                reason="pending beyond stuck window after sweep",
            )
    return summary
