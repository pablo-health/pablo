# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The eligibility refresh: every active client with coverage, checked in passes.

A run starts with first checks of every active client with active coverage
the starting admin can see: ``MH``, or what the payer's profile says answers,
and a known carve-out to its administrator (to the card's payer if that fails).
:func:`plan_next_pass` picks each later pass from the answers so far: a
carve-out pass to the administrator a 271 named, then the service types not
yet used for thin answers. A recheck is the practice's, after fixing data.

Each check a pass sends is a row keyed on (pass, item); a check is sent at
most once, so resuming a pass never sends or counts an item twice. A 271
that answers a client goes on the coverage row, as a single check's does.

No transaction is open across a vendor call: the state it depends on is
committed first, and what it answers is written in a new transaction.

Logging: run id, pass kind, counts and outcome. Never a member id, a name,
a date of birth or a 271.
"""

from __future__ import annotations

import logging
import math
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..db.eligibility_refresh_models import (
    OPEN_RUN_STATUSES,
    EligibilityRefreshCheckRow,
    EligibilityRefreshItemRow,
    EligibilityRefreshPassRow,
    EligibilityRefreshRunRow,
)
from ..db.models import PatientRow
from ..models.eligibility import EligibilitySummary
from ..models.eligibility_refresh import (
    BATCH_LIMIT,
    BatchCheck,
    BatchCheckResult,
    PassKind,
)
from .clearinghouse import (
    ClearinghouseAccessDeniedError,
    ClearinghouseBatchNotAcceptedError,
    ClearinghouseError,
    describe_error,
)
from .eligibility import EligibilityNotPossibleError, build_270, reject_disposition, summarize_271
from .eligibility_refresh_payers import (
    administrator_member_id,
    card_payer_ids,
    count_pass_end,
    fall_back_to_card,
    hints,
    resolve_carveout_payers,
    route_known_carveouts,
    sent_to,
)
from .eligibility_refresh_plan import (
    PRIMARY_SERVICE_TYPE,
    ItemState,
    PassPlan,
    PassState,
    answers_better,
    batch_problem,
    for_batch,
    plan_next_pass,
    poll_delay_seconds,
)
from .payer_profiles import PayerProfile, PayerProfileProvider, count_check, payer_profile_provider

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

    from ..models import User
    from ..models.coverage import PatientCoverage, Payer
    from ..models.eligibility_wire import EligibilityRequest
    from .eligibility import EligibilityDeps

logger = logging.getLogger(__name__)

COLLECT_JOB_PATH = "/api/internal/jobs/collect-eligibility-refresh"
STALL_AFTER = timedelta(hours=24)
INVALID_REQUEST = "invalid_request"
_STALLED = "No answer within 24 hours."
NO_ANSWER = "no_answer"
#: A check whose batch the vendor may or may not have taken (or is taking). Never sent again.
UNCONFIRMED = "unconfirmed"
_UNCONFIRMED_TEXT = "The clearinghouse never confirmed it received this check."
_NO_ANSWER_TEXT = "No answer from the payer."
#: Submits of one pass the vendor refused whole, before the run fails.
_SUBMIT_ATTEMPTS = 3
_PRIMARY: PassKind = "primary"
#: Passes whose answer is the client's answer, whatever it says.
_ANSWERING = ("primary", "recheck")


class RefreshRunOpenError(Exception):
    """The practice already has a run open; one at a time."""


class RefreshRunNotFoundError(Exception):
    pass


class NothingToRecheckError(Exception):
    """No item in the run failed for a reason the practice can fix."""


class RefreshInterruptedError(Exception):
    """Sending a pass failed after the run may have been committed open; a collect resumes it."""

    def __init__(self, run_id: str) -> None:
        super().__init__(run_id)
        self.run_id = run_id


@dataclass(frozen=True, slots=True)
class Disclosure:
    """One check sent: the coverage it is about and the payer it went to."""

    coverage: PatientCoverage
    payer_id: str
    pass_kind: str
    service_type: str


@dataclass(frozen=True, slots=True)
class _Ctx:
    """What every step of a run needs: the tenant session, the check's deps, who, when.

    ``card`` is item id -> its card's payer id; ``learned`` the payer counts
    not yet recorded.
    """

    session: Session
    deps: EligibilityDeps
    user: User
    now: datetime
    profiles: PayerProfileProvider
    card: dict[str, str] = field(default_factory=dict)
    learned: dict[str, PayerProfile] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Running it
# ---------------------------------------------------------------------------


def _open_run(session: Session, now: datetime) -> EligibilityRefreshRunRow | None:
    """The practice's open run; one whose pass has outlived :data:`STALL_AFTER` is failed first.

    The collect chain can stop (the queue gives up, the starting admin leaves),
    and nothing else would ever close the run.
    """
    run = session.scalars(
        select(EligibilityRefreshRunRow).where(
            EligibilityRefreshRunRow.status.in_(OPEN_RUN_STATUSES)
        )
    ).first()
    if run is None:
        return None
    passes = _passes(session, run.id)
    if passes and now - passes[-1].started_at < STALL_AFTER:
        return run
    _fail_open_pass(session, run, passes[-1] if passes else None, now, _STALLED)
    logger.warning("eligibility_refresh_stalled run_id=%s", run.id)
    session.flush()
    return None


def _fail_open_pass(
    session: Session,
    run: EligibilityRefreshRunRow,
    pass_row: EligibilityRefreshPassRow | None,
    now: datetime,
    reason: str,
) -> None:
    """Fail every check the pass is still waiting on, then the pass and the run."""
    if pass_row is not None:
        items = _items(session, run.id)
        for check in _checks(session, pass_row.id):
            if check.status == "pending":
                _fail_unanswered(check, items[check.item_id], pass_row, reason)
    _finish(run, pass_row, "failed", now)


def fail_run(session: Session, run_id: str, now: datetime, reason: str) -> None:
    """Close an open run the collect worker can no longer move on."""
    run = session.get(EligibilityRefreshRunRow, run_id)
    if run is None or run.status not in OPEN_RUN_STATUSES:
        return
    passes = _passes(session, run_id)
    _fail_open_pass(session, run, passes[-1] if passes else None, now, reason)
    logger.warning("eligibility_refresh_abandoned run_id=%s", run_id)


def _collect_task_name(run_id: str, open_pass: EligibilityRefreshPassRow) -> str:
    return (
        f"eligibility-refresh-{run_id}-{open_pass.ordinal}"
        f"-{open_pass.status}-{open_pass.poll_attempts}"
    )


def _split_retry(name: str | None) -> tuple[str | None, int]:
    """A task name without its ``-r<n>`` suffix, and ``n`` (0 for none)."""
    base, sep, tail = (name or "").rpartition("-r")
    # isascii: str.isdigit() accepts characters such as "²" that int() rejects.
    return (base, int(tail)) if sep and base and tail.isascii() and tail.isdigit() else (name, 0)


def next_collect(
    session: Session, run_id: str, now: datetime, *, delivered_as: str | None = None
) -> tuple[str, int]:
    """The worker's next task for an open run: a name and the seconds until it is due.

    The name is the same for every caller at one state, so the queue refuses a
    duplicate delivery's successor. A delivery already named for that state (it
    polled from the one before) gets the next ``-r<n>``: the queue refuses its own name.
    """
    open_pass = _passes(session, run_id)[-1]
    due = open_pass.next_poll_at
    delay = math.ceil((due - now).total_seconds()) if due is not None else 0
    name = _collect_task_name(run_id, open_pass)
    base, retries = _split_retry(delivered_as)
    if base == name:
        name = f"{name}-r{retries + 1}"
    return name, max(0, delay)


def _require_can_ask(deps: EligibilityDeps) -> None:
    if deps.client is None:
        msg = "Eligibility checks are not set up: no clearinghouse account is configured."
        raise EligibilityNotPossibleError(msg)
    if deps.identity is None:
        msg = "Eligibility checks need a billing NPI or the clinician's NPI on file."
        raise EligibilityNotPossibleError(msg)


def _passes(session: Session, run_id: str) -> list[EligibilityRefreshPassRow]:
    return list(
        session.scalars(
            select(EligibilityRefreshPassRow)
            .where(EligibilityRefreshPassRow.run_id == run_id)
            .order_by(EligibilityRefreshPassRow.ordinal)
        )
    )


def _items(session: Session, run_id: str) -> dict[str, EligibilityRefreshItemRow]:
    rows = session.scalars(
        select(EligibilityRefreshItemRow).where(EligibilityRefreshItemRow.run_id == run_id)
    )
    return {row.id: row for row in rows}


def _checks(session: Session, pass_id: str) -> list[EligibilityRefreshCheckRow]:
    return list(
        session.scalars(
            select(EligibilityRefreshCheckRow).where(EligibilityRefreshCheckRow.pass_id == pass_id)
        )
    )


def _request(
    item: EligibilityRefreshItemRow,
    service_type: str,
    deps: EligibilityDeps,
    user: User,
    payers: dict[str, Payer],
) -> tuple[EligibilityRequest, PatientCoverage]:
    coverage = deps.coverage.get(item.coverage_id)
    patient = deps.patients.get(item.patient_id, user.id)
    payer = payers.get(coverage.payer_id) if coverage else None
    if coverage is None or patient is None or payer is None or deps.identity is None:
        msg = "The client or their coverage is no longer on file."
        raise EligibilityNotPossibleError(msg)
    req = for_batch(build_270(coverage, payer, patient, deps.identity), service_type)
    if item.carveout_payer_id is not None:
        subscriber = req.subscriber
        if item.carveout_member_id:
            subscriber = subscriber.model_copy(update={"memberId": item.carveout_member_id})
        req = req.model_copy(
            update={"tradingPartnerServiceId": item.carveout_payer_id, "subscriber": subscriber}
        )
    return req, coverage


def _fail_check(
    check: EligibilityRefreshCheckRow,
    item: EligibilityRefreshItemRow,
    pass_row: EligibilityRefreshPassRow,
    code: str,
    text: str,
) -> None:
    check.status = "failed"
    pass_row.failed_count += 1
    if not fall_back_to_card(pass_row.pass_kind, item, answered=False) and _answers(pass_row, item):
        item.status, item.error_code, item.error_text = "failed", code, text


def _answers(pass_row: EligibilityRefreshPassRow, item: EligibilityRefreshItemRow) -> bool:
    """Whether this pass's answer is the client's, whatever it says: a first check's always is."""
    return pass_row.pass_kind in _ANSWERING or item.status == "pending"


