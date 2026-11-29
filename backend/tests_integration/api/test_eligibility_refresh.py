# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A whole eligibility refresh run on a real practice schema.

The clearinghouse is an in-memory double of our own ``ClearinghouseClient``
batch methods (no vendor wire shape), answering each check with a recorded
271 chosen by member id and service type. Each batch takes two polls to
finish, so progress is visible between them.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from alembic import command
from alembic.config import Config
from app.claims.eligibility import BillingIdentity, EligibilityDeps
from app.claims.eligibility_refresh import (
    NothingToRecheckError,
    RefreshRunOpenError,
    collect,
    recheck,
    run_view,
    start_run,
)
from app.db import arm_current_user_id, set_tenant_schema
from app.db.eligibility_refresh_models import (
    EligibilityRefreshItemRow,
    EligibilityRefreshPassRow,
)
from app.db.models import PatientClinicianRow, PatientCoverageRow, PatientRow, PayerRow
from app.db.provisioning import create_practice_schema
from app.models import User
from app.models.claims_transport import EligibilityResponse, Payer
from app.models.eligibility_refresh import BatchCheck, BatchCheckResult, BatchPoll
from app.repositories.postgres.coverage import (
    PostgresPatientCoverageRepository,
    PostgresPayerRepository,
)
from app.repositories.postgres.patient import PostgresPatientRepository
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from collections.abc import Iterator

_DB_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _DB_URL or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "clearinghouse"
_SCHEMA = f"practice_test_eligrefresh_{uuid.uuid4().hex[:8]}"
_USER_ID = str(uuid.uuid4())
_PAYER_ROW_ID = str(uuid.uuid4())
_START = datetime(2027, 1, 4, 14, 0, tzinfo=UTC)
_TABLES = ("eligibility_refresh_runs", "patient_coverage", "patient_clinicians", "patients")


def _fixture(name: str) -> dict[str, Any]:
    return dict(json.loads((_FIXTURES / name).read_text()))


def _thin() -> dict[str, Any]:
    """The active 271 with its copay, coinsurance and deductible lines taken out."""
    body = _fixture("eligibility_271_active.json")
    body["benefitsInformation"] = [
        b for b in body["benefitsInformation"] if b["code"] not in ("A", "B", "C")
    ]
    return body


def _carveout_without_payer_id() -> dict[str, Any]:
    """The carve-out 271 naming the administrator and the client's member id there."""
    body = _fixture("eligibility_271_carveout_behavioral.json")
    for line in body["benefitsInformation"]:
        for entity in line.get("benefitsRelatedEntities", []):
            if entity.get("entityIdentification") == "PI":
                entity["entityIdentification"] = "MI"
                entity["entityIdentificationValue"] = "BH-777"
        line.pop("benefitsRelatedEntity", None)
    return body


#: What the payer answers, by (member id, service type).
_ANSWERS: dict[tuple[str, str], dict[str, Any] | None] = {
    ("ACTIVE", "MH"): _fixture("eligibility_271_active.json"),
    ("INACTIVE", "MH"): _fixture("eligibility_271_inactive.json"),
    ("BADID", "MH"): _fixture("eligibility_271_aaa_invalid_member_id.json"),
    ("FIXED", "MH"): _fixture("eligibility_271_active.json"),
    ("CARVE", "MH"): _carveout_without_payer_id(),
    ("BH-777", "MH"): _fixture("eligibility_271_active.json"),
    ("THIN", "MH"): _thin(),
    ("THIN", "CF"): _thin(),
    ("THIN", "A6"): _fixture("eligibility_271_active.json"),
    ("SILENT", "MH"): None,
}


