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

from app.claims.eligibility_refresh import collect, latest_run_id, run_view, start_run
from app.claims.eligibility_refresh_report import report_view
from app.claims.payer_profiles import TablePayerProfileProvider
from app.db.eligibility_refresh_models import EligibilityRefreshItemRow
from app.db.models import PatientCoverageRow, PayerRow
from app.db.payer_profile_models import EligibilityPayerProfileRow
from app.models.eligibility_refresh import (
    BatchCheckResult,
    BatchPoll,
    PayerProfile,
    ServiceTypeCount,
)
from app.models.eligibility_wire import EligibilityResponse
from sqlalchemy import select

from tests_integration.api.test_eligibility_refresh import (  # noqa: F401 — fixtures, used by name
    _START,
    _USER,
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
    from collections.abc import Collection, Mapping
    from datetime import datetime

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


def _seed_all(db: Session) -> None:
    """Three thin-on-MH clients and a bad member id at one payer; three carve-outs at another."""
    _seed(db, *_THINS, "BADID")
    carving = _seed(db, *_CARVES)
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
