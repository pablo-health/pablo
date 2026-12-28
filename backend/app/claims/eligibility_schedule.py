# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Scheduled eligibility re-checks: once in each new year, and when an answer is 90 days old.

The claims pipeline calls :func:`queue_due_checks` once per clinician per
pass. It queues each due coverage onto the same task the save hook uses,
with trigger ``"scheduled"``, and stamps ``scheduled_check_at`` first so a
coverage the payer never answers is tried once a week, not every pass.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import func, or_, select, update

from ..db.eligibility_refresh_models import (
    OPEN_RUN_STATUSES,
    EligibilityRefreshPassRow,
    EligibilityRefreshRunRow,
)
from ..db.models import PatientClinicianRow, PatientCoverageRow, PatientRow
from ..models.enums import ClinicianRole
from ..repositories.postgres._grants import grant_in_force
from .eligibility import schedule_eligibility_check
from .eligibility_refresh import STALL_AFTER

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from ..models.eligibility import EligibilityTrigger

logger = logging.getLogger(__name__)

MAX_ANSWER_AGE = timedelta(days=90)
RETRY_AFTER = timedelta(days=7)
DEFAULT_LIMIT = 25
# Noon UTC on Jan 1 is Jan 1 in every US time zone (02:00 in Hawaii), so a payer
# answering for its own today has moved to the new plan year by then.
NEW_YEAR_HOUR_UTC = 12


def year_start(now: datetime) -> datetime:
    """The latest new-year boundary at or before ``now``: Jan 1, 12:00 UTC."""
    start = datetime(now.year, 1, 1, NEW_YEAR_HOUR_UTC, tzinfo=UTC)
    return start if start <= now else start.replace(year=now.year - 1)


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

    Due: active coverage of an active client, last answered before this year
    began (:func:`year_start`) or more than 90 days ago, and not queued since
    the later of 7 days ago and the year's start. A coverage never answered is
    left alone; saving it already asked.
    """
    this_year = year_start(now)
    answered_before = max(this_year, now - MAX_ANSWER_AGE)
    due = session.scalars(
        select(PatientCoverageRow.id)
        .join(PatientRow, PatientRow.id == PatientCoverageRow.patient_id)
        .join(PatientClinicianRow, PatientClinicianRow.patient_id == PatientRow.id)
        .where(
            PatientClinicianRow.user_id == user_id,
            PatientClinicianRow.role == ClinicianRole.PRIMARY.value,
            grant_in_force(),
            PatientRow.status == "active",
            PatientRow.deleted_at.is_(None),
            PatientCoverageRow.active.is_(True),
            PatientCoverageRow.verified_at < answered_before,
            or_(
                PatientCoverageRow.scheduled_check_at.is_(None),
                PatientCoverageRow.scheduled_check_at < max(this_year, now - RETRY_AFTER),
            ),
        )
        .order_by(PatientCoverageRow.verified_at)
        .limit(limit)
    ).all()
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