class _Batches:
    """Our batch Protocol, in memory: two polls to finish each batch."""

    def __init__(self) -> None:
        self.batches: dict[str, list[BatchCheck]] = {}
        self.names: list[str] = []
        self.polls: dict[str, int] = {}
        self.searched: list[str] = []

    def submit_eligibility_batch(self, checks: list[BatchCheck], *, name: str) -> str:
        batch_id = f"batch-{len(self.batches) + 1}"
        self.batches[batch_id] = list(checks)
        self.names.append(name)
        return batch_id

    def poll_eligibility_batch(self, batch_id: str) -> BatchPoll:
        self.polls[batch_id] = self.polls.get(batch_id, 0) + 1
        checks = self.batches[batch_id]
        shown = checks if self.polls[batch_id] >= 2 else checks[: len(checks) // 2]
        results = []
        for check in shown:
            stc = check.request.encounter.serviceTypeCodes[0]  # type: ignore[union-attr]
            body = _ANSWERS[(check.request.subscriber.memberId, stc)]
            results.append(
                BatchCheckResult(
                    check_id=check.check_id,
                    response=EligibilityResponse.model_validate(body) if body else None,
                    failure=None if body else "no_payer_response",
                )
            )
        return BatchPoll(results=results, finished=self.polls[batch_id] >= 2)

    def search_payers(self, query: str) -> list[Payer]:
        self.searched.append(query)
        return [
            Payer(
                stediId="BHX",
                primaryPayerId="BHADM",
                displayName=query,
                transactionSupport={"eligibilityCheck": "SUPPORTED"},
            )
        ]

    def sent(self) -> list[tuple[str, str, str]]:
        """(member id, service type, payer id) of every check sent, in order."""
        return [
            (
                c.request.subscriber.memberId,
                c.request.encounter.serviceTypeCodes[0],  # type: ignore[union-attr]
                c.request.tradingPartnerServiceId,
            )
            for checks in self.batches.values()
            for c in checks
        ]


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    command.upgrade(cfg, "head")
    eng = create_engine(_DB_URL, pool_pre_ping=True)
    create_practice_schema(eng, _SCHEMA)
    yield eng
    with eng.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{_SCHEMA}" CASCADE'))
        conn.commit()
    eng.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        set_tenant_schema(session, _SCHEMA)
        arm_current_user_id(session, _USER_ID)
        try:
            yield session
        finally:
            session.rollback()
    with engine.connect() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(f'{_SCHEMA}.{t}' for t in _TABLES)} CASCADE"))
        conn.execute(text(f"DELETE FROM {_SCHEMA}.payers"))  # noqa: S608 — module-owned schema
        conn.commit()


_USER = User(
    id=_USER_ID,
    email="owner@example.com",
    name="Owner",
    created_at=_START,
    baa_accepted_at=_START,
    baa_version="2024-01-01",
)


def _seed(session: Session, *members: str, dob: date | None = date(1980, 1, 1)) -> dict[str, str]:
    """One active client with active coverage per member id; returns member id -> coverage id."""
    if session.get(PayerRow, _PAYER_ROW_ID) is None:
        session.add(
            PayerRow(
                id=_PAYER_ROW_ID,
                name="UnitedHealthcare",
                payer_id="87726",
                created_at=_START,
                updated_at=_START,
            )
        )
    coverages = {}
    for member in members:
        patient_id, coverage_id = str(uuid.uuid4()), str(uuid.uuid4())
        session.add(
            PatientRow(
                id=patient_id,
                first_name="Client",
                last_name=member.title(),
                first_name_lower="client",
                last_name_lower=member.lower(),
                date_of_birth=dob,
                sex="U",
                status="active",
                session_count=0,
                created_at=_START,
                updated_at=_START,
            )
        )
        session.flush()
        session.add(
            PatientClinicianRow(patient_id=patient_id, user_id=_USER_ID, granted_by=_USER_ID)
        )
        session.add(
            PatientCoverageRow(
                id=coverage_id,
                patient_id=patient_id,
                payer_id=_PAYER_ROW_ID,
                member_id=member,
                subscriber_relationship="self",
                active=True,
                created_at=_START,
                updated_at=_START,
            )
        )
        session.flush()
        coverages[member] = coverage_id
    return coverages


