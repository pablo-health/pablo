# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The claims pipeline on a schedule: send, ask, and watch.

Five stages, run in order for every active practice with a clearinghouse
configured, clinician by clinician in that clinician's own tenant session
(see ``app.claims.fanout``):

* ``submit`` — file every ``validated`` claim through the outbox
  (``app.claims.submit_worker``);
* ``status`` — read the feed for claims still waiting on an
  acknowledgement (``app.claims.status_worker``);
* ``remit`` — read each waiting claim's timeline and post what the payer
  decided (``app.claims.remittance``). After ``status`` on purpose: a claim
  the payer accepted in this same run can then be paid in it too, rather
  than waiting a whole interval to notice;
* ``watchdog`` — stall what has timed out and raise the deadline ladder
  (``app.claims.watchdog``);
* ``eligibility`` — queue the scheduled coverage re-checks that are due
  (``app.claims.eligibility_schedule``), unless the practice has automatic
  checks off or a refresh run open.

Bounded twice: ``--max-tenants`` caps how many practices one run visits
and ``--max-per-tenant`` how many claims each stage handles per clinician.
One clinician's failure is logged and the run moves on.

Runs inside the API process every ``CLAIMS_PIPELINE_INTERVAL_MINUTES``
when ``CLAIMS_PIPELINE_ENABLED`` is on (the default for a self-hosted
deployment); a deployment with its own scheduler turns that off and
invokes this from repo ``backend/`` instead::

    python -m app.jobs.claims_pipeline
    python -m app.jobs.claims_pipeline --stage submit --max-tenants 50

Exit codes:
    * 0 — success
    * 1 — unexpected error
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict
from typing import TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from ..claims.credentials import get_clearinghouse_credential_provider
from ..claims.eligibility_schedule import queue_due_checks, refresh_in_progress
from ..claims.fanout import (
    PracticeContext,
    TenantRun,
    active_practices,
    for_each_clinician,
    load_submission_account,
)
from ..claims.hold_emission import emit_heartbeat, emit_open
from ..claims.receipts import owned_by_principal
from ..claims.remittance import post_remittances
from ..claims.remittance_feed import FeedRemittanceDetails
from ..claims.review_queue import record_held
from ..claims.routing import record_claim_route
from ..claims.sdk_timeline import SdkClaimTimelines
from ..claims.status_worker import AWAITING_STATES, poll_acknowledgments
from ..claims.submit_worker import submit_pending
from ..claims.watchdog import run_watchdog
from ..db import create_standalone_session, get_engine
from ..logging_config import configure_job_logging
from ..services.practice_billing_profile import eligibility_auto_check_enabled
from ..settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from ..claims.sdk_timeline import ClaimTimelineSource
    from ..claims.submit_worker import SubmissionAccount

logger = logging.getLogger(__name__)

STAGES: tuple[str, ...] = ("submit", "status", "remit", "watchdog", "eligibility")
DEFAULT_MAX_TENANTS = 500
DEFAULT_MAX_PER_TENANT = 200

#: First key of the two-key advisory lock a pass holds on a practice. Two-key
#: locks never collide with the one-key schema lock provisioning takes.
_PASS_LOCK_CLASS = 0x434C4D


@contextmanager
def _practice_pass_lock(schema: str) -> Iterator[bool]:
    """Yield whether this pass holds the practice's lock; a second pass gets ``False``.

    Session-level and committed straight away, so the connection waits idle
    rather than idle in a transaction, which the server would end.
    """
    params = {"c": _PASS_LOCK_CLASS, "s": schema}
    with get_engine().connect() as conn:
        held = bool(
            conn.execute(text("SELECT pg_try_advisory_lock(:c, hashtext(:s))"), params).scalar()
        )
        conn.commit()
        try:
            yield held
        finally:
            if held:
                try:
                    conn.execute(text("SELECT pg_advisory_unlock(:c, hashtext(:s))"), params)
                    conn.commit()
                except SQLAlchemyError:
                    # Closing the connection ends the server session and the lock with it.
                    logger.warning("claims_pipeline_lock_release_failed schema=%s", schema)
                    conn.invalidate()


def _schema_vanished(schema: str) -> bool:
    """True only when ``schema`` is confirmed gone from the database.

    Offboarding a practice drops its schema, and it can do so while a pass
    that listed the practice is still on its way to it. Setting a search
    path to a missing schema succeeds, so the first sign is a missing
    table. A check that itself fails answers False: an unknown state is
    reported as the failure it may be, never quietly counted as gone.
    """
    try:
        with get_engine().connect() as conn:
            found = conn.execute(
                text("SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = :s"), {"s": schema}
            ).first()
    except Exception:
        return False
    return found is None


def _account_for(practice: PracticeContext) -> SubmissionAccount | None:
    with create_standalone_session(practice.schema) as session:
        return load_submission_account(session, practice.practice_id)