def _fail_unanswered(
    check: EligibilityRefreshCheckRow,
    item: EligibilityRefreshItemRow,
    pass_row: EligibilityRefreshPassRow,
    reason: str,
) -> None:
    """Fail a check no answer came for; one whose submit was never confirmed says so."""
    if check.batch_id == UNCONFIRMED:
        _fail_check(check, item, pass_row, UNCONFIRMED, _UNCONFIRMED_TEXT)
    else:
        _fail_check(check, item, pass_row, NO_ANSWER, reason)


def _submit(
    ctx: _Ctx, run: EligibilityRefreshRunRow, pass_row: EligibilityRefreshPassRow
) -> list[Disclosure]:
    """Send every check of the pass not sent yet; returns the coverages disclosed."""
    session, deps, user, now = ctx.session, ctx.deps, ctx.user, ctx.now
    assert deps.client is not None  # noqa: S101 — _require_can_ask ran first
    items = _items(session, run.id)
    payers = {p.id: p for p in deps.payers.list()}
    ready: list[tuple[EligibilityRefreshCheckRow, BatchCheck, Disclosure]] = []
    for check in _checks(session, pass_row.id):
        if check.status != "pending" or check.batch_id is not None:
            continue
        item = items[check.item_id]
        try:
            req, coverage = _request(item, pass_row.service_type, deps, user, payers)
        except EligibilityNotPossibleError as exc:
            _fail_check(check, item, pass_row, INVALID_REQUEST, str(exc))
            continue
        problem = batch_problem(req)
        if problem is not None:
            _fail_check(check, item, pass_row, INVALID_REQUEST, problem)
            continue
        sent = Disclosure(
            coverage, req.tradingPartnerServiceId, pass_row.pass_kind, pass_row.service_type
        )
        ready.append((check, BatchCheck(check_id=item.id, request=req), sent))

    disclosed: list[Disclosure] = []
    for start in range(0, len(ready), BATCH_LIMIT):
        chunk = ready[start : start + BATCH_LIMIT]
        # Unique per pass, and unchanged when a refused chunk is sent again.
        name = f"{run.id}-{pass_row.ordinal}-{pass_row.submitted}"
        # The batch API takes no idempotency key: the marker is committed first, so a
        # retry never sends these checks again, and no transaction is held over the call.
        _mark_sent(run, pass_row, chunk, UNCONFIRMED, len(chunk))
        _commit(ctx)
        try:
            batch_id = deps.client.submit_eligibility_batch([c for _, c, _ in chunk], name=name)
        except ClearinghouseBatchNotAcceptedError as exc:
            _log_submit_failure(run, pass_row, exc)
            _mark_sent(run, pass_row, chunk, None, -len(chunk))
            _submit_again_later(run, pass_row, now)
            return disclosed
        except ClearinghouseAccessDeniedError as exc:
            # Nobody was asked, and a resend gets the same answer.
            _log_submit_failure(run, pass_row, exc)
            _mark_sent(run, pass_row, chunk, None, -len(chunk))
            _finish(run, pass_row, "failed", now)
            return disclosed
        except ClearinghouseError as exc:
            _log_submit_failure(run, pass_row, exc)
            batch_id = UNCONFIRMED
        disclosed += [sent for _, _, sent in chunk]
        if batch_id != UNCONFIRMED:
            _mark_sent(run, pass_row, chunk, batch_id, 0)
            pass_row.vendor_batch_ids = [*pass_row.vendor_batch_ids, batch_id]
        _commit(ctx)
    pass_row.status = "submitted"
    pass_row.poll_attempts = 0
    pass_row.next_poll_at = now + timedelta(seconds=poll_delay_seconds(0))
    logger.info(
        "eligibility_refresh_submitted run_id=%s pass=%s service_type=%s checks=%d invalid=%d",
        run.id,
        pass_row.pass_kind,
        pass_row.service_type,
        pass_row.submitted,
        pass_row.failed_count,
    )
    return disclosed