def _deps(session: Session, client: _Batches) -> EligibilityDeps:
    return EligibilityDeps(
        client=client,  # type: ignore[arg-type]  # the batch half of the Protocol
        identity=BillingIdentity(npi="1999999984", organization_name="Test Practice"),
        coverage=PostgresPatientCoverageRepository(session),
        payers=PostgresPayerRepository(session),
        patients=PostgresPatientRepository(session),
    )


def _collect_until_settled(
    session: Session, deps: EligibilityDeps, run_id: str, start: datetime
) -> str:
    """Call the collect job as the queue would, an hour apart, until the run settles."""
    state, now = "waiting", start
    for _ in range(20):
        now += timedelta(hours=1)
        state, _ = collect(session, deps, _USER, run_id, now)
        if state in ("complete", "failed"):
            return state
    return state


def _items(session: Session, run_id: str) -> dict[str, EligibilityRefreshItemRow]:
    rows = session.scalars(
        select(EligibilityRefreshItemRow).where(EligibilityRefreshItemRow.run_id == run_id)
    )
    return {row.coverage_id: row for row in rows}


def test_a_run_moves_through_its_passes_to_complete(session: Session) -> None:
    client = _Batches()
    deps = _deps(session, client)
    cov = _seed(session, "ACTIVE", "INACTIVE", "BADID", "CARVE", "THIN", "SILENT")

    run, disclosed = start_run(session, deps, _USER, _START)
    assert run.total == 6
    assert len(disclosed) == 6
    view = run_view(session, run.id)
    assert view is not None
    assert [(p.pass_kind, p.check_count, p.pending) for p in view.passes] == [("primary", 6, 6)]

    # The first poll comes back half done; the run is still waiting.
    state, _ = collect(session, deps, _USER, run.id, _START + timedelta(minutes=3))
    assert state == "waiting"
    view = run_view(session, run.id)
    assert view is not None
    assert view.passes[0].pending == 3

    assert _collect_until_settled(session, deps, run.id, _START) == "complete"
    view = run_view(session, run.id)
    assert view is not None
    assert [(p.pass_kind, p.service_type, p.check_count) for p in view.passes] == [
        ("primary", "MH", 6),
        ("carveout", "MH", 1),
        ("service_type", "CF", 1),
        ("service_type", "A6", 1),
    ]
    assert view.check_count == 9
    # The carve-out went to the administrator found by name, with its member id.
    assert ("BH-777", "MH", "BHADM") in client.sent()
    assert client.searched == ["EXAMPLE BEHAVIORAL HEALTH"]

    items = _items(session, run.id)
    assert items[cov["BADID"]].status == "failed"
    assert items[cov["BADID"]].error_code == "72"
    assert items[cov["SILENT"]].error_code == "no_payer_response"
    assert items[cov["INACTIVE"]].summary["status"] == "inactive"  # type: ignore[index]
    assert items[cov["CARVE"]].carveout_payer_id == "BHADM"
    kind_of = {
        p.id: p.pass_kind if p.pass_kind != "service_type" else p.service_type
        for p in session.scalars(
            select(EligibilityRefreshPassRow).where(EligibilityRefreshPassRow.run_id == run.id)
        )
    }
    answered = {m: kind_of.get(items[cov[m]].answered_by_pass_id or "") for m in cov}
    assert answered == {
        "ACTIVE": "primary",
        "INACTIVE": "primary",
        "BADID": "primary",
        "CARVE": "carveout",
        "THIN": "A6",
        "SILENT": None,
    }

    # The answering 271 is on the coverage, as a single check's is.
    thin_cov = session.get(PatientCoverageRow, cov["THIN"])
    assert thin_cov is not None
    assert thin_cov.verified_at is not None
    assert any(b["code"] == "C" for b in thin_cov.last_271["benefitsInformation"])  # type: ignore[index]


