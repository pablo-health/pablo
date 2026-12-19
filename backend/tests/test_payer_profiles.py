# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Payer profiles: how counts add up, the rules a run takes from them, and the reads."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from app.api_errors import ForbiddenError, register_exception_handlers
from app.auth.service import get_current_user, require_active_subscription, require_baa_acceptance
from app.claims.eligibility_refresh_payers import hints
from app.claims.eligibility_refresh_plan import PassState
from app.claims.payer_profiles import (
    FOLLOW_UP_RUNS,
    MIN_EVIDENCE,
    count_answer,
    count_check,
    count_follow_up,
    known_carveout,
    lead_service_type,
    merged,
    skipped_follow_ups,
)
from app.db import get_db_session
from app.models import User
from app.models.eligibility_refresh import (
    PayerProfile,
    RefreshReportPayer,
    RefreshReportResponse,
    ServiceTypeCount,
)
from app.repositories.audit import InMemoryAuditRepository
from app.routes import eligibility_refresh as routes
from app.services import AuditService, get_audit_service
from fastapi import FastAPI
from fastapi.testclient import TestClient

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping


def _profile(**answered: int) -> PayerProfile:
    return PayerProfile(
        payer_id="P1",
        service_types={
            st: ServiceTypeCount(checks=n + 1, answered=n) for st, n in answered.items()
        },
    )


class TestLeadServiceType:
    def test_no_profile_leads_with_mh(self) -> None:
        assert lead_service_type(None) == "MH"

    def test_the_service_type_that_found_benefits_most(self) -> None:
        assert lead_service_type(_profile(MH=1, A6=MIN_EVIDENCE)) == "A6"

    def test_too_few_answers_change_nothing(self) -> None:
        assert lead_service_type(_profile(A6=MIN_EVIDENCE - 1)) == "MH"

    def test_a_tie_keeps_the_usual_order(self) -> None:
        assert lead_service_type(_profile(MH=5, CF=5)) == "MH"


class TestKnownCarveout:
    def _named(self, named: int, answered: int, payer_id: str | None = "BH1") -> PayerProfile:
        deltas: dict[str, PayerProfile] = {}
        for n in range(answered):
            count_answer(deltas, "P1", "Behavioral Admin" if n < named else None, payer_id)
        return deltas["P1"]

    def test_named_in_nearly_every_answer(self) -> None:
        found = known_carveout(self._named(10, 10))
        assert found is not None
        assert (found.administrator, found.administrator_payer_id) == ("Behavioral Admin", "BH1")

    def test_a_payer_that_carves_out_only_some_plans_is_asked_first(self) -> None:
        assert known_carveout(self._named(6, 10)) is None

    def test_too_few_answers(self) -> None:
        assert known_carveout(self._named(MIN_EVIDENCE - 1, MIN_EVIDENCE - 1)) is None

    def test_an_administrator_with_no_payer_id_cannot_be_sent_to(self) -> None:
        assert known_carveout(self._named(10, 10, payer_id=None)) is None


class TestSkippedFollowUps:
    def _runs(self, *found: bool) -> PayerProfile:
        profile = PayerProfile(payer_id="P1")
        for f in found:
            deltas: dict[str, PayerProfile] = {}
            count_follow_up(deltas, "P1", "CF", found=f)
            profile = merged(profile, deltas["P1"])
        return profile

    def test_nothing_found_in_the_last_n_runs_is_skipped(self) -> None:
        assert skipped_follow_ups(self._runs(True, *[False] * FOLLOW_UP_RUNS)) == {"CF"}

    def test_fewer_runs_still_ask(self) -> None:
        assert skipped_follow_ups(self._runs(*[False] * (FOLLOW_UP_RUNS - 1))) == frozenset()

    def test_one_find_in_the_window_keeps_it(self) -> None:
        assert skipped_follow_ups(self._runs(False, True, False)) == frozenset()


_THIN = {"status": "active", "checked_at": "2026-12-01T00:00:00Z"}
_FULL = {**_THIN, "copay_cents": 2500}


def _skips(*items: SimpleNamespace, passes: tuple[PassState, ...] = ()) -> dict[str, frozenset]:
    profile = PayerProfile(payer_id="P1", follow_ups={"CF": [False] * FOLLOW_UP_RUNS})
    reader = MagicMock()
    reader.read.return_value = {"P1": profile}
    card = {i.id: ("P2" if i.id == "z" else "P1") for i in items}
    learned = hints(items, card, reader, passes)  # type: ignore[arg-type]  # rows' read fields only
    return {item_id: skip for item_id, (_, skip) in learned.items()}


def _item(item_id: str, summary: dict | None = _THIN) -> SimpleNamespace:
    status = "done" if summary else "pending"
    return SimpleNamespace(id=item_id, status=status, summary=summary, carveout_payer_id=None)


def test_one_thin_item_per_payer_still_asks_a_skipped_follow_up() -> None:
    """So a skip is tested every run, and lifts once the service type finds benefits."""
    skips = _skips(_item("b"), _item("a"), _item("c"), _item("z"))
    assert skips == {"a": frozenset(), "b": {"CF"}, "c": {"CF"}, "z": frozenset()}


