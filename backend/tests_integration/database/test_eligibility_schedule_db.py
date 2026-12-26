# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Scheduled eligibility re-checks on real Postgres: which coverages are due, and when the stage stands down.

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
def tenant(engine: Engine) -> Iterator[str]:
    from app.db.provisioning import create_practice_schema

    schema = f"practice_test_elig_sched_{uuid.uuid4().hex[:8]}"
    create_practice_schema(engine, schema)
    yield schema
    with engine.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        conn.commit()


@pytest.fixture
def as_clinician(engine: Engine, tenant: str) -> Iterator[Any]:
    """Open a tenant session armed as a clinician; every one opened is closed after."""
    from app.db import _current_tenant_schema, _current_user_id, arm_current_user_id
    from sqlalchemy.orm import Session as OrmSession

    opened: list[tuple[Session, Any, Any]] = []

    def open_as(user_id: str) -> Session:
        tokens = (_current_tenant_schema.set(tenant), _current_user_id.set(user_id))
        session = OrmSession(bind=engine)
        session.execute(text(f"SET search_path = {tenant}, platform, public"))
        arm_current_user_id(session, user_id)
        opened.append((session, *tokens))
        return session

    yield open_as
    for session, schema_token, uid_token in reversed(opened):
        session.close()
        _current_user_id.reset(uid_token)
        _current_tenant_schema.reset(schema_token)


def _coverage(
    session: Session,
    user_id: str,
    verified_at: datetime | None,
    *,
    scheduled_check_at: datetime | None = None,
    status: str = "active",
) -> str:
    from app.db.models import PatientCoverageRow, PayerRow
    from app.repositories.postgres.patient import PostgresPatientRepository

    patient_id = seed_patient(PostgresPatientRepository(session), user_id, status=status).id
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
        active=True,
        verified_at=verified_at,
        scheduled_check_at=scheduled_check_at,
        created_at=NOW,
        updated_at=NOW,
    )
    session.add(row)
    session.commit()
    return row.id


class _Queue:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    def __call__(self, coverage_id: str, user_id: str, trigger: str) -> None:
        self.sent.append((coverage_id, user_id, trigger))


def _queue(session: Session, user_id: str = _CLINICIAN, **kwargs: Any) -> _Queue:
    from app.claims.eligibility_schedule import queue_due_checks

    queue = _Queue()
    queue_due_checks(session, user_id, now=NOW, commit=session.commit, schedule=queue, **kwargs)
    return queue


def test_due_by_the_new_year_and_by_age_and_nothing_else(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    december = _coverage(session, _CLINICIAN, datetime(2026, 12, 20, tzinfo=UTC))
    aged = _coverage(session, _CLINICIAN, NOW - timedelta(days=91))
    _coverage(session, _CLINICIAN, NOW - timedelta(days=1))  # this year, fresh
    _coverage(session, _CLINICIAN, None)  # never answered: the save already asked
    _coverage(session, _CLINICIAN, NOW - timedelta(days=91), status="inactive")

    queue = _queue(session)

    assert sorted(queue.sent) == sorted(
        [(aged, _CLINICIAN, "scheduled"), (december, _CLINICIAN, "scheduled")]
    )


def test_thirty_days_is_not_due_in_the_middle_of_a_year(as_clinician: Any) -> None:
    from app.claims.eligibility_schedule import queue_due_checks

    session = as_clinician(_CLINICIAN)
    july = datetime(2027, 7, 15, tzinfo=UTC)
    _coverage(session, _CLINICIAN, july - timedelta(days=30))
    aged = _coverage(session, _CLINICIAN, july - timedelta(days=91))

    queue = _Queue()
    queue_due_checks(session, _CLINICIAN, now=july, commit=session.commit, schedule=queue)

    assert [sent[0] for sent in queue.sent] == [aged]


def test_queued_this_week_waits_and_last_week_goes_again(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    old = NOW - timedelta(days=120)
    _coverage(session, _CLINICIAN, old, scheduled_check_at=NOW - timedelta(days=3))
    retry = _coverage(session, _CLINICIAN, old, scheduled_check_at=NOW - timedelta(days=8))

    assert [sent[0] for sent in _queue(session).sent] == [retry]


def test_a_queued_check_is_stamped_and_not_queued_twice(as_clinician: Any) -> None:
    from app.db.models import PatientCoverageRow

    session = as_clinician(_CLINICIAN)
    coverage_id = _coverage(session, _CLINICIAN, NOW - timedelta(days=100))

    assert len(_queue(session).sent) == 1
    assert _queue(session).sent == []
    session.expire_all()
    assert session.get(PatientCoverageRow, coverage_id).scheduled_check_at == NOW  # type: ignore[union-attr]


def test_oldest_answers_first_up_to_the_limit(as_clinician: Any) -> None:
    session = as_clinician(_CLINICIAN)
    _coverage(session, _CLINICIAN, NOW - timedelta(days=100))
    oldest = _coverage(session, _CLINICIAN, NOW - timedelta(days=300))

    assert [sent[0] for sent in _queue(session, limit=1).sent] == [oldest]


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

    assert _queue(session).sent == []
    assert [sent[0] for sent in _queue(colleague, _COLLEAGUE).sent] == [coverage_id]


def _stage(session: Session, monkeypatch: pytest.MonkeyPatch) -> tuple[int, _Queue]:
    from app.claims import eligibility_schedule
    from app.jobs import claims_pipeline

    queue = _Queue()

    def queue_due(*args: Any, **kwargs: Any) -> int:
        return eligibility_schedule.queue_due_checks(*args, schedule=queue, **kwargs)

    monkeypatch.setattr(claims_pipeline, "queue_due_checks", queue_due)
    run: Any = SimpleNamespace(
        pipeline=SimpleNamespace(session=session, now=lambda: NOW), commit=session.commit
    )
    return claims_pipeline._queue_eligibility(run, _CLINICIAN), queue


def test_the_pipeline_stage_queues_what_is_due(
    as_clinician: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = as_clinician(_CLINICIAN)
    coverage_id = _coverage(session, _CLINICIAN, datetime(2026, 12, 20, tzinfo=UTC))

    queued, queue = _stage(session, monkeypatch)

    assert (queued, queue.sent) == (1, [(coverage_id, _CLINICIAN, "scheduled")])


def test_the_stage_stands_down_when_automatic_checks_are_off(
    as_clinician: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.practice_billing_profile import update_billing_profile

    session = as_clinician(_CLINICIAN)
    _coverage(session, _CLINICIAN, datetime(2026, 12, 20, tzinfo=UTC))
    update_billing_profile(session, {"eligibility_auto_check": False})
    session.commit()

    assert _stage(session, monkeypatch)[0] == 0


def test_the_stage_stands_down_while_a_refresh_run_is_open(
    as_clinician: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.db.eligibility_refresh_models import EligibilityRefreshPassRow, EligibilityRefreshRunRow

    session = as_clinician(_CLINICIAN)
    _coverage(session, _CLINICIAN, datetime(2026, 12, 20, tzinfo=UTC))
    run_id = str(uuid.uuid4())
    session.add(
        EligibilityRefreshRunRow(
            id=run_id, started_by_user_id=_CLINICIAN, started_at=NOW, status="running"
        )
    )
    session.flush()
    session.add(
        EligibilityRefreshPassRow(
            id=str(uuid.uuid4()),
            run_id=run_id,
            pass_kind="primary",
            service_type="30",
            ordinal=1,
            status="submitted",
            started_at=NOW,
        )
    )
    session.commit()

    assert _stage(session, monkeypatch)[0] == 0