def _timelines_for(practice: PracticeContext) -> ClaimTimelineSource | None:
    """Where this practice's claim timelines come from, if anywhere.

    ``None`` on a deployment with no clearinghouse configured, which is the
    ordinary case for one that does not bill insurance at all.
    """
    credentials = get_clearinghouse_credential_provider().get(practice.practice_id)
    if credentials is None:
        return None
    return SdkClaimTimelines(credentials)


def run_practice(
    practice: PracticeContext, stages: Sequence[str], *, max_per_tenant: int
) -> Counter[str]:
    """Run ``stages`` for one practice unless another pass is on it; returns the counts."""
    with _practice_pass_lock(practice.schema) as held:
        if not held:
            logger.info("claims_pipeline_practice_busy schema=%s", practice.schema)
            return Counter({"practices_busy": 1})
        return _run_practice_locked(practice, stages, max_per_tenant=max_per_tenant)


def _run_practice_locked(
    practice: PracticeContext, stages: Sequence[str], *, max_per_tenant: int
) -> Counter[str]:
    totals: Counter[str] = Counter()
    account = _account_for(practice) if "submit" in stages else None
    if "submit" in stages and account is None:
        logger.info("claims_pipeline_cannot_file schema=%s reason=billing_profile", practice.schema)
    timelines = _timelines_for(practice) if "remit" in stages else None
    # One feed scan for the whole practice, built here rather than per
    # clinician so forty claims do not walk the same pages forty times. It
    # reads nothing until a claim is actually adjudicated.
    details = FeedRemittanceDetails(practice.client) if timelines is not None else None

    def work(run: TenantRun, user_id: str) -> None:
        # Each stage commits before the next begins. They used to share one
        # transaction, so a failure in a LATER stage discarded an EARLIER
        # one's work — and for submit that is not a lost update but a lie:
        # the claim is with the payer and the database says `validated`.
        #
        # PABLO-02vb: submit committed its idempotency marker, move() set
        # `submitted` without committing, a later stage raised, the session
        # rolled back. Marker survived, transition did not, so every run
        # re-reconciled the same claim forever. Any later-stage exception did
        # it, which is why the fix is the transaction boundary.
        if account is not None:
            submitted = submit_pending(
                run.pipeline,
                practice.client,
                account,
                payers=run.payers,
                practice_user_ids=practice.user_ids,
                commit=run.commit,
                limit=max_per_tenant,
                # The worker deliberately knows neither; recording them here
                # lets a webhook resolve a claim straight to its tenant with
                # no search (PABLO-ffw8).
                on_pending=lambda control: record_claim_route(
                    control, practice.practice_id, user_id
                ),
            )
            # Counts only: the summary also carries the held claims themselves,
            # which are a list and would not mean anything in a Counter.
            totals.update(
                {f"submit_{k}": v for k, v in asdict(submitted).items() if isinstance(v, int)}
            )
            run.commit()
            # Recorded here rather than in the worker because the worker
            # deliberately does not know which practice its run belongs to —
            # the same reason `on_pending` exists for claim routing. Best
            # effort: the claim is already held, and this only makes it
            # findable without opening every practice in turn.
            for held in submitted.held_claims:
                record_held(
                    held.claim_id,
                    held.control_number,
                    practice_id=practice.practice_id,
                    user_id=user_id,
                    payer_name=held.payer_name,
                    reasons=held.reasons,
                )
        if "status" in stages:
            polled = poll_acknowledgments(
                run.pipeline,
                practice.client,
                practice_user_ids=practice.user_ids,
                # Ends the transaction before each vendor call. Without it the
                # scan of waiting claims stays open across the whole feed read,
                # and a connection left idle in a transaction is killed after
                # 30s — surfacing as an SSL-closed database error for what is
                # really the clearinghouse taking its time.
                commit=run.commit,
                limit=max_per_tenant,
            )
            totals.update({f"status_{k}": v for k, v in asdict(polled).items()})
            run.commit()
        if timelines is not None:
            # After the acknowledgement pass, so a claim the payer accepted
            # in this same run can be paid in it too rather than waiting a
            # whole interval to notice.
            waiting = [
                claim
                for claim in run.pipeline.claims.list_by_state(
                    AWAITING_STATES, limit=max_per_tenant
                )
                if owned_by_principal(run.pipeline, claim, practice.user_ids)
            ]
            totals["remit_read"] += len(waiting)
            # The scan above opened a transaction and the posting loop is the
            # longest vendor-bound stretch in the pass, so it gets the commit
            # too — one per claim, before that claim's timeline read.
            run.commit()
            totals["remit_posted"] += post_remittances(
                run.pipeline,
                timelines,
                waiting,
                commit=run.commit,
                details=details,
                # What the payer says the client owes becomes a row on the
                # client's own ledger. Without this the money stops at the
                # claim: a practice can see that a payer paid $80 of $150
                # and the client is never told about the $20.
                #
                # Safe to turn on only because the posting path now refuses
                # to write that row from a remittance whose own numbers do
                # not account for each other — it raises a hold instead and
                # asks the practice. Wiring the ledger without that guard is
                # the order that bills somebody the wrong amount.
                charges=run.charges,
            )
            run.commit()
        # NOT gated on a stage, deliberately. The heartbeat's whole job is
        # to let a reader tell "no client bills are held" apart from "the
        # tick is dead", and a run that skipped the scan would report zero
        # while having looked at nothing. It is one indexed read against a
        # partial index over unresolved rows, so scanning always is cheap.
        totals["holds_open"] += emit_open(run.pipeline.holds, now=run.pipeline.now())
        if "watchdog" in stages:
            watched = run_watchdog(
                run.pipeline,
                payers=run.payers,
                practice_user_ids=practice.user_ids,
                limit=max_per_tenant,
            )
            totals.update({f"watchdog_{k}": v for k, v in asdict(watched).items()})
            run.commit()
        if "eligibility" in stages:
            totals["eligibility_queued"] += _queue_eligibility(run, user_id)

    totals["clinicians"] = for_each_clinician(practice, work)
    return totals