def _mark_sent(
    run: EligibilityRefreshRunRow,
    pass_row: EligibilityRefreshPassRow,
    chunk: list[tuple[EligibilityRefreshCheckRow, BatchCheck, Disclosure]],
    batch_id: str | None,
    added: int,
) -> None:
    for check, _, _ in chunk:
        check.batch_id = batch_id
    pass_row.submitted += added
    run.check_count += added


def _log_submit_failure(
    run: EligibilityRefreshRunRow, pass_row: EligibilityRefreshPassRow, exc: ClearinghouseError
) -> None:
    logger.warning(
        "eligibility_refresh_submit_failed run_id=%s pass=%s %s",
        run.id,
        pass_row.pass_kind,
        describe_error(exc),
    )


def _submit_again_later(
    run: EligibilityRefreshRunRow, pass_row: EligibilityRefreshPassRow, now: datetime
) -> None:
    """Nothing of the refused chunk went out: queue the pass's unsent checks again."""
    pass_row.poll_attempts += 1
    if pass_row.poll_attempts >= _SUBMIT_ATTEMPTS:
        _finish(run, pass_row, "failed", now)
        return
    pass_row.status = "planned"
    pass_row.next_poll_at = now + timedelta(seconds=poll_delay_seconds(pass_row.poll_attempts))


