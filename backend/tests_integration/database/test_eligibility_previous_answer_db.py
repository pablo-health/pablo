# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A coverage keeps its previous eligibility answer, on real Postgres.

Each new answer, or a clear, moves the latest answer into ``previous_271``
in the same UPDATE, so two writers racing on one coverage lose nothing.

Run: ``make test-integration``.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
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

_CLINICIAN = "5e7b4e2c-0d4a-5dbf-9a0f-0a6d9e5a5e05"
_FIXTURE = Path(__file__).parents[2] / "tests" / "fixtures" / "clearinghouse"
_FIRST_AT = datetime(2026, 9, 6, 15, 0, tzinfo=UTC)
_SECOND_AT = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)


def _answer(member_id: str = "UHC123456") -> dict[str, Any]:
    answer: dict[str, Any] = json.loads((_FIXTURE / "eligibility_271_active.json").read_text())
    answer["subscriber"]["memberId"] = member_id
    return answer


def _stored(answer: dict[str, Any]) -> dict[str, Any]:
    from app.models.eligibility_wire import EligibilityResponse

    return EligibilityResponse.model_validate(answer).model_dump(mode="json", exclude_none=True)


@pytest.fixture
def tenant(engine: Engine) -> Iterator[str]:
    from app.db.provisioning import create_practice_schema

    schema = f"practice_test_prev_answer_{uuid.uuid4().hex[:8]}"
    create_practice_schema(engine, schema)
    yield schema
    with engine.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        conn.commit()


@pytest.fixture
def open_session(engine: Engine, tenant: str) -> Iterator[Any]:
    """Open tenant sessions armed as the clinician; every one opened is closed after."""
    from app.db import _current_tenant_schema, _current_user_id, arm_current_user_id
    from sqlalchemy.orm import Session as OrmSession

    tokens = (_current_tenant_schema.set(tenant), _current_user_id.set(_CLINICIAN))
    opened: list[Session] = []

    def open_one() -> Session:
        session = OrmSession(bind=engine)
        session.execute(text(f"SET search_path = {tenant}, platform, public"))
        arm_current_user_id(session, _CLINICIAN)
        opened.append(session)
        return session

    yield open_one
    for session in reversed(opened):
        session.close()
    _current_user_id.reset(tokens[1])
    _current_tenant_schema.reset(tokens[0])


@pytest.fixture
def coverage_id(open_session: Any) -> str:
    """One client on file with an active plan and no answer yet."""
    from app.models.coverage import PatientCoverage
    from app.repositories.postgres.coverage import (
        PostgresPatientCoverageRepository,
        PostgresPayerRepository,
    )
    from app.repositories.postgres.patient import PostgresPatientRepository
    from app.services.coverage_intake import find_or_create_typed_payer

    session = open_session()
    patient = seed_patient(
        PostgresPatientRepository(session), _CLINICIAN, date_of_birth="1971-01-01"
    )
    payer = find_or_create_typed_payer(
        PostgresPayerRepository(session), name="UnitedHealthcare", payer_id="87726"
    )
    coverage = PostgresPatientCoverageRepository(session).create(
        PatientCoverage(
            id=str(uuid.uuid4()),
            patient_id=patient.id,
            payer_id=payer.id,
            member_id="UHC123456",
            created_at=_FIRST_AT,
            updated_at=_FIRST_AT,
        )
    )
    session.commit()
    return coverage.id


class _Payer:
    """Answers each 270 with the next queued 271."""

    def __init__(self, *answers: dict[str, Any]) -> None:
        self.answers = list(answers)

    def check_eligibility(self, _req: Any) -> Any:
        from app.models.eligibility_wire import EligibilityResponse

        return EligibilityResponse.model_validate(self.answers.pop(0))


def _check(session: Session, coverage_id: str, payer: _Payer) -> None:
    from app.claims.eligibility import BillingIdentity, EligibilityDeps, run_eligibility
    from app.models import User
    from app.repositories.postgres.coverage import (
        PostgresPatientCoverageRepository,
        PostgresPayerRepository,
    )
    from app.repositories.postgres.patient import PostgresPatientRepository

    user = User(id=_CLINICIAN, email="c@example.com", name="Clinician", created_at=_FIRST_AT)
    deps = EligibilityDeps(
        client=payer,  # type: ignore[arg-type]  # only the single-check half is asked
        identity=BillingIdentity(npi="1999999984", organization_name="Test Practice"),
        coverage=PostgresPatientCoverageRepository(session),
        payers=PostgresPayerRepository(session),
        patients=PostgresPatientRepository(session),
    )
    run_eligibility(coverage_id, user, deps)
    session.commit()


def _row(open_session: Any, coverage_id: str) -> Any:
    from app.repositories.postgres.coverage import PostgresPatientCoverageRepository

    return PostgresPatientCoverageRepository(open_session()).get(coverage_id)


def test_a_second_check_keeps_the_first_answer_as_previous(
    open_session: Any, coverage_id: str
) -> None:
    session = open_session()
    payer = _Payer(_answer("FIRST1"), _answer("SECOND2"))

    _check(session, coverage_id, payer)
    first = _row(open_session, coverage_id)
    assert (first.previous_271, first.previous_verified_at) == (None, None)

    _check(session, coverage_id, payer)
    second = _row(open_session, coverage_id)

    assert second.previous_271 == _stored(_answer("FIRST1"))
    assert second.previous_verified_at == first.verified_at
    assert second.last_271 == _stored(_answer("SECOND2"))
    assert second.verified_at > first.verified_at


