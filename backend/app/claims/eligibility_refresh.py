# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The eligibility refresh: every active client with coverage, checked in passes.

A run starts with one primary pass (service type ``MH``) over every active
client with active coverage the starting admin can see. When a pass
completes, :func:`plan_next_pass` picks the next from the answers so far: a
carve-out pass to the behavioral administrator a 271 named, then the
service types not used yet for answers that came back thin. A recheck is a
pass the practice asks for after fixing data on failed items.

Each check a pass sends is a row keyed on (pass, item); a check is sent at
most once, so resuming a pass never sends or counts an item twice. A 271
that answers a client goes on the coverage row, as a single check's does.

Logging: run id, pass kind, counts and outcome. Never a member id, a name,
a date of birth or a 271.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy import func, select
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
    RefreshPassResponse,
    RefreshRunResponse,
)
from .clearinghouse import ClearinghouseError, describe_error
from .eligibility import (
    EligibilityNotPossibleError,
    build_270,
    reject_disposition,
    summarize_271,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from sqlalchemy.orm import Session

    from ..models import User
    from ..models.claims_transport import (
        EligibilityDependent,
        EligibilityRequest,
        EligibilityResponse,
        EligibilitySubscriber,
    )
    from ..models.coverage import PatientCoverage, Payer
    from .eligibility import EligibilityDeps

logger = logging.getLogger(__name__)

COLLECT_JOB_PATH = "/api/internal/jobs/collect-eligibility-refresh"
STALL_AFTER = timedelta(hours=24)
INVALID_REQUEST = "invalid_request"
NO_ANSWER = "no_answer"
_PRIMARY: PassKind = "primary"
_PRIMARY_SERVICE_TYPE = "MH"
#: The passes after the primary one, in order; each runs only if an item qualifies.
_FOLLOW_UPS: tuple[tuple[PassKind, str], ...] = (
    ("carveout", "MH"),
    ("service_type", "CF"),
    ("service_type", "A6"),
)
_POLL_FIRST_SECONDS = 120.0
_POLL_MAX_SECONDS = 3600.0
_PAYER_ID_QUALIFIER = "PI"
_YYYYMMDD = 8


class RefreshRunOpenError(Exception):
    """The practice already has a run open; one at a time."""


class RefreshRunNotFoundError(Exception):
    pass


class NothingToRecheckError(Exception):
    """No item in the run failed for a reason the practice can fix."""


@dataclass(frozen=True, slots=True)
class _Ctx:
    """What every step of a run needs: the tenant session, the check's deps, who, when."""

    session: Session
    deps: EligibilityDeps
    user: User
    now: datetime


# ---------------------------------------------------------------------------
# Before a check is sent
# ---------------------------------------------------------------------------


def batch_problem(req: EligibilityRequest) -> str | None:
    """Why the vendor would refuse this check, or ``None``.

    One refused check refuses its whole batch, so a check with a problem is
    recorded failed and never sent.
    """
    people: list[EligibilitySubscriber | EligibilityDependent] = [
        req.subscriber,
        *(req.dependents or []),
    ]
    if not req.tradingPartnerServiceId:
        return "The payer has no electronic payer id."
    if not req.subscriber.memberId.strip():
        return "The member id is missing."
    for person in people:
        if not (person.firstName or "").strip() or not (person.lastName or "").strip():
            return "A first and last name are needed."
        dob = person.dateOfBirth or ""
        if len(dob) != _YYYYMMDD or not dob.isdigit():
            return "A date of birth is needed."
        if person.gender not in (None, "M", "F"):
            return "Sex can only be sent as M or F."
    return None


def _for_batch(req: EligibilityRequest, service_type: str) -> EligibilityRequest:
    """The single check's inquiry, asked about ``service_type``, with no ``U`` sex.

    Sex is optional on the wire and the batch accepts only M or F, so an
    unspecified sex is left off rather than failing the check.
    """
    subscriber = req.subscriber.model_copy(
        update={"gender": req.subscriber.gender if req.subscriber.gender != "U" else None}
    )
    dependents = [
        d.model_copy(update={"gender": d.gender if d.gender != "U" else None})
        for d in req.dependents or []
    ]
    encounter = {"serviceTypeCodes": [service_type]}
    return req.model_copy(
        update={
            "subscriber": subscriber,
            "dependents": dependents or None,
            "encounter": req.encounter.model_copy(update=encounter) if req.encounter else None,
        }
    )


# ---------------------------------------------------------------------------
# Which pass comes next
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ItemState:
    id: str
    status: str
    summary: EligibilitySummary | None
    carveout_payer_id: str | None


@dataclass(frozen=True, slots=True)
class PassState:
    kind: PassKind
    service_type: str
    item_ids: frozenset[str]


@dataclass(frozen=True, slots=True)
class PassPlan:
    kind: PassKind
    service_type: str
    item_ids: tuple[str, ...]


def is_thin(summary: EligibilitySummary) -> bool:
    """Active, but with no copay, coinsurance or deductible to show."""
    return summary.status == "active" and (
        summary.copay_cents is None
        and summary.coinsurance_pct is None
        and summary.deductible_remaining_cents is None
    )


def _qualifies(item: ItemState, kind: PassKind, previous: PassState | None) -> bool:
    if item.status != "done" or item.summary is None:
        return False
    if kind == "carveout":
        return item.carveout_payer_id is not None
    unreachable_carveout = (
        item.summary.carveout_administrator is not None and item.carveout_payer_id is None
    )
    if unreachable_carveout or not is_thin(item.summary):
        return False
    return previous is None or previous.kind != "service_type" or item.id in previous.item_ids


def plan_next_pass(items: Sequence[ItemState], passes: Sequence[PassState]) -> PassPlan | None:
    """The next pass for a run, or ``None`` when the run is done.

    The one place a pass is chosen, so a per-payer profile can change the
    choice without reshaping the run. A recheck is the last pass of a run.
    """
    if not passes:
        return PassPlan("primary", _PRIMARY_SERVICE_TYPE, tuple(i.id for i in items))
    last = passes[-1]
    if last.kind == "recheck":
        return None
    done = {(p.kind, p.service_type) for p in passes}
    start = max((n + 1 for n, stage in enumerate(_FOLLOW_UPS) if stage in done), default=0)
    previous_service_type = last if last.kind == "service_type" else None
    for kind, service_type in _FOLLOW_UPS[start:]:
        ids = tuple(i.id for i in items if _qualifies(i, kind, previous_service_type))
        if ids:
            return PassPlan(kind, service_type, ids)
    return None


def poll_delay_seconds(attempt: int) -> float:
    """Wait before poll ``attempt`` (0-based): two minutes, doubling, capped at an hour."""
    return min(_POLL_FIRST_SECONDS * float(2**attempt), _POLL_MAX_SECONDS)


# ---------------------------------------------------------------------------
# Running it
# ---------------------------------------------------------------------------


def _open_run(session: Session) -> EligibilityRefreshRunRow | None:
    return session.scalars(
        select(EligibilityRefreshRunRow).where(
            EligibilityRefreshRunRow.status.in_(OPEN_RUN_STATUSES)
        )
    ).first()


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
    req = _for_batch(build_270(coverage, payer, patient, deps.identity), service_type)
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
    if pass_row.pass_kind in ("primary", "recheck"):
        item.status, item.error_code, item.error_text = "failed", code, text


def _submit(
    ctx: _Ctx, run: EligibilityRefreshRunRow, pass_row: EligibilityRefreshPassRow
) -> list[PatientCoverage]:
    """Send every check of the pass not sent yet; returns the coverages disclosed."""
    session, deps, user, now = ctx.session, ctx.deps, ctx.user, ctx.now
    assert deps.client is not None  # noqa: S101 — _require_can_ask ran first
    items = _items(session, run.id)
    payers = {p.id: p for p in deps.payers.list()}
    ready: list[tuple[EligibilityRefreshCheckRow, BatchCheck, PatientCoverage]] = []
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
        ready.append((check, BatchCheck(check_id=item.id, request=req), coverage))

    disclosed: list[PatientCoverage] = []
    pass_row.status = "submitted"
    for start in range(0, len(ready), BATCH_LIMIT):
        chunk = ready[start : start + BATCH_LIMIT]
        name = f"{run.id}-{pass_row.ordinal}-{len(pass_row.vendor_batch_ids)}"
        try:
            batch_id = deps.client.submit_eligibility_batch([c for _, c, _ in chunk], name=name)
        except ClearinghouseError as exc:
            logger.warning(
                "eligibility_refresh_submit_failed run_id=%s pass=%s %s",
                run.id,
                pass_row.pass_kind,
                describe_error(exc),
            )
            _finish(run, pass_row, "failed", now)
            return disclosed
        for check, _, coverage in chunk:
            check.batch_id = batch_id
            disclosed.append(coverage)
        pass_row.vendor_batch_ids = [*pass_row.vendor_batch_ids, batch_id]
        pass_row.submitted += len(chunk)
        run.check_count += len(chunk)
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


def _finish(
    run: EligibilityRefreshRunRow,
    pass_row: EligibilityRefreshPassRow | None,
    status: str,
    now: datetime,
) -> None:
    if pass_row is not None:
        pass_row.status, pass_row.finished_at = status, now
    run.status, run.finished_at = status, now


def _run_plans(
    ctx: _Ctx, run: EligibilityRefreshRunRow, plan: PassPlan | None
) -> list[PatientCoverage]:
    """Open and send passes until one has checks out, or the run is done."""
    session, now = ctx.session, ctx.now
    disclosed: list[PatientCoverage] = []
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
        if pass_row.status == "failed" or pass_row.submitted:
            return disclosed
        pass_row.status, pass_row.finished_at = "complete", now
        plan = _plan(session, run.id)
    _finish(run, None, "complete", now)
    logger.info("eligibility_refresh_finished run_id=%s checks=%d", run.id, run.check_count)
    return disclosed


def _plan(session: Session, run_id: str) -> PassPlan | None:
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
    item_states = [
        ItemState(
            i.id,
            i.status,
            EligibilitySummary.model_validate(i.summary) if i.summary else None,
            i.carveout_payer_id,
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
    session: Session, deps: EligibilityDeps, user: User, now: datetime
) -> tuple[EligibilityRefreshRunRow, list[PatientCoverage]]:
    """Create a run over every active client with active coverage and send pass 1.

    Raises :class:`RefreshRunOpenError` when a run is already open and
    :class:`EligibilityNotPossibleError` when the practice cannot ask yet.
    """
    _require_can_ask(deps)
    if _open_run(session) is not None:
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
    disclosed = _run_plans(_Ctx(session, deps, user, now), run, _plan(session, run.id))
    return run, disclosed


def recheck(
    session: Session, deps: EligibilityDeps, user: User, run_id: str, now: datetime
) -> tuple[EligibilityRefreshRunRow, list[PatientCoverage]]:
    """Re-run the items that failed for a reason the practice can fix, as a new pass."""
    _require_can_ask(deps)
    run = session.get(EligibilityRefreshRunRow, run_id)
    if run is None:
        raise RefreshRunNotFoundError(run_id)
    if _open_run(session) is not None:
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
    plan = PassPlan("recheck", _PRIMARY_SERVICE_TYPE, tuple(i.id for i in fixable))
    return run, _run_plans(_Ctx(session, deps, user, now), run, plan)


# ---------------------------------------------------------------------------
# Collecting
# ---------------------------------------------------------------------------


def _administrator_member_id(response: EligibilityResponse, name: str) -> str | None:
    """The client's member id with the administrator, when the 271 gave one."""
    for line in response.benefitsInformation:
        for entity in [*line.benefitsRelatedEntities, line.benefitsRelatedEntity]:
            if (
                entity is not None
                and entity.entityName == name
                and entity.entityIdentification != _PAYER_ID_QUALIFIER
                and entity.entityIdentificationValue
            ):
                return entity.entityIdentificationValue
    return None


def _record(
    ctx: _Ctx,
    check: EligibilityRefreshCheckRow,
    item: EligibilityRefreshItemRow,
    pass_row: EligibilityRefreshPassRow,
    result: BatchCheckResult,
) -> None:
    deps, now = ctx.deps, ctx.now
    response = result.response
    if response is None:
        _fail_check(check, item, pass_row, result.failure or NO_ANSWER, "No answer from the payer.")
        return
    summary = summarize_271(response, checked_at=now)
    if response.errors:
        check.status = "failed"
        pass_row.failed_count += 1
    else:
        check.status = "done"
        pass_row.completed += 1
    answers_client = pass_row.pass_kind in ("primary", "recheck") or (
        not response.errors and not is_thin(summary)
    )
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
    if pass_row.pass_kind == _PRIMARY and administrator is not None:
        item.carveout_name = administrator.name
        item.carveout_payer_id = administrator.payer_id
        item.carveout_member_id = _administrator_member_id(response, administrator.name)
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


def _resolve_carveout_payers(
    deps: EligibilityDeps, items: dict[str, EligibilityRefreshItemRow]
) -> None:
    """Find the administrator's payer id by name, for carve-outs the 271 gave no id for."""
    assert deps.client is not None  # noqa: S101 — _require_can_ask ran first
    found: dict[str, str | None] = {}
    for item in items.values():
        name = item.carveout_name
        if name is None or item.carveout_payer_id is not None or item.status != "done":
            continue
        if name not in found:
            hits = deps.client.search_payers(name)
            found[name] = next(
                (
                    hit.primaryPayerId
                    for hit in hits
                    if hit.transactionSupport.get("eligibilityCheck") != "NOT_SUPPORTED"
                ),
                None,
            )
        item.carveout_payer_id = found[name]


def collect(
    session: Session, deps: EligibilityDeps, user: User, run_id: str, now: datetime
) -> tuple[str, list[PatientCoverage]]:
    """Poll the open pass, record what finished, and move the run on.

    Returns the run's state (``waiting`` while its pass is still running)
    and the coverages any newly sent pass disclosed.
    """
    run = session.get(EligibilityRefreshRunRow, run_id)
    if run is None:
        raise RefreshRunNotFoundError(run_id)
    if run.status not in OPEN_RUN_STATUSES:
        return run.status, []
    _require_can_ask(deps)
    assert deps.client is not None  # noqa: S101 — checked just above
    ctx = _Ctx(session, deps, user, now)
    pass_row = _passes(session, run_id)[-1]
    if pass_row.status == "planned":
        disclosed = _submit(ctx, run, pass_row)
        return ("failed" if run.status == "failed" else "waiting"), disclosed
    if pass_row.next_poll_at is not None and now < pass_row.next_poll_at:
        return "waiting", []

    items = _items(session, run_id)
    pending = {c.item_id: c for c in _checks(session, pass_row.id) if c.status == "pending"}
    finished = True
    for batch_id in pass_row.vendor_batch_ids:
        poll = deps.client.poll_eligibility_batch(batch_id)
        finished = finished and poll.finished
        for result in poll.results:
            check = pending.pop(result.check_id, None)
            if check is not None:
                _record(ctx, check, items[check.item_id], pass_row, result)

    if not finished and now - pass_row.started_at < STALL_AFTER:
        pass_row.poll_attempts += 1
        pass_row.next_poll_at = now + timedelta(seconds=poll_delay_seconds(pass_row.poll_attempts))
        return "waiting", []
    reason = "No answer within 24 hours." if not finished else "No answer from the payer."
    for check in pending.values():
        _fail_check(check, items[check.item_id], pass_row, NO_ANSWER, reason)
    if not finished:
        _finish(run, pass_row, "failed", now)
        logger.warning(
            "eligibility_refresh_stalled run_id=%s pass=%s pending=%d",
            run_id,
            pass_row.pass_kind,
            len(pending),
        )
        return "failed", []
    pass_row.status, pass_row.finished_at = "complete", now
    logger.info(
        "eligibility_refresh_pass_complete run_id=%s pass=%s completed=%d failed=%d",
        run_id,
        pass_row.pass_kind,
        pass_row.completed,
        pass_row.failed_count,
    )
    if pass_row.pass_kind == _PRIMARY:
        _resolve_carveout_payers(deps, items)
    session.flush()
    disclosed = _run_plans(ctx, run, _plan(session, run_id))
    return run.status, disclosed


def run_view(session: Session, run_id: str) -> RefreshRunResponse | None:
    """The run and its passes, with progress counts; ``None`` for no such run."""
    run = session.get(EligibilityRefreshRunRow, run_id)
    if run is None:
        return None
    return RefreshRunResponse(
        id=run.id,
        status=run.status,
        total=run.total,
        check_count=run.check_count,
        started_at=run.started_at,
        finished_at=run.finished_at,
        passes=[
            RefreshPassResponse(
                pass_kind=p.pass_kind,  # type: ignore[arg-type]  # CHECK constraint
                service_type=p.service_type,
                ordinal=p.ordinal,
                status=p.status,
                check_count=p.submitted,
                completed=p.completed,
                failed=p.failed_count,
                pending=_pending(session, p.id),
                started_at=p.started_at,
                finished_at=p.finished_at,
            )
            for p in _passes(session, run_id)
        ],
    )


def _pending(session: Session, pass_id: str) -> int:
    return (
        session.scalar(
            select(func.count())
            .select_from(EligibilityRefreshCheckRow)
            .where(
                EligibilityRefreshCheckRow.pass_id == pass_id,
                EligibilityRefreshCheckRow.status == "pending",
            )
        )
        or 0
    )