def _finish(
    run: EligibilityRefreshRunRow,
    pass_row: EligibilityRefreshPassRow | None,
    status: str,
    now: datetime,
) -> None:
    if pass_row is not None:
        pass_row.status, pass_row.finished_at = status, now
    run.status, run.finished_at = status, now


def _run_plans(ctx: _Ctx, run: EligibilityRefreshRunRow, plan: PassPlan | None) -> list[Disclosure]:
    """Open and send passes until one has checks out, or the run is done."""
    session, now = ctx.session, ctx.now
    disclosed: list[Disclosure] = []
    while plan is not None:
        pass_row = EligibilityRefreshPassRow(
            id=str(uuid.uuid4()),
            run_id=run.id,
            pass_kind=plan.kind,
            service_type=plan.service_type,
            ordinal=len(_passes(session, run.id)) + 1,
            status="planned",
            vendor_batch_ids=[],
            submitted=0,
            completed=0,
            failed_count=0,
            poll_attempts=0,
            started_at=now,
        )
        session.add(pass_row)
        session.flush()
        session.add_all(
            EligibilityRefreshCheckRow(pass_id=pass_row.id, item_id=item_id, status="pending")
            for item_id in plan.item_ids
        )
        session.flush()
        disclosed += _submit(ctx, run, pass_row)
        if pass_row.status != "submitted" or pass_row.submitted:
            return disclosed
        pass_row.status, pass_row.finished_at = "complete", now
        plan = _plan(ctx, run.id)
    _finish(run, None, "complete", now)
    logger.info("eligibility_refresh_finished run_id=%s checks=%d", run.id, run.check_count)
    return disclosed


