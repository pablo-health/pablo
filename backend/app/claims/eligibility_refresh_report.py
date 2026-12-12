# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What the page reads about an eligibility refresh: the run's progress, and the
report on a settled run (each client, and what to do next).

Rows are read under the tenant session's patient-access policy, so the
report and its counts hold only the clients the reader may see. The page
writes the sentences; this returns the fields they come from. Nothing here
logs.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, get_args

from sqlalchemy import func, select

from ..db.eligibility_refresh_models import (
    OPEN_RUN_STATUSES,
    EligibilityRefreshCheckRow,
    EligibilityRefreshItemRow,
    EligibilityRefreshPassRow,
    EligibilityRefreshRunRow,
)
from ..db.models import PatientCoverageRow, PatientRow, PayerRow
from ..models.eligibility import EligibilitySummary
from ..models.eligibility_refresh import (
    PassKind,
    RefreshPassResponse,
    RefreshReportPayer,
    RefreshReportResponse,
    RefreshReportRow,
    RefreshRunResponse,
    ReportGroup,
)
from .eligibility import routing_payer_id
from .eligibility_refresh import _ANSWERING, RefreshRunOpenError, _passes

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_ORDER: tuple[ReportGroup, ...] = get_args(ReportGroup)
_NO_ANSWER = "no_answer"
_NOT_SENT = "not_sent"
_UNKNOWN_STATUS = "unknown_status"


def _same_plan(a: str, b: str) -> bool:
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


def _groups(
    item: EligibilityRefreshItemRow,
    summary: EligibilitySummary | None,
    answered_by: PassKind | None,
    plan_on_file: str | None,
) -> list[ReportGroup]:
    """Every group that applies to one client, in report order."""
    found: set[ReportGroup] = set()
    if item.status == "failed" or summary is None or summary.status in ("error", "unknown"):
        found.add("check_failed")
    if summary is not None and summary.status == "inactive":
        found.add("coverage_ended")
    active = summary is not None and summary.status == "active"
    # A carve-out pass's plan is the administrator's, not the card's.
    if (
        active
        and answered_by != "carveout"
        and summary is not None
        and summary.plan_name
        and plan_on_file
        and not _same_plan(summary.plan_name, plan_on_file)
    ):
        found.add("plan_changed")
    if item.carveout_name or (summary is not None and summary.carveout_administrator):
        found.add("carveout")
    if summary is not None and summary.requires_authorization:
        found.add("authorization")
    if active and "check_failed" not in found:
        found.add("active")
    return [g for g in _ORDER if g in found]


def _error_code(
    item: EligibilityRefreshItemRow,
    summary: EligibilitySummary | None,
    asked: EligibilityRefreshCheckRow | None,
) -> str | None:
    """``asked`` is the item's check in its latest primary or recheck pass, else its first."""
    # A stopped run fails its unsent checks as unanswered, and a refused recheck keeps
    # the older answer's code; either way the payer was never asked this time.
    if (asked is None or asked.batch_id is None) and (
        item.error_code in (None, _NO_ANSWER) or (asked is not None and asked.status == "pending")
    ):
        return _NOT_SENT
    if item.error_code:
        return item.error_code
    if summary is None:
        return _NO_ANSWER
    if summary.status == "unknown":
        return _UNKNOWN_STATUS
    return None


def _row(
    item: EligibilityRefreshItemRow,
    patient: PatientRow,
    plan_on_file: str | None,
    answered: EligibilityRefreshPassRow | None,
    asked: EligibilityRefreshCheckRow | None,
) -> RefreshReportRow:
    summary = EligibilitySummary.model_validate(item.summary) if item.summary else None
    kind: PassKind | None = answered.pass_kind if answered else None  # type: ignore[assignment]  # CHECK constraint
    groups = _groups(item, summary, kind, plan_on_file)
    carveout = item.carveout_name or (
        summary.carveout_administrator.name if summary and summary.carveout_administrator else None
    )
    return RefreshReportRow(
        patient_id=str(patient.id),
        first_name=patient.first_name,
        last_name=patient.last_name,
        group=groups[0],
        also=[g for g in groups[1:] if g != "active"],
        answered_by=kind,
        answered_service_type=answered.service_type if answered else None,
        checked_at=summary.checked_at if summary else None,
        plan_name=summary.plan_name if summary else None,
        plan_on_file=plan_on_file,
        copay_cents=summary.copay_cents if summary else None,
        coinsurance_pct=summary.coinsurance_pct if summary else None,
        deductible_remaining_cents=summary.deductible_remaining_cents if summary else None,
        carveout_name=carveout,
        error_code=_error_code(item, summary, asked),
        error_detail=item.error_text,
    )


def report_view(session: Session, run_id: str) -> RefreshReportResponse | None:
    """The report, or ``None`` for no such run; :class:`RefreshRunOpenError` while it runs."""
    run = session.get(EligibilityRefreshRunRow, run_id)
    if run is None:
        return None
    if run.status in OPEN_RUN_STATUSES:
        raise RefreshRunOpenError(run_id)
    passes = {
        p.id: p
        for p in session.scalars(
            select(EligibilityRefreshPassRow).where(EligibilityRefreshPassRow.run_id == run_id)
        )
    }
    found = session.execute(
        select(EligibilityRefreshItemRow, PatientRow, PatientCoverageRow.plan_name, PayerRow)
        .join(PatientRow, PatientRow.id == EligibilityRefreshItemRow.patient_id)
        .outerjoin(
            PatientCoverageRow, PatientCoverageRow.id == EligibilityRefreshItemRow.coverage_id
        )
        .outerjoin(PayerRow, PayerRow.id == PatientCoverageRow.payer_id)
        .where(EligibilityRefreshItemRow.run_id == run_id)
        .order_by(PatientRow.last_name_lower, PatientRow.first_name_lower, PatientRow.id)
    ).all()
    checks = session.scalars(
        select(EligibilityRefreshCheckRow)
        .join(
            EligibilityRefreshItemRow,
            EligibilityRefreshItemRow.id == EligibilityRefreshCheckRow.item_id,
        )
        .where(EligibilityRefreshItemRow.run_id == run_id)
    ).all()
    asked: dict[str, EligibilityRefreshCheckRow] = {}
    for check in sorted(checks, key=lambda c: passes[c.pass_id].ordinal):
        # A known carve-out's first check went straight to the administrator.
        if passes[check.pass_id].pass_kind in _ANSWERING or check.item_id not in asked:
            asked[check.item_id] = check
    rows = [
        _row(item, patient, plan, passes.get(item.answered_by_pass_id or ""), asked.get(item.id))
        for item, patient, plan, _ in found
    ]
    payers = {
        payer_id: RefreshReportPayer(payer_id=payer_id, name=payer.name)
        for *_, payer in found
        if payer is not None and (payer_id := routing_payer_id(payer))
    }
    rows.sort(key=lambda r: _ORDER.index(r.group))
    return RefreshReportResponse(
        run_id=run.id,
        started_at=run.started_at,
        finished_at=run.finished_at,
        clients_checked=len(rows),
        check_count=sum(1 for c in checks if c.batch_id is not None),
        needs_action=sum(1 for r in rows if r.group != "active"),
        rows=rows,
        payers=sorted(payers.values(), key=lambda p: p.name.casefold()),
    )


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


def latest_run_id(session: Session) -> str | None:
    """The practice's most recently started run."""
    return session.scalar(
        select(EligibilityRefreshRunRow.id)
        .order_by(EligibilityRefreshRunRow.started_at.desc())
        .limit(1)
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
