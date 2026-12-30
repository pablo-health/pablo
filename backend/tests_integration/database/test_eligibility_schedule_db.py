# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Scheduled eligibility checks on real Postgres: due before a visit, or the stage stands down.

Runs as the clinician on a tenant session with their principal armed, so the
client grant decides which coverages the stage can see, as in a pipeline pass.

Run: ``make test-integration``.
"""

from __future__ import annotations

import itertools
import os
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text
from tests.patient_seeds import seed_patient

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Engine
    from sqlalchemy.orm import Session

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_CLINICIAN = "5e7b4e2c-ad40-5dbf-9fa0-af6d9e5e5e05"
_COLLEAGUE = "6f8c5f3d-be51-5ec0-8fb1-b07eaf6f6f06"
# Wednesday; the default visit is Monday 2027-03-15 10:00 in New York, the default
# calendar zone, so its window opened at 00:00 New York today (05:00 UTC).
NOW = datetime(2027, 3, 10, 15, 0, tzinfo=UTC)
VISIT = datetime(2027, 3, 15, 14, 0, tzinfo=UTC)
WINDOW_OPENS = datetime(2027, 3, 10, 5, 0, tzinfo=UTC)
STALE = NOW - timedelta(days=61)


@pytest.fixture
def as_clinician(engine: Engine) -> Iterator[Any]:
    """A fresh practice schema, and a way to open sessions in it armed as a clinician."""
    from app.db import _current_tenant_schema, _current_user_id, arm_current_user_id
    from app.db.provisioning import create_practice_schema
    from sqlalchemy.orm import Session as OrmSession

    schema = f"practice_test_elig_sched_{uuid.uuid4().hex[:8]}"
    create_practice_schema(engine, schema)
    sessions: list[Session] = []
    schema_token = _current_tenant_schema.set(schema)

    def open_as(user_id: str) -> Session:
        _current_user_id.set(user_id)
        session = OrmSession(bind=engine)
        session.execute(text(f"SET search_path = {schema}, platform, public"))
        arm_current_user_id(session, user_id)
        sessions.append(session)
        return session

    try:
        yield open_as
    finally:
        for session in sessions:
            session.close()
        _current_user_id.set(None)
        _current_tenant_schema.reset(schema_token)
        with engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            conn.commit()


_SECONDS = itertools.count()


def _visit(session: Session, user_id: str, patient_id: str, start: datetime, status: str) -> None:
    # A second apart: one clinician's live appointments may not overlap.
    start += timedelta(seconds=next(_SECONDS) % 3600)
    session.execute(
        text(
            "INSERT INTO appointments (id, user_id, patient_id, title, start_at, end_at, "
            "duration_minutes, status, session_type, is_exception, reminder_24h_sent, "
            "reminder_1h_sent, created_at) VALUES (CAST(:id AS uuid), CAST(:u AS uuid), "
            "CAST(:p AS uuid), 'Session', :start, :start + interval '1 second', 1, "
            ":status, 'individual', false, false, false, :start)"
        ),
        {"id": str(uuid.uuid4()), "u": user_id, "p": patient_id, "start": start, "status": status},
    )
    session.commit()


def _coverage(
    session: Session,
    user_id: str,
    verified_at: datetime | None = STALE,
    *,
    visit: datetime | None = VISIT,
    visit_status: str = "confirmed",
    scheduled_check_at: datetime | None = None,
    status: str = "active",
    active: bool = True,
    deleted: bool = False,
    pays_without_insurance: bool | None = None,
    last_271: dict[str, Any] | None = None,
) -> str:
    from app.db.models import PatientCoverageRow, PayerRow
    from app.repositories.postgres.patient import PostgresPatientRepository

    repo = PostgresPatientRepository(session)
    patient_id = seed_patient(
        repo, user_id, status=status, pays_without_insurance=pays_without_insurance
    ).id
    if deleted:
        repo.delete(patient_id, user_id)
    payer = PayerRow(
        id=str(uuid.uuid4()),
        name="Aetna",
        payer_id=f"TEST{uuid.uuid4().hex[:6].upper()}",
        enrollment_status="none",
        created_at=NOW,
        updated_at=NOW,
    )
    session.add(payer)
    session.flush()
    row = PatientCoverageRow(
        id=str(uuid.uuid4()),
        patient_id=patient_id,
        payer_id=payer.id,
        member_id="W100",
        subscriber_relationship="self",
        active=active,
        verified_at=verified_at,
        last_271=last_271,
        scheduled_check_at=scheduled_check_at,
        created_at=NOW,
        updated_at=NOW,
    )
    session.add(row)
    session.commit()
    if visit is not None:
        _visit(session, user_id, patient_id, visit, visit_status)
    return row.id


def _ids(sent: Sent) -> list[str]:
    return [job[0] for job in sent]


Sent = list[tuple[str, str, str]]


def _queue(
    session: Session, user_id: str = _CLINICIAN, *, now: datetime = NOW, **kwargs: Any
) -> Sent:
    """Run the stage's query with a recording queue; returns what it sent."""
    from app.claims.eligibility_schedule import queue_due_checks

    sent: Sent = []
    queue_due_checks(
        session,
        user_id,
        now=now,
        commit=session.commit,
        schedule=lambda *job: sent.append(job),
        **kwargs,
    )
    return sent