def _send_from_request(
    ctx: _Ctx, run: EligibilityRefreshRunRow, plan: PassPlan | None
) -> list[Disclosure]:
    """:func:`_run_plans` for a start or recheck, which has no queue to retry it."""
    try:
        return _run_plans(ctx, run, plan)
    except Exception as exc:
        raise RefreshInterruptedError(run.id) from exc


def _plan(ctx: _Ctx, run_id: str) -> PassPlan | None:
    session = ctx.session
    passes = _passes(session, run_id)
    items = _items(session, run_id).values()
    pass_states = [
        PassState(
            p.pass_kind,  # type: ignore[arg-type]  # CHECK constraint holds it to PassKind
            p.service_type,
            frozenset(c.item_id for c in _checks(session, p.id)),
        )
        for p in passes
    ]
    learned = hints(items, ctx.card, ctx.profiles, pass_states)
    item_states = [
        ItemState(
            i.id,
            i.status,
            EligibilitySummary.model_validate(i.summary) if i.summary else None,
            i.carveout_payer_id,
            *learned[i.id],
        )
        for i in items
    ]
    return plan_next_pass(item_states, pass_states)


def _select_coverages(deps: EligibilityDeps, session: Session) -> list[PatientCoverage]:
    patient_ids = session.scalars(
        select(PatientRow.id)
        .where(PatientRow.status == "active", PatientRow.deleted_at.is_(None))
        .order_by(PatientRow.id)
    ).all()
    found = deps.coverage.get_active_for_patients([str(p) for p in patient_ids])
    return list(found.values())


def start_run(
    session: Session,
    deps: EligibilityDeps,
    user: User,
    now: datetime,
    profiles: PayerProfileProvider | None = None,
) -> tuple[EligibilityRefreshRunRow, list[Disclosure]]:
    """Create a run over every active client with active coverage and send its first checks.

    Raises :class:`RefreshRunOpenError` when a run is already open and
    :class:`EligibilityNotPossibleError` when the practice cannot ask yet.
    """
    _require_can_ask(deps)
    if _open_run(session, now) is not None:
        raise RefreshRunOpenError
    coverages = _select_coverages(deps, session)
    run = EligibilityRefreshRunRow(
        id=str(uuid.uuid4()),
        started_by_user_id=user.id,
        started_at=now,
        status="running",
        total=len(coverages),
        check_count=0,
    )
    session.add(run)
    try:
        session.flush()
    except IntegrityError as exc:  # another start won the one-open-run index
        raise RefreshRunOpenError from exc
    session.add_all(
        EligibilityRefreshItemRow(
            id=str(uuid.uuid4()),
            run_id=run.id,
            coverage_id=c.id,
            patient_id=c.patient_id,
            status="pending",
        )
        for c in coverages
    )
    session.flush()
    ctx = _ctx(session, deps, user, now, run.id, profiles)
    route_known_carveouts(session, _items(session, run.id).values(), ctx.card, ctx.profiles)
    session.flush()
    return run, _send_from_request(ctx, run, _plan(ctx, run.id))


