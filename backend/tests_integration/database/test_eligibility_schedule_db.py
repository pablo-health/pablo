# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Scheduled eligibility re-checks on real Postgres: what is due, and when the stage stands down.

Runs as the clinician on a tenant session with their principal armed, so the
client grant decides which coverages the stage can see, as in a pipeline pass.

Run: ``make test-integration``.
"""

from __future__ import annotations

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
NOW = datetime(2027, 1, 4, 15, 0, tzinfo=UTC)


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


def _coverage(
    session: Session,
    user_id: str,
    verified_at: datetime | None,
    *,
    scheduled_check_at: datetime | None = None,
    status: str = "active",
    active: bool = True,
    deleted: bool = False,
) -> str:
    from app.db.models import PatientCoverageRow, PayerRow
    from app.repositories.postgres.patient import PostgresPatientRepository

    repo = PostgresPatientRepository(session)
    patient_id = seed_patient(repo, user_id, status=status).id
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
        scheduled_check_at=scheduled_check_at,
        created_at=NOW,
        updated_at=NOW,
    )
    session.add(row)
    session.commit()
    return row.id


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


def test_due_by_the_new_year_and_by_age_and_nothing_else(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    december = _coverage(session, _CLINICIAN, datetime(2026, 12, 20, tzinfo=UTC))
    aged = _coverage(session, _CLINICIAN, NOW - timedelta(days=91))
    _coverage(session, _CLINICIAN, NOW - timedelta(days=1))  # this year, fresh
    _coverage(session, _CLINICIAN, None)  # never answered: the save already asked
    _coverage(session, _CLINICIAN, NOW - timedelta(days=91), status="inactive")
    _coverage(session, _CLINICIAN, NOW - timedelta(days=91), deleted=True)
    _coverage(session, _CLINICIAN, NOW - timedelta(days=91), active=False)  # a replaced plan

    assert sorted(_queue(session)) == sorted(
        [(aged, _CLINICIAN, "scheduled"), (december, _CLINICIAN, "scheduled")]
    )


def test_thirty_days_is_not_due_in_the_middle_of_a_year(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    july = datetime(2027, 7, 15, tzinfo=UTC)
    _coverage(session, _CLINICIAN, july - timedelta(days=30))
    aged = _coverage(session, _CLINICIAN, july - timedelta(days=91))

    assert [job[0] for job in _queue(session, now=july)] == [aged]


def test_an_answer_from_new_years_eve_in_the_americas_is_still_last_years(
    as_clinician: Any,
) -> None:
    session = as_clinician(_CLINICIAN)
    eve = datetime(2027, 1, 1, 4, 0, tzinfo=UTC)  # Dec 31, 11 pm Eastern
    covered = _coverage(session, _CLINICIAN, eve)

    assert _queue(session, now=datetime(2027, 1, 1, 6, 0, tzinfo=UTC)) == []
    assert [job[0] for job in _queue(session, now=datetime(2027, 1, 1, 13, 0, tzinfo=UTC))] == [
        covered
    ]


def test_an_answer_after_noon_utc_on_new_years_day_is_this_years(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    _coverage(session, _CLINICIAN, datetime(2027, 1, 1, 13, 0, tzinfo=UTC))

    assert _queue(session, now=datetime(2027, 1, 1, 23, 0, tzinfo=UTC)) == []


def test_a_check_queued_late_in_december_does_not_hold_the_new_years(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    stamp = datetime(2026, 12, 30, tzinfo=UTC)
    held = _coverage(session, _CLINICIAN, stamp, scheduled_check_at=stamp)
    _coverage(  # queued after the year began: the week still holds
        session,
        _CLINICIAN,
        datetime(2026, 12, 30, tzinfo=UTC),
        scheduled_check_at=datetime(2027, 1, 1, 12, 30, tzinfo=UTC),
    )

    assert [job[0] for job in _queue(session, now=datetime(2027, 1, 1, 13, 0, tzinfo=UTC))] == [
        held
    ]


def test_queued_this_week_waits_and_last_week_goes_again(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    july = datetime(2027, 7, 15, tzinfo=UTC)  # far from January: only the week decides
    old = july - timedelta(days=120)
    _coverage(session, _CLINICIAN, old, scheduled_check_at=july - timedelta(days=3))
    retry = _coverage(session, _CLINICIAN, old, scheduled_check_at=july - timedelta(days=8))

    assert [job[0] for job in _queue(session, now=july)] == [retry]


def test_a_queued_check_is_stamped_and_not_queued_twice(as_clinician: Any) -> None:
    from app.db.models import PatientCoverageRow

    session = as_clinician(_CLINICIAN)
    coverage_id = _coverage(session, _CLINICIAN, NOW - timedelta(days=100))

    assert len(_queue(session)) == 1
    assert _queue(session) == []
    session.expire_all()
    assert session.get(PatientCoverageRow, coverage_id).scheduled_check_at == NOW  # type: ignore[union-attr]


def test_stamps_hold_when_the_queue_fails_partway(as_clinician: Any) -> None:
    from app.claims.eligibility_schedule import queue_due_checks
    from app.db.models import PatientCoverageRow
    from sqlalchemy import select

    session = as_clinician(_CLINICIAN)
    due = [_coverage(session, _CLINICIAN, NOW - timedelta(days=d)) for d in (100, 200)]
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


def test_oldest_answers_first_up_to_the_limit(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    _coverage(session, _CLINICIAN, NOW - timedelta(days=100))
    oldest = _coverage(session, _CLINICIAN, NOW - timedelta(days=300))

    assert [job[0] for job in _queue(session, limit=1)] == [oldest]


def test_a_client_the_clinician_only_co_treats_is_left_to_their_primary(
    as_clinician: Any,
) -> None:
    from app.db.models import PatientClinicianRow, PatientCoverageRow

    colleague = as_clinician(_COLLEAGUE)
    coverage_id = _coverage(colleague, _COLLEAGUE, NOW - timedelta(days=100))
    patient_id = colleague.get(PatientCoverageRow, coverage_id).patient_id  # type: ignore[union-attr]
    session = as_clinician(_CLINICIAN)
    session.add(
        PatientClinicianRow(
            patient_id=patient_id, user_id=_CLINICIAN, role="co_treating", granted_by=_COLLEAGUE
        )
    )
    session.commit()

    assert _queue(session) == []
    assert [job[0] for job in _queue(colleague, _COLLEAGUE)] == [coverage_id]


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
    coverage_id = _coverage(session, _CLINICIAN, datetime(2026, 12, 20, tzinfo=UTC))

    assert _stage(session, monkeypatch) == (1, [(coverage_id, _CLINICIAN, "scheduled")])


def test_the_stage_queues_at_most_25_a_pass(
    as_clinician: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = as_clinician(_CLINICIAN)
    for days in range(100, 126):
        _coverage(session, _CLINICIAN, NOW - timedelta(days=days))

    assert _stage(session, monkeypatch)[0] == 25


def test_the_stage_stands_down_when_automatic_checks_are_off(
    as_clinician: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.practice_billing_profile import update_billing_profile

    session = as_clinician(_CLINICIAN)
    _coverage(session, _CLINICIAN, datetime(2026, 12, 20, tzinfo=UTC))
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
    _coverage(session, _CLINICIAN, datetime(2026, 12, 20, tzinfo=UTC))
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
    theirs = _coverage(colleague, _COLLEAGUE, NOW - timedelta(days=100))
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
    mine = _coverage(session, _CLINICIAN, datetime(2026, 12, 20, tzinfo=UTC))

    assert _stage(session, monkeypatch) == (1, [(mine, _CLINICIAN, "scheduled")])
    colleague.expire_all()
    assert colleague.get(EligibilityRefreshRunRow, run_id).status == "running"  # type: ignore[union-attr]