def test_the_tester_is_a_client_a_follow_up_would_ask() -> None:
    """A first answer with numbers takes no follow-up, so it cannot test the skip."""
    skips = _skips(_item("a", _FULL), _item("b", None), _item("c"), _item("d"))
    assert skips == {"a": {"CF"}, "b": {"CF"}, "c": frozenset(), "d": {"CF"}}


def test_the_tester_stays_once_a_follow_up_fills_its_answer() -> None:
    """Otherwise the next client would be unskipped mid-run and drop out of the chain."""
    followed = (PassState("service_type", "CF", frozenset({"a"})),)
    skips = _skips(_item("a", _FULL), _item("c"), passes=followed)
    assert skips == {"a": frozenset(), "c": {"CF"}}


def test_merging_adds_counts_and_keeps_the_latest_samples() -> None:
    deltas: dict[str, PayerProfile] = {}
    count_check(
        deltas, "P1", "primary", "MH", responded=True, found=True, reject_codes=[], seconds=120
    )
    count_check(
        deltas,
        "P1",
        "primary",
        "MH",
        responded=False,
        found=False,
        reject_codes=["72"],
        seconds=360,
    )
    once = merged(PayerProfile(payer_id="P1"), deltas["P1"])
    twice = merged(once, deltas["P1"])
    assert twice.service_types["MH"] == ServiceTypeCount(checks=4, answered=2)
    assert twice.pass_checks == {"primary": 4}
    assert twice.reject_codes == {"72": 2}
    assert twice.responses == 2
    assert twice.median_response_seconds == 240
    assert once.service_types["MH"].checks == 2  # merging copies; it never changes its input


class _Profiles:
    def __init__(self, *profiles: PayerProfile) -> None:
        self._held = {p.payer_id: p for p in profiles}

    def read(self, payer_ids: Collection[str]) -> dict[str, PayerProfile]:
        return {i: self._held[i] for i in payer_ids if i in self._held}

    def record(self, deltas: Mapping[str, PayerProfile], now: datetime) -> None:
        raise AssertionError("a read route records nothing")


def _not_an_admin() -> None:
    raise ForbiddenError("Only a practice admin", code="NOT_PRACTICE_ADMIN")


@pytest.fixture
def api() -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(routes.router)
    app.include_router(routes.profiles_router)
    now = datetime.now(UTC)
    member = User(id="u2", email="c@example.com", name="C", created_at=now, baa_accepted_at=now)
    for dep in (require_baa_acceptance, require_active_subscription, get_current_user):
        app.dependency_overrides[dep] = lambda: member
    session = MagicMock()
    app.dependency_overrides[get_db_session] = lambda: session
    app.dependency_overrides[get_audit_service] = lambda: AuditService(InMemoryAuditRepository())
    app.dependency_overrides[routes.get_payer_profiles] = lambda: _Profiles(_LEARNED)
    return TestClient(app)


_LEARNED = PayerProfile(
    payer_id="87726",
    answered=4,
    service_types={"A6": ServiceTypeCount(checks=44, answered=41)},
    reject_codes={"72": 2},
)


def test_a_practice_admin_reads_a_payer_profile_and_it_holds_payer_counts_only(
    api: TestClient,
) -> None:
    overrides = api.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[routes.require_practice_admin] = _not_an_admin
    assert api.get("/api/eligibility/payer-profiles/87726").status_code == 403

    overrides[routes.require_practice_admin] = lambda: None
    resp = api.get("/api/eligibility/payer-profiles/87726")
    assert resp.status_code == 200
    body = resp.json()
    assert body["service_types"] == {"A6": {"checks": 44, "answered": 41}}
    assert set(body) == {
        "payer_id",
        "answered",
        "responses",
        "service_types",
        "carveouts",
        "pass_checks",
        "reject_codes",
        "follow_ups",
        "response_seconds",
        "median_response_seconds",
    }
    assert api.get("/api/eligibility/payer-profiles/00000").status_code == 404


def test_the_report_carries_what_is_known_about_each_payer_in_it(
    api: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    report = RefreshReportResponse(
        run_id="run-1",
        started_at=now,
        finished_at=now,
        clients_checked=0,
        check_count=0,
        needs_action=0,
        rows=[],
        payers=[
            RefreshReportPayer(payer_id="87726", name="United"),
            RefreshReportPayer(payer_id="11111", name="New Payer"),
        ],
    )
    monkeypatch.setattr(routes, "report_view", lambda _s, _id: report)
    api.app.dependency_overrides[routes.require_practice_admin] = lambda: None  # type: ignore[attr-defined]
    payers = api.get("/api/eligibility/refresh-runs/run-1/report").json()["payers"]
    assert [(p["name"], p["profile"] and p["profile"]["reject_codes"]) for p in payers] == [
        ("United", {"72": 2}),
        ("New Payer", None),
    ]