def _ctx(  # noqa: PLR0913 — the run's context, assembled once
    session: Session,
    deps: EligibilityDeps,
    user: User,
    now: datetime,
    run_id: str,
    profiles: PayerProfileProvider | None,
) -> _Ctx:
    return _Ctx(
        session,
        deps,
        user,
        now,
        profiles or payer_profile_provider(session),
        card_payer_ids(session, deps, run_id),
    )


def recheck(  # noqa: PLR0913 — the run, its clock, and where profiles come from
    session: Session,
    deps: EligibilityDeps,
    user: User,
    run_id: str,
    now: datetime,
    profiles: PayerProfileProvider | None = None,
) -> tuple[EligibilityRefreshRunRow, list[Disclosure]]:
    """Re-run the items that failed for a reason the practice can fix, as a new pass."""
    _require_can_ask(deps)
    run = session.get(EligibilityRefreshRunRow, run_id)
    if run is None:
        raise RefreshRunNotFoundError(run_id)
    if _open_run(session, now) is not None:
        raise RefreshRunOpenError
    fixable = [
        item
        for item in _items(session, run_id).values()
        if item.status == "failed"
        and item.error_code is not None
        and (
            item.error_code == INVALID_REQUEST
            or reject_disposition([item.error_code]) == "fix_then_retry"
        )
    ]
    if not fixable:
        raise NothingToRecheckError(run_id)
    for item in fixable:
        active = deps.coverage.get_active(item.patient_id)
        if active is not None:
            item.coverage_id = active.id
    run.status, run.finished_at = "running", None
    session.flush()
    plan = PassPlan("recheck", PRIMARY_SERVICE_TYPE, tuple(i.id for i in fixable))
    return run, _send_from_request(_ctx(session, deps, user, now, run_id, profiles), run, plan)


# ---------------------------------------------------------------------------
# Collecting
# ---------------------------------------------------------------------------


def _record(
    ctx: _Ctx,
    check: EligibilityRefreshCheckRow,
    item: EligibilityRefreshItemRow,
    pass_row: EligibilityRefreshPassRow,
    result: BatchCheckResult,
) -> None:
    deps, now = ctx.deps, ctx.now
    response = result.response
    summary = summarize_271(response, checked_at=now) if response else None
    payer_id = sent_to(item, ctx.card)
    if payer_id is not None:
        count_check(
            ctx.learned,
            payer_id,
            pass_row.pass_kind,
            pass_row.service_type,
            responded=bool(response and not response.errors),
            found=bool(response and not response.errors and summary and answers_better(summary)),
            reject_codes=[e.code for e in response.errors if e.code] if response else [],
            seconds=round((now - pass_row.started_at).total_seconds()),
        )
    if response is None or summary is None:
        _fail_check(check, item, pass_row, result.failure or NO_ANSWER, _NO_ANSWER_TEXT)
        return
    if response.errors:
        check.status = "failed"
        pass_row.failed_count += 1
    else:
        check.status = "done"
        pass_row.completed += 1
    active = not response.errors and summary.status == "active"
    if fall_back_to_card(pass_row.pass_kind, item, answered=active):
        return
    answers_client = _answers(pass_row, item) or (not response.errors and answers_better(summary))
    if not answers_client:
        return
    item.summary = summary.model_dump(mode="json")
    item.answered_by_pass_id = pass_row.id
    if response.errors:
        first = response.errors[0]
        item.status, item.error_code, item.error_text = "failed", first.code, first.description
    else:
        item.status, item.error_code, item.error_text = "done", None, None
    administrator = summary.carveout_administrator
    if pass_row.pass_kind in _ANSWERING and administrator is not None:
        item.carveout_name = administrator.name
        item.carveout_payer_id = administrator.payer_id
        item.carveout_member_id = administrator_member_id(response, administrator.name)
    coverage = deps.coverage.get(item.coverage_id)
    if coverage is not None:
        deps.coverage.update(
            coverage.model_copy(
                update={
                    "last_271": response.model_dump(mode="json", exclude_none=True),
                    "verified_at": now,
                }
            )
        )