def test_an_edit_that_clears_the_answer_keeps_it_for_the_next_one(
    open_session: Any, coverage_id: str
) -> None:
    from app.claims.eligibility_changes import changes_for_coverage
    from app.migration.readers.coverage_csv import CoverageCsv, CoverageCsvRow
    from app.repositories.postgres.coverage import (
        PostgresPatientCoverageRepository,
        PostgresPayerRepository,
    )
    from app.repositories.postgres.patient import PostgresPatientRepository
    from app.services.coverage_import import import_coverage

    session = open_session()
    payer = _Payer(_answer("OLDCARD1"), _answer("NEWCARD2"))
    _check(session, coverage_id, payer)

    # A file that fills the blank plan name changes what is asked, so it clears the answer.
    row = CoverageCsvRow(
        row_number=2,
        first_name="Jane",
        last_name="Doe",
        date_of_birth=date(1971, 1, 1),
        payer_name="UnitedHealthcare",
        payer_id="87726",
        member_id="UHC123456",
        group_number=None,
        plan_name="Choice Plus",
        relationship="self",
        subscriber_first_name=None,
        subscriber_last_name=None,
        subscriber_date_of_birth=None,
    )
    result = import_coverage(
        CoverageCsv(rows=[row]),
        _CLINICIAN,
        PostgresPatientRepository(session),
        PostgresPayerRepository(session),
        PostgresPatientCoverageRepository(session),
    )
    session.commit()
    assert result.updated == 1
    cleared = _row(open_session, coverage_id)
    assert (cleared.last_271, cleared.verified_at) == (None, None)
    assert cleared.previous_271 == _stored(_answer("OLDCARD1"))

    _check(session, coverage_id, payer)
    changes = changes_for_coverage(_row(open_session, coverage_id))

    assert [(c.field, c.before, c.after) for c in changes] == [
        ("member_id", "OLDCARD1", "NEWCARD2")
    ]


def test_two_writers_racing_on_one_coverage_lose_no_answer(
    open_session: Any, coverage_id: str
) -> None:
    from app.repositories.postgres.coverage import PostgresPatientCoverageRepository

    first_writer, second_writer = open_session(), open_session()
    second_repo = PostgresPatientCoverageRepository(second_writer)
    # The second writer has read the row, answer-less, before the first writes.
    assert second_repo.get(coverage_id).last_271 is None  # type: ignore[union-attr]

    PostgresPatientCoverageRepository(first_writer).shift_answer(
        coverage_id, _answer("FIRST1"), _FIRST_AT
    )

    def write_second() -> None:
        second_repo.shift_answer(coverage_id, _answer("SECOND2"), _SECOND_AT)
        second_writer.commit()

    racer = threading.Thread(target=write_second)
    racer.start()
    racer.join(timeout=1)
    assert racer.is_alive(), "the second writer should wait on the first one's row lock"
    first_writer.commit()
    racer.join(timeout=10)
    assert not racer.is_alive()

    row = _row(open_session, coverage_id)
    assert (row.previous_271, row.previous_verified_at) == (_answer("FIRST1"), _FIRST_AT)
    assert (row.last_271, row.verified_at) == (_answer("SECOND2"), _SECOND_AT)


def test_a_rejection_never_moves_the_real_answer_out(open_session: Any, coverage_id: str) -> None:
    from app.repositories.postgres.coverage import PostgresPatientCoverageRepository

    rejection = json.loads((_FIXTURE / "eligibility_271_aaa_invalid_member_id.json").read_text())
    session = open_session()
    repo = PostgresPatientCoverageRepository(session)
    repo.shift_answer(coverage_id, _stored(_answer("REAL1")), _FIRST_AT)
    repo.shift_answer(coverage_id, _stored(rejection), _SECOND_AT)
    repo.shift_answer(coverage_id, _stored(_answer("REAL2")), _SECOND_AT)
    session.commit()

    row = _row(open_session, coverage_id)
    assert (row.previous_271, row.previous_verified_at) == (_stored(_answer("REAL1")), _FIRST_AT)
    assert row.last_271 == _stored(_answer("REAL2"))


def test_an_update_from_a_stale_read_leaves_the_answers_alone(
    open_session: Any, coverage_id: str
) -> None:
    from app.repositories.postgres.coverage import PostgresPatientCoverageRepository

    session = open_session()
    repo = PostgresPatientCoverageRepository(session)
    repo.shift_answer(coverage_id, _stored(_answer("FIRST1")), _FIRST_AT)
    stale = repo.get(coverage_id)
    assert stale is not None
    repo.shift_answer(coverage_id, _stored(_answer("SECOND2")), _SECOND_AT)

    repo.update(stale.model_copy(update={"plan_name": "Choice Plus"}))
    session.commit()

    row = _row(open_session, coverage_id)
    assert row.plan_name == "Choice Plus"
    assert row.last_271 == _stored(_answer("SECOND2"))
    assert row.previous_271 == _stored(_answer("FIRST1"))
