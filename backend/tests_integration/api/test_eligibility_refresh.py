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
from app.claims.eligibility import BillingIdentity, EligibilityDeps
from app.claims.eligibility_refresh import (
    Disclosure,
    NothingToRecheckError,
    RefreshRunOpenError,
    collect,
    fail_run,
    next_collect,
    recheck,
    start_run,
)
from app.claims.eligibility_refresh_report import latest_run_id, report_view, run_view
from app.db import arm_current_user_id, set_tenant_schema
from app.db.eligibility_refresh_models import (
    EligibilityRefreshCheckRow,
    EligibilityRefreshItemRow,
    EligibilityRefreshPassRow,
)
from app.db.models import PatientClinicianRow, PatientCoverageRow, PatientRow, PayerRow
from app.models import User
from app.models.claims_transport import Payer
from app.models.eligibility_refresh import BatchCheck, BatchCheckResult, BatchPoll
from app.models.eligibility_wire import EligibilityResponse
from app.repositories.postgres.coverage import (
    PostgresPatientCoverageRepository,
    PostgresPayerRepository,
)
from app.repositories.postgres.patient import PostgresPatientRepository
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from tests_integration.api.test_enrollment_task_routes import (  # noqa: F401 — a fixture, used by name
    _SCHEMA,
    engine,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

_DB_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _DB_URL or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "clearinghouse"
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


def _no_benefits() -> dict[str, Any]:
    body = _fixture("eligibility_271_active.json")
    body["benefitsInformation"] = []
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


def _active_with(*lines: dict[str, Any]) -> dict[str, Any]:
    """The active 271 with extra mental-health benefit lines."""
    body = _fixture("eligibility_271_active.json")
    body["benefitsInformation"] = [*body["benefitsInformation"], *lines]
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
    ("THINX", "MH"): _thin(),
    ("THINX", "CF"): _fixture("eligibility_271_inactive.json"),
    ("THINX", "A6"): _no_benefits(),
    ("SILENT", "MH"): None,
    ("PLANCHG", "MH"): _fixture("eligibility_271_active.json"),
    ("PRIORAUTH", "MH"): _active_with(
        {"code": "1", "serviceTypeCodes": ["MH"], "authOrCertIndicator": "Y"}
    ),
    ("COPAY", "MH"): _active_with(
        {
            "code": "B",
            "serviceTypeCodes": ["MH"],
            "benefitAmount": "25",
            "timeQualifierCode": "27",
            "inPlanNetworkIndicatorCode": "Y",
        }
    ),
}


class _Batches:
    """Our batch Protocol, in memory: two polls to finish each batch.

    Every call fails if the run's session holds a transaction open across it.
    """

    def __init__(self) -> None:
        self.batches: dict[str, list[BatchCheck]] = {}
        self.names: list[str] = []
        self.polls: dict[str, int] = {}
        self.searched: list[str] = []
        self.session: Session | None = None
        self.calls = 0

    def _assert_released(self) -> None:
        assert self.session is not None, "attach the run's session through _deps"
        assert not self.session.in_transaction(), "a transaction is open across a vendor call"
        self.calls += 1

    def submit_eligibility_batch(self, checks: list[BatchCheck], *, name: str) -> str:
        self._assert_released()
        batch_id = f"batch-{len(self.batches) + 1}"
        self.batches[batch_id] = list(checks)
        self.names.append(name)
        return batch_id

    def poll_eligibility_batch(self, batch_id: str) -> BatchPoll:
        self._assert_released()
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
        self._assert_released()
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


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:  # noqa: F811 — the imported fixture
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
        # A collect commits mid-step, so what it learned about payers outlives the rollback.
        conn.execute(text("DELETE FROM platform.eligibility_payer_profiles"))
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
    if isinstance(client, _Batches):
        client.session = session
    return EligibilityDeps(
        client=client,  # type: ignore[arg-type]  # the batch half of the Protocol
        identity=BillingIdentity(npi="1999999984", organization_name="Test Practice"),
        coverage=PostgresPatientCoverageRepository(session),
        payers=PostgresPayerRepository(session),
        patients=PostgresPatientRepository(session),
    )