def test_due_when_a_visits_window_opens_and_the_answer_is_over_60_days_old(
    as_clinician: Any,
) -> None:
    session = as_clinician(_CLINICIAN)
    due = _coverage(session, _CLINICIAN, WINDOW_OPENS - timedelta(days=61))
    _coverage(session, _CLINICIAN, WINDOW_OPENS - timedelta(days=59))
    _coverage(session, _CLINICIAN, WINDOW_OPENS - timedelta(days=60))  # not over 60

    assert _queue(session, now=WINDOW_OPENS - timedelta(minutes=1)) == []
    assert _queue(session, now=WINDOW_OPENS) == [(due, _CLINICIAN, "scheduled")]


def test_the_window_opens_at_midnight_in_the_clinicians_zone(as_clinician: Any) -> None:
    from app.db.platform_models import PlatformUserPreferencesRow

    pacific = str(uuid.uuid4())  # its own id: the preference row is platform-wide
    session = as_clinician(pacific)
    session.add(
        PlatformUserPreferencesRow(user_id=pacific, preferences={"timezone": "America/Los_Angeles"})
    )
    session.commit()
    try:
        due = _coverage(session, pacific, visit=datetime(2027, 3, 15, 17, 0, tzinfo=UTC))
        wednesday = datetime(2027, 3, 10, tzinfo=UTC)

        assert _queue(session, pacific, now=wednesday.replace(hour=7, minute=30)) == []
        assert _ids(_queue(session, pacific, now=wednesday.replace(hour=8))) == [due]
    finally:
        session.rollback()
        session.execute(
            text("DELETE FROM platform.user_preferences WHERE user_id = CAST(:u AS uuid)"),
            {"u": pacific},
        )
        session.commit()