def collect(  # noqa: PLR0913 — the run, its clock, and which queue task this is
    session: Session,
    deps: EligibilityDeps,
    user: User,
    run_id: str,
    now: datetime,
    *,
    delivered_as: str | None = None,
    profiles: PayerProfileProvider | None = None,
) -> tuple[str, list[Disclosure]]:
    """Poll the open pass, record what finished, and move the run on.

    ``delivered_as`` is the queue task's name. The task named for the pass's
    current state polls whatever the clock says: waiting would re-queue it
    under its own name, which the queue refuses, and the chain would end.
    Returns the run's state (``waiting`` while its pass is still running)
    and the coverages any newly sent pass disclosed. What the answers teach
    about each payer is recorded in the same transaction.
    """
    run = session.get(EligibilityRefreshRunRow, run_id)
    if run is None:
        raise RefreshRunNotFoundError(run_id)
    if run.status not in OPEN_RUN_STATUSES:
        return run.status, []
    _require_can_ask(deps)
    ctx = _ctx(session, deps, user, now, run_id, profiles)
    try:
        return _collect(ctx, run, delivered_as)
    finally:
        _record_learned(ctx)


def _record_learned(ctx: _Ctx) -> None:
    if ctx.learned:
        ctx.profiles.record(ctx.learned, ctx.now)
        ctx.learned.clear()


def _commit(ctx: _Ctx) -> None:
    """Commit mid-step with the payer counts of what is committed, so a retry never loses them."""
    _record_learned(ctx)
    ctx.session.commit()


def _collect(
    ctx: _Ctx, run: EligibilityRefreshRunRow, delivered_as: str | None
) -> tuple[str, list[Disclosure]]:
    session, deps, now, run_id = ctx.session, ctx.deps, ctx.now, run.id
    assert deps.client is not None  # noqa: S101 — _require_can_ask ran first
    pass_row = _passes(session, run_id)[-1]
    if pass_row.status == "planned":
        disclosed = _submit(ctx, run, pass_row)
        return ("failed" if run.status == "failed" else "waiting"), disclosed
    current_task = _split_retry(delivered_as)[0] == _collect_task_name(run_id, pass_row)
    if not current_task and pass_row.next_poll_at is not None and now < pass_row.next_poll_at:
        return "waiting", []

    items = _items(session, run_id)
    pending = {c.item_id: c for c in _checks(session, pass_row.id) if c.status == "pending"}
    batch_ids = list(pass_row.vendor_batch_ids)
    # A poll can page for longer than the database lets a transaction sit idle.
    _commit(ctx)
    polls = [deps.client.poll_eligibility_batch(batch_id) for batch_id in batch_ids]
    finished = all(poll.finished for poll in polls)
    for poll in polls:
        for result in poll.results:
            check = pending.pop(result.check_id, None)
            if check is not None:
                _record(ctx, check, items[check.item_id], pass_row, result)

    if not finished and now - pass_row.started_at < STALL_AFTER:
        pass_row.poll_attempts += 1
        pass_row.next_poll_at = now + timedelta(seconds=poll_delay_seconds(pass_row.poll_attempts))
        return "waiting", []
    if not finished:
        _fail_open_pass(session, run, pass_row, now, _STALLED)
        logger.warning(
            "eligibility_refresh_stalled run_id=%s pass=%s pending=%d",
            run_id,
            pass_row.pass_kind,
            len(pending),
        )
        return "failed", []
    for check in pending.values():
        _fail_unanswered(check, items[check.item_id], pass_row, _NO_ANSWER_TEXT)
    pass_row.status, pass_row.finished_at = "complete", now
    logger.info(
        "eligibility_refresh_pass_complete run_id=%s pass=%s completed=%d failed=%d",
        run_id,
        pass_row.pass_kind,
        pass_row.completed,
        pass_row.failed_count,
    )
    if pass_row.pass_kind == _PRIMARY:
        resolve_carveout_payers(deps, items, lambda: _commit(ctx))
    in_pass = {c.item_id for c in _checks(session, pass_row.id)}
    count_pass_end(ctx.learned, pass_row, (items[i] for i in in_pass), ctx.card)
    session.flush()
    disclosed = _run_plans(ctx, run, _plan(ctx, run_id))
    return run.status, disclosed