def _collect_until_settled(
    session: Session,
    deps: EligibilityDeps,
    run_id: str,
    start: datetime,
    sent: list[Disclosure] | None = None,
) -> str:
    """Call the collect job as the queue would, an hour apart, until the run settles."""
    state, now = "waiting", start
    for _ in range(20):
        now += timedelta(hours=1)
        state, disclosed = collect(session, deps, _USER, run_id, now)
        if sent is not None:
            sent += disclosed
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

    later: list[Disclosure] = []
    assert _collect_until_settled(session, deps, run.id, _START, later) == "complete"
    # Each disclosure names the payer the check went to, for the audit row.
    assert [(d.pass_kind, d.service_type, d.payer_id) for d in later] == [
        ("carveout", "MH", "BHADM"),
        ("service_type", "CF", "87726"),
        ("service_type", "A6", "87726"),
    ]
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
    # Each submit, poll and search ran with no transaction open on the session.
    assert client.calls == len(client.names) + sum(client.polls.values()) + 1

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


def test_the_next_collect_task_is_named_for_the_poll_it_is_for(session: Session) -> None:
    deps = _deps(session, _Batches())
    _seed(session, "ACTIVE")
    run, _ = start_run(session, deps, _USER, _START)
    first, delay = next_collect(session, run.id, _START + timedelta(seconds=0.5))
    assert (first, delay) == (f"eligibility-refresh-{run.id}-1-submitted-0", 120)
    # An early delivery of an older task changes nothing, so it queues the same name.
    stale = f"eligibility-refresh-{run.id}-1-planned-0"
    early = _START + timedelta(seconds=60)
    assert collect(session, deps, _USER, run.id, early, delivered_as=stale)[0] == "waiting"
    assert next_collect(session, run.id, early)[0] == first
    # The task named for this state is the poll, whatever the clock says.
    collect(session, deps, _USER, run.id, _START + timedelta(seconds=118), delivered_as=first)
    assert next_collect(session, run.id, _START)[0] == f"eligibility-refresh-{run.id}-1-submitted-1"


class _NeverFinished(_Batches):
    def poll_eligibility_batch(self, batch_id: str) -> BatchPoll:
        self._assert_released()
        return BatchPoll(results=[], finished=False)


def test_a_poll_whose_commit_rolled_back_does_not_end_the_chain(session: Session) -> None:
    deps = _deps(session, _NeverFinished())
    _seed(session, "ACTIVE")
    run, _ = start_run(session, deps, _USER, _START)
    task_a, _ = next_collect(session, run.id, _START)
    due = _START + timedelta(seconds=120)

    # A polls and queues its successor S, then its commit fails.
    collect(session, deps, _USER, run.id, due, delivered_as=task_a)
    task_s, s_delay = next_collect(session, run.id, due)
    session.rollback()

    # The queue retries A later; its successor has S's name, so the queue refuses it.
    retry = due + timedelta(seconds=10)
    collect(session, deps, _USER, run.id, retry, delivered_as=task_a)
    assert next_collect(session, run.id, retry)[0] == task_s

    # S arrives before the retry's poll is due, polls anyway, and queues a new name.
    arrives = due + timedelta(seconds=s_delay)
    assert collect(session, deps, _USER, run.id, arrives, delivered_as=task_s)[0] == "waiting"
    assert next_collect(session, run.id, arrives)[0] not in (task_a, task_s)