def _queue_eligibility(run: TenantRun, user_id: str) -> int:
    session, now = run.pipeline.session, run.pipeline.now()
    # A refresh run in progress is already asking the payers; asking again doubles the calls.
    if not eligibility_auto_check_enabled(session) or refresh_in_progress(session, now):
        run.commit()
        return 0
    return queue_due_checks(session, user_id, now=now, commit=run.commit)


def run_pipeline(
    stages: Sequence[str] = STAGES,
    *,
    max_tenants: int = DEFAULT_MAX_TENANTS,
    max_per_tenant: int = DEFAULT_MAX_PER_TENANT,
) -> Counter[str]:
    """Run ``stages`` across every practice with a clearinghouse; returns the counts."""
    totals: Counter[str] = Counter()
    try:
        for practice in active_practices(max_tenants=max_tenants):
            totals["practices"] += 1
            if not practice.user_ids:
                # Nobody can see this practice's claims, so every stage would
                # read an empty set. Skipping here rather than inside the
                # clinician fan-out also skips the per-practice preamble — the
                # billing-profile read and the credential lookup — which is
                # the rest of what a practice costs to visit.
                #
                # Counted rather than logged. A deployment can hold a great
                # many of these at once and the sweep runs on a short
                # interval, so a line each would be tens of thousands a day;
                # the count rides the one line every pass already emits,
                # which is where a reader looks to find out what the pass saw.
                totals["practices_without_clinicians"] += 1
                continue
            try:
                totals.update(run_practice(practice, stages, max_per_tenant=max_per_tenant))
            except Exception:
                # One practice must not end the pass. `for_each_clinician`
                # already isolates a single clinician, but the per-practice
                # preamble — the billing profile read, the remittance
                # timelines — runs outside that guard, so a schema missing a
                # table raised here and abandoned every practice AFTER it in
                # schema order. Claims filing is how a practice gets paid, so
                # the blast radius of one malformed tenant was everyone's
                # money. The heartbeat in the `finally` below fired anyway,
                # leaving an aborted run looking like a quiet one.
                if _schema_vanished(practice.schema):
                    # Offboarded after this pass listed it: nothing is left to
                    # file, so this is not a failure.
                    totals["practices_gone"] += 1
                    logger.info("claims_pipeline_practice_gone schema=%s", practice.schema)
                    continue
                totals["practice_errors"] += 1
                logger.exception("claims_pipeline_practice_failed schema=%s", practice.schema)
    finally:
        # Exactly one per run, in a finally, because the line a reader
        # watches for is worth more when the run went badly than when it
        # went well. A run that died halfway still says what it had found
        # by then; a run that says nothing means the tick itself is gone.
        emit_heartbeat(totals["holds_open"])
    logger.info("claims_pipeline_done %s", " ".join(f"{k}={v}" for k, v in sorted(totals.items())))
    return totals


async def claims_pipeline_loop() -> None:
    """Background loop for a self-hosted deployment: the whole pipeline, every interval."""
    while True:
        await asyncio.sleep(get_settings().claims_pipeline_interval_minutes * 60)
        try:
            await asyncio.to_thread(run_pipeline)
        except Exception:
            logger.exception("claims_pipeline_loop_error")


def run(argv: list[str] | None = None) -> int:
    configure_job_logging()
    args = _parse_argv(argv)
    stages = STAGES if args.stage == "all" else (args.stage,)
    run_pipeline(stages, max_tenants=args.max_tenants, max_per_tenant=args.max_per_tenant)
    return 0


def _parse_argv(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stage",
        choices=(*STAGES, "all"),
        default="all",
        help="Which stage to run (default: all of them, in order).",
    )
    parser.add_argument(
        "--max-tenants",
        type=int,
        default=DEFAULT_MAX_TENANTS,
        help=f"How many practices one run visits, in schema order (default {DEFAULT_MAX_TENANTS}).",
    )
    parser.add_argument(
        "--max-per-tenant",
        type=int,
        default=DEFAULT_MAX_PER_TENANT,
        help=(
            f"How many claims each stage handles per clinician (default {DEFAULT_MAX_PER_TENANT})."
        ),
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(run())