def test_resuming_sends_nothing_twice(session: Session) -> None:
    client = _Batches()
    deps = _deps(session, client)
    _seed(session, "ACTIVE", "INACTIVE")
    run, _ = start_run(session, deps, _USER, _START)
    later = _START + timedelta(hours=1)
    collect(session, deps, _USER, run.id, later)
    collect(session, deps, _USER, run.id, later + timedelta(hours=1))
    # Called again after it finished, as a retried task would be.
    state, disclosed = collect(session, deps, _USER, run.id, later + timedelta(hours=2))
    assert state == "complete"
    assert disclosed == []
    assert len(client.sent()) == 2
    view = run_view(session, run.id)
    assert view is not None
    assert view.check_count == 2


def test_an_item_the_batch_would_refuse_is_recorded_and_the_rest_go(session: Session) -> None:
    client = _Batches()
    deps = _deps(session, client)
    cov = _seed(session, "ACTIVE")
    cov |= _seed(session, "INACTIVE", dob=None)
    run, _ = start_run(session, deps, _USER, _START)
    assert [m for m, _, _ in client.sent()] == ["ACTIVE"]
    item = _items(session, run.id)[cov["INACTIVE"]]
    assert item.status == "failed"
    assert item.error_code == "invalid_request"
    assert item.error_text == "A date of birth is needed."
    view = run_view(session, run.id)
    assert view is not None
    assert (view.passes[0].check_count, view.passes[0].failed) == (1, 1)


def test_recheck_runs_only_the_fixable_failures(session: Session) -> None:
    client = _Batches()
    deps = _deps(session, client)
    cov = _seed(session, "ACTIVE", "BADID", "SILENT")
    run, _ = start_run(session, deps, _USER, _START)
    assert _collect_until_settled(session, deps, run.id, _START) == "complete"

    row = session.get(PatientCoverageRow, cov["BADID"])
    assert row is not None
    row.member_id = "FIXED"
    session.flush()
    later = _START + timedelta(days=1)
    run, disclosed = recheck(session, deps, _USER, run.id, later)
    assert [c.id for c in disclosed] == [cov["BADID"]]
    assert client.sent()[-1] == ("FIXED", "MH", "87726")
    assert _collect_until_settled(session, deps, run.id, later) == "complete"

    item = _items(session, run.id)[cov["BADID"]]
    assert (item.status, item.error_code) == ("done", None)
    view = run_view(session, run.id)
    assert view is not None
    assert view.passes[-1].pass_kind == "recheck"
    assert view.check_count == 4
    with pytest.raises(NothingToRecheckError):
        recheck(session, deps, _USER, run.id, later)


def test_one_run_open_at_a_time(session: Session) -> None:
    deps = _deps(session, _Batches())
    _seed(session, "ACTIVE")
    run, _ = start_run(session, deps, _USER, _START)
    with pytest.raises(RefreshRunOpenError):
        start_run(session, deps, _USER, _START)
    with pytest.raises(RefreshRunOpenError):
        recheck(session, deps, _USER, run.id, _START)


def test_a_pass_stuck_past_a_day_fails_the_run(session: Session) -> None:
    client = _Batches()
    client.poll_eligibility_batch = lambda _batch_id: BatchPoll(results=[], finished=False)  # type: ignore[method-assign]
    deps = _deps(session, client)
    cov = _seed(session, "ACTIVE")
    run, _ = start_run(session, deps, _USER, _START)
    assert collect(session, deps, _USER, run.id, _START + timedelta(hours=1))[0] == "waiting"
    assert collect(session, deps, _USER, run.id, _START + timedelta(hours=25))[0] == "failed"
    item = _items(session, run.id)[cov["ACTIVE"]]
    assert (item.status, item.error_text) == ("failed", "No answer within 24 hours.")


def test_logs_carry_no_member_id_or_name(
    session: Session, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    deps = _deps(session, _Batches())
    _seed(session, "ACTIVE", "CARVE")
    run, _ = start_run(session, deps, _USER, _START)
    _collect_until_settled(session, deps, run.id, _START)
    for leak in ("ACTIVE", "CARVE", "BH-777", "Client", "19800101"):
        assert leak not in caplog.text