def test_a_successor_that_polls_from_the_state_before_its_name_queues_a_new_name(
    session: Session,
) -> None:
    deps = _deps(session, _NeverFinished())
    _seed(session, "ACTIVE")
    run, _ = start_run(session, deps, _USER, _START)
    task_a, _ = next_collect(session, run.id, _START)
    due = _START + timedelta(seconds=120)

    # A polls and queues its successor S, then its commit fails, and so do its retries.
    collect(session, deps, _USER, run.id, due, delivered_as=task_a)
    task_s, s_delay = next_collect(session, run.id, due, delivered_as=task_a)
    session.rollback()

    # S arrives while the state is still A's: its poll is due, so it polls.
    arrives = due + timedelta(seconds=s_delay)
    assert collect(session, deps, _USER, run.id, arrives, delivered_as=task_s)[0] == "waiting"
    task_s2, _ = next_collect(session, run.id, arrives, delivered_as=task_s)
    assert task_s2 == f"{task_s}-r1"

    # A late retry of A is early for the new poll; its successor is S's name, which
    # the queue refuses, so S2 stays the one queued successor.
    late = arrives + timedelta(seconds=30)
    assert collect(session, deps, _USER, run.id, late, delivered_as=task_a)[0] == "waiting"
    assert next_collect(session, run.id, late, delivered_as=task_a)[0] == task_s

    # S2 is the poll for its state even if delivered early, and moves the chain on.
    collect(session, deps, _USER, run.id, late, delivered_as=task_s2)
    after = next_collect(session, run.id, late, delivered_as=task_s2)[0]
    assert after == f"eligibility-refresh-{run.id}-1-submitted-2"


def test_a_suffixed_successor_that_polls_from_the_state_before_it_counts_on(
    session: Session,
) -> None:
    deps = _deps(session, _NeverFinished())
    _seed(session, "ACTIVE")
    run, _ = start_run(session, deps, _USER, _START)
    # S-r1, named for the second poll, arrives while the state is still the first.
    task = f"eligibility-refresh-{run.id}-1-submitted-1"
    due = _START + timedelta(seconds=120)
    collect(session, deps, _USER, run.id, due, delivered_as=f"{task}-r1")
    assert next_collect(session, run.id, due, delivered_as=f"{task}-r1")[0] == f"{task}-r2"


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
    assert [d.coverage.id for d in disclosed] == [cov["BADID"]]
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


def test_a_follow_up_answer_without_numbers_leaves_the_primary_answer(session: Session) -> None:
    client = _Batches()
    deps = _deps(session, client)
    cov = _seed(session, "THINX")
    run, _ = start_run(session, deps, _USER, _START)
    assert _collect_until_settled(session, deps, run.id, _START) == "complete"
    # CF came back inactive and A6 with no benefit lines; neither replaces MH's answer.
    assert [s for m, s, _ in client.sent() if m == "THINX"] == ["MH", "CF", "A6"]
    item = _items(session, run.id)[cov["THINX"]]
    primary = session.scalars(
        select(EligibilityRefreshPassRow.id).where(
            EligibilityRefreshPassRow.run_id == run.id,
            EligibilityRefreshPassRow.pass_kind == "primary",
        )
    ).one()
    assert (item.status, item.answered_by_pass_id) == ("done", primary)
    assert item.summary["status"] == "active"  # type: ignore[index]
    row = session.get(PatientCoverageRow, cov["THINX"])
    assert row is not None
    assert row.last_271 is not None
    primary_271 = EligibilityResponse.model_validate(_thin())
    assert row.last_271 == primary_271.model_dump(mode="json", exclude_none=True)


def test_a_refresh_answer_keeps_the_answer_before_it(session: Session) -> None:
    deps = _deps(session, _Batches())
    cov = _seed(session, "ACTIVE")
    earlier = _START - timedelta(days=60)
    deps.coverage.shift_answer(cov["ACTIVE"], _thin(), earlier)
    run, _ = start_run(session, deps, _USER, _START)
    assert _collect_until_settled(session, deps, run.id, _START) == "complete"
    row = session.get(PatientCoverageRow, cov["ACTIVE"])
    assert row is not None
    assert (row.previous_271, row.previous_verified_at) == (_thin(), earlier)
    assert row.last_271 not in (None, _thin())
    assert row.verified_at is not None
    assert row.verified_at > earlier


