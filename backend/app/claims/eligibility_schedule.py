# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Scheduled eligibility checks before a booked visit, when the answer is stale.

The claims pipeline calls :func:`queue_due_checks` once per clinician per
pass. It queues each due coverage onto the same task the save hook uses,
with trigger ``"scheduled"``, and stamps ``scheduled_check_at`` first so a
coverage the payer never answers is tried once a week, not every pass. The
check job drops a scheduled check whose client no longer has a visit
(:func:`has_upcoming_visit`).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import func, or_, select, update

from ..away.service import clinician_zone
from ..db.eligibility_refresh_models import (
    OPEN_RUN_STATUSES,
    EligibilityRefreshPassRow,
    EligibilityRefreshRunRow,
)
from ..db.models import AppointmentRow, PatientClinicianRow, PatientCoverageRow, PatientRow
from ..models.enums import ClinicianRole
from ..repositories.postgres._grants import grant_in_force
from ..scheduling_engine.models.appointment import AppointmentStatus
from ..scheduling_engine.services.business_days import is_business_day, local_date
from .eligibility import schedule_eligibility_check
from .eligibility_refresh import STALL_AFTER

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import tzinfo

    from sqlalchemy import ColumnElement
    from sqlalchemy.orm import Session

    from ..models.eligibility import EligibilityTrigger

logger = logging.getLogger(__name__)

MAX_ANSWER_AGE = timedelta(days=60)
WINDOW_BUSINESS_DAYS = 3
# Three business days back never span more than ten calendar days, holidays included.
CANDIDATE_HORIZON = timedelta(days=10)
RETRY_AFTER = timedelta(days=7)
DEFAULT_LIMIT = 25
# Noon UTC on Jan 1 is Jan 1 in every US time zone (02:00 in Hawaii), so a payer
# answering for its own today has moved to the new plan year by then.
NEW_YEAR_HOUR_UTC = 12


def year_start(now: datetime) -> datetime:
    """The latest new-year boundary at or before ``now``: Jan 1, 12:00 UTC."""
    start = datetime(now.year, 1, 1, NEW_YEAR_HOUR_UTC, tzinfo=UTC)
    return start if start <= now else start.replace(year=now.year - 1)


def window_start(visit_at: datetime, zone: tzinfo) -> datetime:
    """When a visit's check may go: 00:00 in ``zone`` on the 3rd business day before
    the visit's date, but never before the visit's plan year begins."""
    day = local_date(visit_at, zone)
    for _ in range(WINDOW_BUSINESS_DAYS):
        day -= timedelta(days=1)
        while not is_business_day(day):
            day -= timedelta(days=1)
    return max(datetime.combine(day, time(), tzinfo=zone), year_start(visit_at))


def _stale(verified_at: datetime | None, visit_at: datetime, now: datetime) -> bool:
    return (
        verified_at is None
        or verified_at < year_start(visit_at)
        or verified_at < now - MAX_ANSWER_AGE
    )


def _confirmed_after(now: datetime) -> list[ColumnElement[bool]]:
    return [
        AppointmentRow.status == AppointmentStatus.CONFIRMED.value,
        AppointmentRow.start_at > now,
    ]


def queue_due_checks(  # noqa: PLR0913 — the session, whose clients, the clock and the queue
    session: Session,
    user_id: str,
    *,
    now: datetime,
    commit: Callable[[], None],
    limit: int = DEFAULT_LIMIT,
    schedule: Callable[[str, str, EligibilityTrigger], None] = schedule_eligibility_check,
) -> int:
    """Queue a check for each due coverage of ``user_id``'s own clients; returns how many.

    Due: active coverage of an active client who is not self-pay, whose soonest
    confirmed visit's :func:`window_start` has come, answered never, before
    the visit's plan year or over 60 days ago, and not queued in the last 7
    days (since the year's start). Soonest visit first.
    """
    visit = (
        select(
            AppointmentRow.patient_id.label("patient_id"),
            func.min(AppointmentRow.start_at).label("start_at"),
        )
        .where(*_confirmed_after(now))
        .group_by(AppointmentRow.patient_id)
        .subquery()
    )
    candidates = session.execute(
        select(PatientCoverageRow.id, PatientCoverageRow.verified_at, visit.c.start_at)
        .join(PatientRow, PatientRow.id == PatientCoverageRow.patient_id)
        .join(PatientClinicianRow, PatientClinicianRow.patient_id == PatientRow.id)
        .join(visit, visit.c.patient_id == PatientRow.id)
        .where(
            PatientClinicianRow.user_id == user_id,
            PatientClinicianRow.role == ClinicianRole.PRIMARY.value,
            grant_in_force(),
            PatientRow.status == "active",
            PatientRow.deleted_at.is_(None),
            PatientRow.pays_without_insurance.is_not(True),
            PatientCoverageRow.active.is_(True),
            visit.c.start_at <= now + CANDIDATE_HORIZON,
            or_(
                PatientCoverageRow.scheduled_check_at.is_(None),
                PatientCoverageRow.scheduled_check_at < max(year_start(now), now - RETRY_AFTER),
            ),
        )
        .order_by(visit.c.start_at, PatientCoverageRow.id)
    ).all()
    zone = clinician_zone(session, user_id) if candidates else UTC
    due = [
        coverage_id
        for coverage_id, verified_at, visit_at in candidates
        if now >= window_start(visit_at, zone) and _stale(verified_at, visit_at, now)
    ][:limit]
    if not due:
        return 0
    session.execute(
        update(PatientCoverageRow)
        .where(PatientCoverageRow.id.in_(due))
        .values(scheduled_check_at=now)
    )
    # Stamped before queuing: a lost enqueue waits a week, never sends twice.
    commit()
    for coverage_id in due:
        schedule(coverage_id, user_id, "scheduled")
    logger.info("eligibility_scheduled_queued count=%d", len(due))
    return len(due)


def has_upcoming_visit(session: Session, coverage_id: str, now: datetime) -> bool:
    """Whether the coverage's client still has a confirmed visit after ``now``."""
    return (
        session.scalar(
            select(AppointmentRow.id)
            .join(PatientCoverageRow, PatientCoverageRow.patient_id == AppointmentRow.patient_id)
            .where(PatientCoverageRow.id == coverage_id, *_confirmed_after(now))
            .limit(1)
        )
        is not None
    )


def refresh_in_progress(session: Session, now: datetime) -> bool:
    """Whether a refresh run is open and its last pass is younger than ``STALL_AFTER``.

    Reads only: closing a stalled run reads its items under the caller's client
    grants, so that stays with the refresh's own paths.
    """
    last_pass = session.scalar(
        select(func.max(EligibilityRefreshPassRow.started_at))
        .join(
            EligibilityRefreshRunRow,
            EligibilityRefreshRunRow.id == EligibilityRefreshPassRow.run_id,
        )
        .where(EligibilityRefreshRunRow.status.in_(OPEN_RUN_STATUSES))
    )
    return last_pass is not None and now - last_pass < STALL_AFTER