def test_an_evening_visit_takes_its_date_in_the_clinicians_zone(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    # Monday 20:30 in New York is Tuesday in UTC; the window still opens Wednesday.
    due = _coverage(session, _CLINICIAN, visit=datetime(2027, 3, 16, 0, 30, tzinfo=UTC))

    assert _ids(_queue(session, now=WINDOW_OPENS)) == [due]


def test_a_recurring_client_is_checked_before_their_soonest_visit(as_clinician: Any) -> None:
    from app.db.models import PatientCoverageRow

    session = as_clinician(_CLINICIAN)
    due = _coverage(session, _CLINICIAN)
    patient_id = session.get(PatientCoverageRow, due).patient_id  # type: ignore[union-attr]
    for days in (4, 7, 14):
        _visit(session, _CLINICIAN, patient_id, VISIT + timedelta(days=days), "confirmed")

    assert _ids(_queue(session)) == [due]


def test_a_visit_booked_inside_the_window_is_due_on_the_next_pass(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    due = _coverage(session, _CLINICIAN, visit=datetime(2027, 3, 11, 14, 0, tzinfo=UTC))

    assert _ids(_queue(session)) == [due]


def test_no_check_in_the_plan_year_before_the_visits(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    monday = _coverage(
        session,
        _CLINICIAN,
        datetime(2026, 10, 20, tzinfo=UTC),
        visit=datetime(2027, 1, 4, 15, 0, tzinfo=UTC),
    )
    saturday = _coverage(
        session,
        _CLINICIAN,
        datetime(2026, 12, 20, tzinfo=UTC),
        visit=datetime(2027, 1, 2, 15, 0, tzinfo=UTC),
    )
    new_years_day = _coverage(
        session,
        _CLINICIAN,
        datetime(2026, 12, 28, tzinfo=UTC),
        visit=datetime(2027, 1, 1, 18, 0, tzinfo=UTC),
    )

    for day in (29, 30, 31):
        assert _queue(session, now=datetime(2026, 12, day, 18, 0, tzinfo=UTC)) == []
    assert _queue(session, now=datetime(2027, 1, 1, 11, 59, tzinfo=UTC)) == []
    assert _ids(_queue(session, now=datetime(2027, 1, 1, 12, 0, tzinfo=UTC))) == [
        new_years_day,
        saturday,
        monday,
    ]


def test_never_due_without_a_confirmed_visit_ahead_or_coverage_to_check(
    as_clinician: Any,
) -> None:
    session = as_clinician(_CLINICIAN)
    _coverage(session, _CLINICIAN, visit=None)
    _coverage(session, _CLINICIAN, NOW - timedelta(days=200), visit=None)
    _coverage(session, _CLINICIAN, visit_status="pending")
    _coverage(session, _CLINICIAN, visit_status="cancelled")
    _coverage(session, _CLINICIAN, visit=NOW - timedelta(hours=2))
    _coverage(session, _CLINICIAN, visit=NOW + timedelta(days=30))  # window not open
    _coverage(session, _CLINICIAN, active=False)  # a replaced plan
    _coverage(session, _CLINICIAN, pays_without_insurance=True)
    _coverage(session, _CLINICIAN, status="inactive")
    _coverage(session, _CLINICIAN, deleted=True)
    unknown = _coverage(session, _CLINICIAN, pays_without_insurance=None)
    insured = _coverage(session, _CLINICIAN, pays_without_insurance=False)
    never = _coverage(session, _CLINICIAN, None)

    assert sorted(_ids(_queue(session))) == sorted([unknown, insured, never])


def test_a_visit_with_a_colleague_counts(as_clinician: Any) -> None:
    from app.db.models import PatientClinicianRow, PatientCoverageRow

    session = as_clinician(_CLINICIAN)
    coverage_id = _coverage(session, _CLINICIAN, visit=None)
    patient_id = session.get(PatientCoverageRow, coverage_id).patient_id  # type: ignore[union-attr]
    colleague = as_clinician(_COLLEAGUE)
    colleague.add(
        PatientClinicianRow(
            patient_id=patient_id, user_id=_COLLEAGUE, role="co_treating", granted_by=_CLINICIAN
        )
    )
    colleague.commit()
    _visit(colleague, _COLLEAGUE, patient_id, VISIT, "confirmed")

    assert _ids(_queue(as_clinician(_CLINICIAN))) == [coverage_id]


def test_queued_this_week_waits_and_last_week_goes_again(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    _coverage(session, _CLINICIAN, scheduled_check_at=NOW - timedelta(days=3))
    retry = _coverage(session, _CLINICIAN, scheduled_check_at=NOW - timedelta(days=8))

    assert _ids(_queue(session)) == [retry]


def test_a_check_queued_late_in_december_does_not_hold_the_new_years(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    stamp = datetime(2026, 12, 30, tzinfo=UTC)
    visit = datetime(2027, 1, 5, 15, 0, tzinfo=UTC)
    held = _coverage(session, _CLINICIAN, stamp, scheduled_check_at=stamp, visit=visit)
    _coverage(  # queued after the year began: the week still holds
        session,
        _CLINICIAN,
        stamp,
        scheduled_check_at=datetime(2027, 1, 1, 12, 30, tzinfo=UTC),
        visit=visit,
    )

    assert _ids(_queue(session, now=datetime(2027, 1, 1, 13, 0, tzinfo=UTC))) == [held]


def test_a_queued_check_is_stamped_and_not_queued_twice(as_clinician: Any) -> None:
    from app.db.models import PatientCoverageRow

    session = as_clinician(_CLINICIAN)
    coverage_id = _coverage(session, _CLINICIAN)

    assert len(_queue(session)) == 1
    assert _queue(session) == []
    session.expire_all()
    assert session.get(PatientCoverageRow, coverage_id).scheduled_check_at == NOW  # type: ignore[union-attr]


def test_stamps_hold_when_the_queue_fails_partway(as_clinician: Any) -> None:
    from app.claims.eligibility_schedule import queue_due_checks
    from app.db.models import PatientCoverageRow
    from sqlalchemy import select

    session = as_clinician(_CLINICIAN)
    due = [_coverage(session, _CLINICIAN) for _ in range(2)]
    sent: Sent = []

    def flaky(*job: str) -> None:
        if sent:
            raise RuntimeError("queue unavailable")
        sent.append(job)

    with pytest.raises(RuntimeError):
        queue_due_checks(session, _CLINICIAN, now=NOW, commit=session.commit, schedule=flaky)
    session.rollback()

    fresh = as_clinician(_CLINICIAN)
    stamps = fresh.scalars(
        select(PatientCoverageRow.scheduled_check_at).where(PatientCoverageRow.id.in_(due))
    ).all()
    assert stamps == [NOW, NOW]
    assert _queue(fresh) == []


def test_soonest_visit_first_up_to_the_limit(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    _coverage(session, _CLINICIAN)
    soonest = _coverage(session, _CLINICIAN, visit=NOW + timedelta(hours=3))

    assert _ids(_queue(session, limit=1)) == [soonest]


def test_the_limit_counts_only_due_checks(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    _coverage(session, _CLINICIAN, NOW - timedelta(days=1), visit=NOW + timedelta(hours=3))
    stale = _coverage(session, _CLINICIAN)

    assert _ids(_queue(session, limit=1)) == [stale]


def test_a_client_the_clinician_only_co_treats_is_left_to_their_primary(
    as_clinician: Any,
) -> None:
    from app.db.models import PatientClinicianRow, PatientCoverageRow

    colleague = as_clinician(_COLLEAGUE)
    coverage_id = _coverage(colleague, _COLLEAGUE)
    patient_id = colleague.get(PatientCoverageRow, coverage_id).patient_id  # type: ignore[union-attr]
    session = as_clinician(_CLINICIAN)
    session.add(
        PatientClinicianRow(
            patient_id=patient_id, user_id=_CLINICIAN, role="co_treating", granted_by=_COLLEAGUE
        )
    )
    session.commit()

    assert _queue(session) == []
    assert _ids(_queue(colleague, _COLLEAGUE)) == [coverage_id]


@pytest.mark.parametrize(("status", "expected"), [("confirmed", True), ("cancelled", False)])
def test_the_job_asks_whether_a_visit_is_still_booked(
    as_clinician: Any, status: str, expected: bool
) -> None:
    from app.claims.eligibility_schedule import has_upcoming_visit

    session = as_clinician(_CLINICIAN)
    coverage_id = _coverage(session, _CLINICIAN, visit_status=status)

    assert has_upcoming_visit(session, coverage_id, NOW) is expected
    assert has_upcoming_visit(session, coverage_id, VISIT + timedelta(hours=1)) is False


def _answer(status_code: str, plan_begin: str | None = None) -> dict[str, Any]:
    """A stored 271: ``1`` active, ``6`` inactive; ``plan_begin`` as the payer sends it."""
    dates = {"planDateInformation": {"planBegin": plan_begin}} if plan_begin else {}
    return {"planStatus": [{"statusCode": status_code, "serviceTypeCodes": ["30"]}], **dates}


# Monday 2027-01-04 10:00 New York; that morning's 06:00 is 11:00 UTC.
JAN_4_VISIT = datetime(2027, 1, 4, 15, 0, tzinfo=UTC)
JAN_4_MORNING = datetime(2027, 1, 4, 11, 0, tzinfo=UTC)
NEW_YEAR_ANSWER = datetime(2027, 1, 1, 13, 0, tzinfo=UTC)


def _morning_coverage(session: Session, answer: dict[str, Any], **kwargs: Any) -> str:
    fields: dict[str, Any] = {"visit": JAN_4_VISIT, "last_271": answer}
    return _coverage(
        session, _CLINICIAN, kwargs.pop("verified_at", NEW_YEAR_ANSWER), **fields | kwargs
    )


def test_an_inactive_new_year_answer_is_checked_once_that_morning(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    due = _morning_coverage(session, _answer("6"))

    assert _queue(session, now=JAN_4_MORNING - timedelta(minutes=1)) == []
    assert _ids(_queue(session, now=JAN_4_MORNING)) == [due]
    assert _queue(session, now=JAN_4_MORNING + timedelta(hours=1)) == []


def test_an_active_answer_still_on_last_years_plan_is_checked_that_morning(
    as_clinician: Any,
) -> None:
    session = as_clinician(_CLINICIAN)
    due = _morning_coverage(session, _answer("1", "20260101"))
    _morning_coverage(session, _answer("1", "20270101"))
    _morning_coverage(session, _answer("1"))  # no plan date: nothing to compare

    assert _ids(_queue(session, now=JAN_4_MORNING)) == [due]


def test_an_answer_landed_that_morning_stands(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    _morning_coverage(session, _answer("6"), verified_at=JAN_4_MORNING + timedelta(minutes=30))

    assert _queue(session, now=JAN_4_MORNING + timedelta(minutes=35)) == []


def _ten_am(month: int, day: int) -> datetime:
    return datetime(2027, month, day, 15, 0, tzinfo=UTC)


def test_the_morning_check_runs_through_january_10_only(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    jan_10 = _morning_coverage(session, _answer("6"), visit=_ten_am(1, 10))
    _morning_coverage(session, _answer("6"), visit=_ten_am(1, 11))
    # An early-month visit outside January, after an inactive answer that month.
    _morning_coverage(
        session,
        _answer("6"),
        visit=_ten_am(2, 4),
        verified_at=datetime(2027, 1, 20, 15, 0, tzinfo=UTC),
    )

    assert _ids(_queue(session, now=_ten_am(1, 10) - timedelta(hours=4))) == [jan_10]
    assert _queue(session, now=_ten_am(1, 11) - timedelta(hours=4)) == []
    assert _queue(session, now=_ten_am(2, 4) - timedelta(hours=4)) == []


def test_last_years_answer_with_its_january_check_held_gets_no_morning_one(
    as_clinician: Any,
) -> None:
    session = as_clinician(_CLINICIAN)
    _morning_coverage(
        session,
        _answer("6"),
        verified_at=datetime(2026, 12, 20, 15, 0, tzinfo=UTC),
        scheduled_check_at=datetime(2027, 1, 2, 15, 0, tzinfo=UTC),
    )

    assert _queue(session, now=JAN_4_MORNING) == []


def test_no_morning_check_once_the_visit_began(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    _morning_coverage(session, _answer("6"))

    assert _queue(session, now=JAN_4_VISIT + timedelta(minutes=30)) == []


def test_the_week_held_after_a_january_check_does_not_hold_the_morning_one(
    as_clinician: Any,
) -> None:
    session = as_clinician(_CLINICIAN)
    due = _morning_coverage(
        session, _answer("6"), scheduled_check_at=datetime(2027, 1, 1, 12, 30, tzinfo=UTC)
    )

    assert _ids(_queue(session, now=JAN_4_MORNING)) == [due]


def _stage(session: Session, monkeypatch: pytest.MonkeyPatch) -> tuple[int, Sent]:
    from app.claims import eligibility_schedule
    from app.jobs import claims_pipeline

    sent: Sent = []

    def queue_due(*args: Any, **kwargs: Any) -> int:
        return eligibility_schedule.queue_due_checks(
            *args, schedule=lambda *job: sent.append(job), **kwargs
        )

    monkeypatch.setattr(claims_pipeline, "queue_due_checks", queue_due)
    run: Any = SimpleNamespace(
        pipeline=SimpleNamespace(session=session, now=lambda: NOW), commit=session.commit
    )
    return claims_pipeline._queue_eligibility(run, _CLINICIAN), sent


def test_the_pipeline_stage_queues_what_is_due(
    as_clinician: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = as_clinician(_CLINICIAN)
    coverage_id = _coverage(session, _CLINICIAN)

    assert _stage(session, monkeypatch) == (1, [(coverage_id, _CLINICIAN, "scheduled")])


def test_the_stage_queues_at_most_25_a_pass(
    as_clinician: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = as_clinician(_CLINICIAN)
    for _ in range(26):
        _coverage(session, _CLINICIAN)

    assert _stage(session, monkeypatch)[0] == 25


def test_the_stage_stands_down_when_automatic_checks_are_off(
    as_clinician: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.practice_billing_profile import update_billing_profile

    session = as_clinician(_CLINICIAN)
    _coverage(session, _CLINICIAN)
    update_billing_profile(session, {"eligibility_auto_check": False})
    session.commit()

    assert _stage(session, monkeypatch)[0] == 0


def _refresh_run(session: Session, user_id: str, started_at: datetime) -> str:
    """An open refresh run with one submitted pass; returns the pass id."""
    from app.db.eligibility_refresh_models import (
        EligibilityRefreshPassRow,
        EligibilityRefreshRunRow,
    )

    run_id, pass_id = str(uuid.uuid4()), str(uuid.uuid4())
    session.add(
        EligibilityRefreshRunRow(
            id=run_id, started_by_user_id=user_id, started_at=started_at, status="running"
        )
    )
    session.flush()
    session.add(
        EligibilityRefreshPassRow(
            id=pass_id,
            run_id=run_id,
            pass_kind="primary",  # noqa: S106 — a pass kind, not a password
            service_type="30",
            ordinal=1,
            status="submitted",
            started_at=started_at,
        )
    )
    session.commit()
    return pass_id


def test_the_stage_stands_down_while_a_refresh_run_is_open(
    as_clinician: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = as_clinician(_CLINICIAN)
    _coverage(session, _CLINICIAN)
    _refresh_run(session, _CLINICIAN, NOW)

    assert _stage(session, monkeypatch)[0] == 0


def test_a_colleagues_stalled_run_is_read_not_closed(
    as_clinician: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clinician cannot see the colleague's run items, so closing the run here would fail."""
    from app.db.eligibility_refresh_models import (
        EligibilityRefreshCheckRow,
        EligibilityRefreshItemRow,
        EligibilityRefreshPassRow,
        EligibilityRefreshRunRow,
    )
    from app.db.models import PatientCoverageRow

    colleague = as_clinician(_COLLEAGUE)
    theirs = _coverage(colleague, _COLLEAGUE)
    pass_id = _refresh_run(colleague, _COLLEAGUE, NOW - timedelta(days=2))
    item_id = str(uuid.uuid4())
    pass_row = colleague.get(EligibilityRefreshPassRow, pass_id)
    assert pass_row is not None
    colleague.add(
        EligibilityRefreshItemRow(
            id=item_id,
            run_id=pass_row.run_id,
            coverage_id=theirs,
            patient_id=colleague.get(PatientCoverageRow, theirs).patient_id,  # type: ignore[union-attr]
            status="pending",
        )
    )
    colleague.flush()
    colleague.add(EligibilityRefreshCheckRow(pass_id=pass_id, item_id=item_id, status="pending"))
    colleague.commit()
    run_id = pass_row.run_id
    session = as_clinician(_CLINICIAN)
    mine = _coverage(session, _CLINICIAN)

    assert _stage(session, monkeypatch) == (1, [(mine, _CLINICIAN, "scheduled")])
    colleague.expire_all()
    assert colleague.get(EligibilityRefreshRunRow, run_id).status == "running"  # type: ignore[union-attr]