def test_a_run_nothing_collects_is_closed_by_the_next_start(session: Session) -> None:
    deps = _deps(session, _Batches())
    cov = _seed(session, "ACTIVE")
    stuck, _ = start_run(session, deps, _USER, _START)
    with pytest.raises(RefreshRunOpenError):
        start_run(session, deps, _USER, _START + timedelta(hours=23))
    fresh, _ = start_run(session, deps, _USER, _START + timedelta(hours=25))
    assert (stuck.status, fresh.status) == ("failed", "running")
    item = _items(session, stuck.id)[cov["ACTIVE"]]
    assert (item.status, item.error_code) == ("failed", "no_answer")


def test_a_run_the_worker_gives_up_on_is_failed(session: Session) -> None:
    deps = _deps(session, _Batches())
    _seed(session, "ACTIVE")
    run, _ = start_run(session, deps, _USER, _START)
    fail_run(session, run.id, _START, "The admin who started this refresh left.")
    assert run.status == "failed"
    assert start_run(session, deps, _USER, _START)[0].status == "running"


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


def _report_run(session: Session, *members: str) -> tuple[str, dict[str, str]]:
    """Seed, run to settled, and return the run id and member id -> patient id."""
    deps = _deps(session, _Batches())
    cov = _seed(session, *members)
    run, _ = start_run(session, deps, _USER, _START)
    with pytest.raises(RefreshRunOpenError):
        report_view(session, run.id)  # never a partial report
    assert _collect_until_settled(session, deps, run.id, _START) == "complete"
    patients = {m: session.get(PatientCoverageRow, c).patient_id for m, c in cov.items()}  # type: ignore[union-attr]
    return run.id, patients


def test_the_report_puts_each_client_in_the_first_group_that_applies(session: Session) -> None:
    members = ("COPAY", "PRIORAUTH", "CARVE", "BADID", "PLANCHG", "INACTIVE", "THIN")
    # The same plan as the 271's, spelled differently, is not a change.
    same_plan = _seed(session, "ACTIVE")
    session.get(PatientCoverageRow, same_plan["ACTIVE"]).plan_name = "gold plan  HMO"  # type: ignore[union-attr]
    run_id, patients = _report_run(session, *members)
    # The carve-out's 271 is the administrator's, so its plan is never compared.
    for member in ("PLANCHG", "CARVE"):
        session.scalars(
            select(PatientCoverageRow).where(PatientCoverageRow.patient_id == patients[member])
        ).one().plan_name = "Silver Plan PPO"
    session.flush()

    report = report_view(session, run_id)
    assert report is not None
    by_patient = {r.patient_id: r for r in report.rows}
    rows = {m: by_patient[p] for m, p in patients.items()}
    assert [r.group for r in report.rows] == [
        "coverage_ended",
        "plan_changed",
        "check_failed",
        "carveout",
        "authorization",
        "active",
        "active",
        "active",
    ]
    assert rows["INACTIVE"].group == "coverage_ended"
    assert (rows["PLANCHG"].plan_name, rows["PLANCHG"].plan_on_file) == (
        "Gold Plan HMO",
        "Silver Plan PPO",
    )
    assert (rows["BADID"].group, rows["BADID"].error_code) == ("check_failed", "72")
    carve = rows["CARVE"]
    assert (carve.group, carve.carveout_name) == ("carveout", "EXAMPLE BEHAVIORAL HEALTH")
    # The administrator answered, so its amounts are on the row.
    assert (carve.answered_by, carve.deductible_remaining_cents) == ("carveout", 0)
    assert rows["PRIORAUTH"].group == "authorization"
    assert (rows["COPAY"].group, rows["COPAY"].copay_cents) == ("active", 2500)
    assert rows["COPAY"].deductible_remaining_cents == 0
    assert (rows["THIN"].answered_by, rows["THIN"].answered_service_type) == ("service_type", "A6")
    assert rows["COPAY"].answered_by == "primary"
    assert (report.clients_checked, report.needs_action) == (8, 5)
    assert report.check_count == 11  # 8 primary, the carve-out, then CF and A6 for THIN
    assert rows["BADID"].first_name == "Client"
    assert latest_run_id(session) == run_id


