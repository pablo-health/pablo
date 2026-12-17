# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Payer profiles on a real practice schema: a run teaches them, the next run follows them.

The clearinghouse double answers by (payer id, member id, service type), so a
check sent straight to an administrator gets the administrator's answer.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from app.claims.clearinghouse import ClearinghouseUnavailableError
from app.claims.eligibility_refresh import collect, start_run
from app.claims.eligibility_refresh_report import latest_run_id, report_view, run_view
from app.claims.payer_profiles import TablePayerProfileProvider, known_carveout
from app.db import arm_current_user_id, set_tenant_schema
from app.db.eligibility_refresh_models import EligibilityRefreshItemRow
from app.db.models import PatientCoverageRow, PayerRow
from app.db.payer_profile_models import EligibilityPayerProfileRow
from app.db.provisioning import create_practice_schema
from app.models.eligibility_refresh import (
    BatchCheck,
    BatchCheckResult,
    BatchPoll,
    PayerProfile,
    ServiceTypeCount,
)
from app.models.eligibility_wire import EligibilityResponse
from sqlalchemy import delete, select, text

from tests_integration.api.test_eligibility_refresh import (  # noqa: F401 — fixtures, used by name
    _SCHEMA,
    _START,
    _USER,
    _USER_ID,
    _Batches,
    _carveout_without_payer_id,
    _collect_until_settled,
    _deps,
    _fixture,
    _seed,
    _thin,
    engine,
    pytestmark,
    session,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Mapping
    from datetime import datetime

    from app.models.claims_transport import Payer
    from sqlalchemy import Engine
    from sqlalchemy.orm import Session

_CARD = "87726"
_CARVING = "BCBS1"
_ADMIN = "BHADM"
_ACTIVE = _fixture("eligibility_271_active.json")
_THINS = ("THIN1", "THIN2", "THIN3")
_CARVES = ("CARVE1", "CARVE2", "CARVE3")

#: (payer id, member id, service type) -> the 271.
_ANSWERS: dict[tuple[str, str, str], dict[str, Any]] = {
    **{(_CARD, m, "MH"): _thin() for m in _THINS},
    **{(_CARD, m, "CF"): _thin() for m in _THINS},
    **{(_CARD, m, "A6"): _ACTIVE for m in _THINS},
    **{
        (_CARD, "BADID", st): _fixture("eligibility_271_aaa_invalid_member_id.json")
        for st in ("MH", "A6")
    },
    **{(_CARVING, m, "MH"): _carveout_without_payer_id() for m in _CARVES},
    (_ADMIN, "BH-777", "MH"): _ACTIVE,
    # Sent straight to the administrator, the check carries the card's member id.
    **{(_ADMIN, m, "MH"): _ACTIVE for m in _CARVES},
}


#: Later, the plan dropped its carve-out: the payer answers, the administrator rejects.
_DROPPED: dict[tuple[str, str, str], dict[str, Any]] = {
    **_ANSWERS,
    **{(_CARVING, m, "MH"): _ACTIVE for m in _CARVES},
    **{(_ADMIN, m, "MH"): _fixture("eligibility_271_aaa_invalid_member_id.json") for m in _CARVES},
}


class _ByPayer(_Batches):
    answers = _ANSWERS

    def poll_eligibility_batch(self, batch_id: str) -> BatchPoll:
        results = []
        for check in self.batches[batch_id]:
            req = check.request
            stc = req.encounter.serviceTypeCodes[0]  # type: ignore[union-attr]
            body = self.answers[(req.tradingPartnerServiceId, req.subscriber.memberId, stc)]
            results.append(
                BatchCheckResult(
                    check_id=check.check_id, response=EligibilityResponse.model_validate(body)
                )
            )
        return BatchPoll(results=results, finished=True)


def _seed_all(db: Session, carves: tuple[str, ...] = _CARVES) -> dict[str, str]:
    """Three thin-on-MH clients and a bad member id at one payer; the carve-outs at another."""
    _seed(db, *_THINS, "BADID")
    carving = _seed(db, *carves)
    payer_row_id = str(uuid.uuid4())
    db.add(
        PayerRow(
            id=payer_row_id,
            name="Blue Plan",
            payer_id=_CARVING,
            created_at=_START,
            updated_at=_START,
        )
    )
    db.flush()
    for coverage_id in carving.values():
        coverage = db.get(PatientCoverageRow, coverage_id)
        assert coverage is not None
        coverage.payer_id = payer_row_id
    db.flush()
    return carving


def _run(db: Session, client: _Batches, start: datetime) -> int:
    deps = _deps(db, client)
    run, _ = start_run(db, deps, _USER, start)
    assert _collect_until_settled(db, deps, run.id, start) == "complete"
    view = run_view(db, run.id)
    assert view is not None
    return view.check_count


def _profiles(db: Session) -> dict[str, PayerProfile]:
    return TablePayerProfileProvider(db).read([_CARD, _CARVING, _ADMIN])


def test_a_run_teaches_each_payer_its_profile_in_payer_level_counts_only(
    session: Session,  # noqa: F811 — the imported fixture
) -> None:
    _seed_all(session)
    _run(session, _ByPayer(), _START)

    learned = _profiles(session)
    card, carving, admin = learned[_CARD], learned[_CARVING], learned[_ADMIN]
    assert {st: (c.checks, c.answered) for st, c in card.service_types.items()} == {
        "MH": (4, 0),
        "CF": (3, 0),
        "A6": (3, 3),
    }
    assert card.pass_checks == {"primary": 4, "service_type": 6}
    assert card.reject_codes == {"72": 1}
    assert card.follow_ups == {"CF": [False], "A6": [True]}
    assert card.median_response_seconds == 3600  # the double answers on the first hourly poll
    [carveout] = carving.carveouts
    assert (carveout.administrator_payer_id, carveout.count, carving.answered) == (_ADMIN, 3, 3)
    assert admin.service_types["MH"].answered == 3
    assert admin.pass_checks == {"carveout": 3}

    report = report_view(session, latest_run_id(session) or "")
    assert report is not None
    assert [(p.name, p.payer_id) for p in report.payers] == [
        ("Blue Plan", _CARVING),
        ("UnitedHealthcare", _CARD),
    ]

    rows = session.scalars(select(EligibilityPayerProfileRow)).all()
    columns = set(EligibilityPayerProfileRow.__table__.columns.keys())
    assert columns == {"payer_id", "profile", "updated_at"}
    stored = json.dumps([r.profile for r in rows])
    for client_field in ("member", "name", "birth", "dob", "patient", "client", "practice"):
        assert not any(client_field in key for key in _keys([r.profile for r in rows]))
    for seeded in (*_THINS, *_CARVES, "BADID", "BH-777", "Client", "Thin1", "Carve1", _USER.id):
        assert seeded not in stored


def _keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return {str(k) for k in value} | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


def test_the_next_run_leads_with_what_worked_and_skips_the_card_for_a_known_carveout(
    session: Session,  # noqa: F811 — the imported fixture
) -> None:
    _seed_all(session)
    first = _run(session, _ByPayer(), _START)

    client = _ByPayer()
    second = _run(session, client, _START + timedelta(days=1))

    assert (first, second) == (16, 7)
    sent = set(client.sent())
    assert {(m, "A6", _CARD) for m in _THINS} <= sent
    assert {(m, "MH", _ADMIN) for m in _CARVES} <= sent
    assert not any(payer == _CARVING for _, _, payer in sent)


class _Dropped(_ByPayer):
    answers = _DROPPED


def test_a_carveout_the_administrator_rejects_falls_back_to_the_card_and_is_unlearned(
    session: Session,  # noqa: F811 — the imported fixture
) -> None:
    _seed_all(session)
    _run(session, _ByPayer(), _START)

    client = _Dropped()
    _run(session, client, _START + timedelta(days=1))

    sent = client.sent()
    for member in _CARVES:
        assert sent.index((member, "MH", _ADMIN)) < sent.index((member, "MH", _CARVING))
    run_id = latest_run_id(session)
    statuses = session.scalars(
        select(EligibilityRefreshItemRow.status).where(EligibilityRefreshItemRow.run_id == run_id)
    ).all()
    assert sorted(statuses) == ["done"] * 6 + ["failed"]  # only BADID, as on the first run
    carving = _profiles(session)[_CARVING]
    assert (carving.answered, [c.count for c in carving.carveouts]) == (6, [3])

    third = _Dropped()
    _run(session, third, _START + timedelta(days=2))
    assert {(m, "MH", _CARVING) for m in _CARVES} <= set(third.sent())
    assert not any(payer == _ADMIN for _, _, payer in third.sent())


#: Another practice's clients on the same payer id, in a plan that does not carve out.
#: The administrator would still answer active for them.
_NOT_CARVED: dict[tuple[str, str, str], dict[str, Any]] = {
    **_ANSWERS,
    **{(_CARVING, m, "MH"): _ACTIVE for m in _CARVES},
}


class _NotCarved(_ByPayer):
    answers = _NOT_CARVED


@pytest.fixture(scope="module")
def other_practice(engine: Engine) -> Iterator[str]:  # noqa: F811 — the imported fixture
    schema = f"{_SCHEMA}_b"
    create_practice_schema(engine, schema)
    yield schema
    with engine.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        conn.commit()


def test_another_practices_carveouts_never_route_this_practices_clients(
    session: Session,  # noqa: F811 — the imported fixture
    other_practice: str,
) -> None:
    """Profiles are shared; a client goes straight to an administrator only on its own answer."""
    _seed_all(session)
    _run(session, _ByPayer(), _START)
    assert _profiles(session)[_CARVING].carveouts[0].administrator_payer_id == _ADMIN

    set_tenant_schema(session, other_practice)
    arm_current_user_id(session, _USER_ID)
    _seed_all(session)
    client = _NotCarved()
    _run(session, client, _START + timedelta(days=1))

    assert {(m, "MH", _CARVING) for m in _CARVES} <= set(client.sent())
    assert not any(payer == _ADMIN for _, _, payer in client.sent())
    second = _NotCarved()
    _run(session, second, _START + timedelta(days=2))
    assert not any(payer == _ADMIN for _, _, payer in second.sent())


def test_a_known_carveout_needs_the_same_coverage_to_have_named_it(
    session: Session,  # noqa: F811 — the imported fixture
) -> None:
    """A client whose coverage changed since the run that named the administrator asks the card."""
    coverages = _seed_all(session)
    _run(session, _ByPayer(), _START)
    moved = session.get(PatientCoverageRow, coverages["CARVE1"])
    assert moved is not None
    moved.active = False
    session.flush()
    session.add(
        PatientCoverageRow(
            id=str(uuid.uuid4()),
            patient_id=moved.patient_id,
            payer_id=moved.payer_id,
            member_id="CARVE1",
            subscriber_relationship="self",
            active=True,
            created_at=_START,
            updated_at=_START,
        )
    )
    session.flush()

    client = _ByPayer()
    _run(session, client, _START + timedelta(days=1))
    sent = client.sent()
    # The card's answer names the administrator again, with the member id it gives.
    assert sent.index(("CARVE1", "MH", _CARVING)) < sent.index(("BH-777", "MH", _ADMIN))
    assert {("CARVE2", "MH", _ADMIN), ("CARVE3", "MH", _ADMIN)} <= set(sent)
    assert [m for m, _, payer in sent if payer == _CARVING] == ["CARVE1"]


#: Ten, so one client's answer without a carve-out leaves the profile naming it (10 of 11).
_MANY = tuple(f"CARVE{n}" for n in range(1, 11))
_INVALID = _fixture("eligibility_271_aaa_invalid_member_id.json")


_LEARNING: dict[tuple[str, str, str], dict[str, Any]] = {
    **_ANSWERS,
    **{(_CARVING, m, "MH"): _carveout_without_payer_id() for m in _MANY},
    **{(_ADMIN, m, "MH"): _ACTIVE for m in _MANY},
}

#: CARVE1's plan stopped carving out: the administrator rejects it, its payer answers.
_ONE_LEFT: dict[tuple[str, str, str], dict[str, Any]] = {
    **_LEARNING,
    (_ADMIN, "CARVE1", "MH"): _INVALID,
    (_CARVING, "CARVE1", "MH"): _ACTIVE,
}

#: As the administrator might: it answers CARVE1 active again.
_ADMIN_AGAIN: dict[tuple[str, str, str], dict[str, Any]] = {
    **_ONE_LEFT,
    (_ADMIN, "CARVE1", "MH"): _ACTIVE,
}


class _Learning(_ByPayer):
    answers = _LEARNING


class _OneLeft(_ByPayer):
    answers = _ONE_LEFT


class _AdminStillAnswers(_ByPayer):
    answers = _ADMIN_AGAIN


def test_a_known_carveout_routes_on_the_clients_latest_answer_not_an_older_one(
    session: Session,  # noqa: F811 — the imported fixture
) -> None:
    """Same coverage throughout: an earlier answer named the administrator, the latest did not."""
    _seed_all(session, _MANY)
    _run(session, _Learning(), _START)
    second = _OneLeft()
    _run(session, second, _START + timedelta(days=1))
    assert [m for m, _, payer in second.sent() if payer == _CARVING] == ["CARVE1"]
    carveout = known_carveout(_profiles(session)[_CARVING])
    assert carveout is not None
    assert carveout.administrator_payer_id == _ADMIN

    third = _AdminStillAnswers()
    _run(session, third, _START + timedelta(days=2))
    sent = third.sent()
    assert [m for m, _, payer in sent if payer == _CARVING] == ["CARVE1"]
    assert ("CARVE1", "MH", _ADMIN) not in sent
    assert {(m, "MH", _ADMIN) for m in _MANY[1:]} <= set(sent)


class _SearchFailsOnce(_ByPayer):
    """The administrator search times out once, after the first checks' answers are committed."""

    failed = 0

    def search_payers(self, query: str) -> list[Payer]:
        if not self.failed:
            self.failed += 1
            raise ClearinghouseUnavailableError("timeout")
        return super().search_payers(query)


def test_a_step_that_fails_after_its_mid_step_commit_learns_the_same_on_its_retry(
    session: Session,  # noqa: F811 — the imported fixture
) -> None:
    _seed_all(session)
    _run(session, _ByPayer(), _START)
    clean = {p: v.model_dump() for p, v in _profiles(session).items()}
    session.execute(delete(EligibilityPayerProfileRow))

    client = _SearchFailsOnce()
    deps = _deps(session, client)
    start = _START + timedelta(days=1)
    run, _ = start_run(session, deps, _USER, start)
    now = start + timedelta(hours=1)
    with pytest.raises(ClearinghouseUnavailableError):
        collect(session, deps, _USER, run.id, now)
    session.rollback()  # as the route does; the queue then retries the step
    assert _collect_until_settled(session, deps, run.id, now) == "complete"

    assert client.failed == 1
    assert {p: v.model_dump() for p, v in _profiles(session).items()} == clean
    assert set(clean) == {_CARD, _CARVING, _ADMIN}


class _SubmitFailsOnce(_ByPayer):
    """The next pass's submit, inside collect, dies after the finished pass's counts."""

    submits = 0  # not `calls`: _Batches already counts submits under that name

    def submit_eligibility_batch(self, checks: list[BatchCheck], *, name: str) -> str:
        self.submits += 1
        if self.submits == 2:  # 1 is start_run's primary submit; 2 is inside collect
            raise RuntimeError("worker died mid-call")
        return super().submit_eligibility_batch(checks, name=name)


def test_a_step_that_fails_on_the_next_pass_submit_keeps_the_finished_pass_counts(
    session: Session,  # noqa: F811 — the imported fixture
) -> None:
    _seed_all(session)
    _run(session, _ByPayer(), _START)
    clean = {p: v.model_dump() for p, v in _profiles(session).items()}
    session.execute(delete(EligibilityPayerProfileRow))

    client = _SubmitFailsOnce()
    deps = _deps(session, client)
    start = _START + timedelta(days=1)
    run, _ = start_run(session, deps, _USER, start)
    now = start + timedelta(hours=1)
    with pytest.raises(RuntimeError):
        collect(session, deps, _USER, run.id, now)
    session.rollback()
    _collect_until_settled(session, deps, run.id, now)

    # The failed batch's checks are never answered, so only payers counted before it compare.
    after = {p: v.model_dump() for p, v in _profiles(session).items()}
    assert {p: after.get(p) for p in (_CARD, _CARVING)} == {p: clean[p] for p in (_CARD, _CARVING)}


def test_a_payer_id_that_never_answers_gets_no_profile(
    session: Session,  # noqa: F811 — the imported fixture
) -> None:
    """Every check rejected, as a mistyped Payer ID's would be: it never becomes a shared key."""
    _seed(session, "BADID")
    _run(session, _ByPayer(), _START)
    assert session.scalars(select(EligibilityPayerProfileRow)).all() == []


class _Stub:
    """A deployment's own provider: its profile says payer 87726 answers on A6."""

    def __init__(self) -> None:
        self.recorded: list[dict[str, PayerProfile]] = []

    def read(self, payer_ids: Collection[str]) -> dict[str, PayerProfile]:
        lead = PayerProfile(payer_id=_CARD, service_types={"A6": ServiceTypeCount(answered=9)})
        return {_CARD: lead} if _CARD in payer_ids else {}

    def record(self, deltas: Mapping[str, PayerProfile], now: datetime) -> None:
        self.recorded.append(dict(deltas))


def test_the_engine_reaches_profiles_only_through_its_provider(
    session: Session,  # noqa: F811 — the imported fixture
) -> None:
    _seed(session, *_THINS)
    stub, client = _Stub(), _ByPayer()
    deps = _deps(session, client)
    run, _ = start_run(session, deps, _USER, _START, stub)
    collect(session, deps, _USER, run.id, _START + timedelta(hours=1), profiles=stub)

    assert {(m, "A6", _CARD) for m in _THINS} == set(client.sent())
    assert [sorted(d) for d in stub.recorded] == [[_CARD]]
    assert session.scalars(select(EligibilityPayerProfileRow)).all() == []