def test_a_check_a_stopped_run_never_sent_is_reported_not_sent(session: Session) -> None:
    deps = _deps(session, _Batches())
    cov = _seed(session, "ACTIVE", "INACTIVE")
    run, _ = start_run(session, deps, _USER, _START)
    # The run stops with one check out and one still waiting to go.
    unsent = _items(session, run.id)[cov["INACTIVE"]]
    session.scalars(
        select(EligibilityRefreshCheckRow).where(EligibilityRefreshCheckRow.item_id == unsent.id)
    ).one().batch_id = None
    fail_run(session, run.id, _START, "The admin who started this refresh left.")
    report = report_view(session, run.id)
    assert report is not None
    codes = {r.patient_id: r.error_code for r in report.rows}
    patients = {m: session.get(PatientCoverageRow, c).patient_id for m, c in cov.items()}  # type: ignore[union-attr]
    assert codes == {patients["ACTIVE"]: "no_answer", patients["INACTIVE"]: "not_sent"}
    assert report.check_count == 1


def test_a_recheck_a_stopped_run_never_sent_is_reported_not_sent(session: Session) -> None:
    client = _Batches()
    deps = _deps(session, client)
    cov = _seed(session, "ACTIVE", "BADID")
    run, _ = start_run(session, deps, _USER, _START)
    assert _collect_until_settled(session, deps, run.id, _START) == "complete"
    session.get(PatientCoverageRow, cov["BADID"]).member_id = "FIXED"  # type: ignore[union-attr]
    later = _START + timedelta(days=1)
    recheck(session, deps, _USER, run.id, later)
    # The recheck stops before its check goes out; the item still holds the 72 answer.
    recheck_pass = session.scalars(
        select(EligibilityRefreshPassRow).where(
            EligibilityRefreshPassRow.run_id == run.id,
            EligibilityRefreshPassRow.pass_kind == "recheck",
        )
    ).one()
    session.scalars(
        select(EligibilityRefreshCheckRow).where(
            EligibilityRefreshCheckRow.pass_id == recheck_pass.id
        )
    ).one().batch_id = None
    fail_run(session, run.id, later, "The admin who started this refresh left.")
    report = report_view(session, run.id)
    assert report is not None
    patients = {m: session.get(PatientCoverageRow, c).patient_id for m, c in cov.items()}  # type: ignore[union-attr]
    codes = {r.patient_id: r.error_code for r in report.rows}
    assert codes == {patients["ACTIVE"]: None, patients["BADID"]: "not_sent"}
    assert report.check_count == 2


def test_a_client_in_two_groups_is_listed_once_with_the_other_noted(session: Session) -> None:
    run_id, patients = _report_run(session, "CARVE")
    item = session.scalars(
        select(EligibilityRefreshItemRow).where(EligibilityRefreshItemRow.run_id == run_id)
    ).one()
    item.summary = {**item.summary, "requires_authorization": True}  # type: ignore[dict-item]
    session.flush()
    report = report_view(session, run_id)
    assert report is not None
    [row] = report.rows
    assert (row.patient_id, row.group, row.also) == (
        patients["CARVE"],
        "carveout",
        ["authorization"],
    )


def test_a_reader_sees_only_the_clients_they_have_access_to(session: Session) -> None:
    run_id, patients = _report_run(session, "ACTIVE", "INACTIVE")
    colleague = str(uuid.uuid4())
    arm_current_user_id(session, colleague)  # a grant row is written as its holder
    session.add(
        PatientClinicianRow(
            patient_id=patients["ACTIVE"],
            user_id=colleague,
            granted_by=_USER_ID,
            role="co_treating",
        )
    )
    session.flush()
    report = report_view(session, run_id)
    assert report is not None
    assert [r.patient_id for r in report.rows] == [patients["ACTIVE"]]
    assert (report.clients_checked, report.check_count, report.needs_action) == (1, 1, 0)
