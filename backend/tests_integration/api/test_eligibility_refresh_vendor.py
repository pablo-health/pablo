# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The refresh run through the vendor adapter: over the stand-in clearinghouse,
and when a batch submit fails.

The run, seeding and session come from ``test_eligibility_refresh``; here the
clearinghouse is the real adapter over HTTP, or a double whose submit fails.
"""

from __future__ import annotations

import os
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from app.claims.clearinghouse import (
    ClearinghouseAccessDeniedError,
    ClearinghouseBatchNotAcceptedError,
    ClearinghouseError,
    ClearinghouseUnavailableError,
)
from app.claims import eligibility_refresh
from app.claims.eligibility_refresh import UNCONFIRMED, collect, fail_run, start_run
from app.claims.eligibility_refresh_report import report_view
from app.db.eligibility_refresh_models import EligibilityRefreshRunRow
from app.db.models import PatientCoverageRow
from app.models.eligibility_refresh import BatchPoll
from tests.test_fake_clearinghouse_eligibility import client  # noqa: F401 — a fixture, used by name

from tests_integration.api.test_eligibility_refresh import (  # noqa: F401 — fixtures, used by name
    _START,
    _USER,
    _Batches,
    _collect_until_settled,
    _deps,
    _items,
    _seed,
    engine,
    session,
)

if TYPE_CHECKING:
    from app.claims.eligibility import EligibilityDeps
    from app.claims.stedi import StediClearinghouseClient
    from app.models.eligibility_refresh import BatchCheck
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL") or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_TAG = "R7Q2"
#: The proof's six prefixes, and the report group each must land in.
_PROOF_GROUPS = {
    "ACTIVECOPAY": "active",
    "INACTIVE": "coverage_ended",
    "PLANCHANGED": "plan_changed",
    "AAA72": "check_failed",
    "CARVEOUT": "carveout",
    "PRIORAUTH": "authorization",
}


def test_a_run_over_the_stand_in_settles_every_scenario(
    session: Session,  # noqa: F811 — the imported fixture
    client: StediClearinghouseClient,  # noqa: F811 — the imported fixture
) -> None:
    members = [f"{p}{_TAG}" for p in (*_PROOF_GROUPS, "CARVEOUTNOADMIN", "THINMH")]
    cov = _seed(session, *members)
    # The plan on file is the one the payer had before; PLANCHANGED's 271 names another.
    session.get(PatientCoverageRow, cov[f"PLANCHANGED{_TAG}"]).plan_name = "Gold Plan HMO"  # type: ignore[union-attr]
    deps = _deps(session, client)  # type: ignore[arg-type]  # the real adapter, not the double

    run, disclosed = start_run(session, deps, _USER, _START)
    assert len(disclosed) == len(members)
    assert _collect_until_settled(session, deps, run.id, _START) == "complete"

    report = report_view(session, run.id)
    assert report is not None
    patients = {
        m: session.get(PatientCoverageRow, c).patient_id  # type: ignore[union-attr]
        for m, c in cov.items()
    }
    rows = {r.patient_id: r for r in report.rows}
    for prefix, group in _PROOF_GROUPS.items():
        assert rows[patients[f"{prefix}{_TAG}"]].group == group, prefix
    carve = rows[patients[f"CARVEOUT{_TAG}"]]
    assert (carve.answered_by, carve.carveout_name) == ("carveout", "EXAMPLE BEHAVIORAL HEALTH")
    unlisted = _items(session, run.id)[cov[f"CARVEOUTNOADMIN{_TAG}"]]
    assert (unlisted.carveout_name, unlisted.carveout_payer_id) == (
        "UNLISTED BEHAVIORAL HEALTH",
        None,
    )
    thin = rows[patients[f"THINMH{_TAG}"]]
    assert (thin.answered_by, thin.answered_service_type) == ("service_type", "A6")
    # 8 primary, the one reachable carve-out, then CF and A6 for THINMH.
    assert report.check_count == 11


class _Refusing(_Batches):
    """Refuses the first ``refusals`` submits whole, then takes them."""

    def __init__(self, refusals: int) -> None:
        super().__init__()
        self.refusals = refusals
        self.attempts = 0

    def submit_eligibility_batch(self, checks: list[BatchCheck], *, name: str) -> str:
        self.attempts += 1
        if self.attempts <= self.refusals:
            raise ClearinghouseBatchNotAcceptedError("refused")
        return super().submit_eligibility_batch(checks, name=name)


def test_a_refused_submit_is_sent_again_later_in_the_pass(
    session: Session,  # noqa: F811 — the imported fixture
) -> None:
    double = _Refusing(refusals=1)
    deps = _deps(session, double)
    _seed(session, "ACTIVE")

    run, disclosed = start_run(session, deps, _USER, _START)
    assert disclosed == []
    assert run.status == "running"
    assert double.batches == {}

    state, disclosed = collect(session, deps, _USER, run.id, _START + timedelta(minutes=5))
    assert (state, len(disclosed), len(double.batches)) == ("waiting", 1, 1)
    assert _collect_until_settled(session, deps, run.id, _START) == "complete"
    assert double.attempts == 2


def test_a_submit_refused_every_time_fails_the_run(
    session: Session,  # noqa: F811 — the imported fixture
) -> None:
    double = _Refusing(refusals=99)
    deps = _deps(session, double)
    _seed(session, "ACTIVE")

    run, _ = start_run(session, deps, _USER, _START)
    assert _collect_until_settled(session, deps, run.id, _START) == "failed"
    assert double.attempts == 3
    assert double.batches == {}


class _KeyRefused(_Batches):
    def __init__(self) -> None:
        super().__init__()
        self.attempts = 0

    def submit_eligibility_batch(self, checks: list[BatchCheck], *, name: str) -> str:
        self.attempts += 1
        raise ClearinghouseAccessDeniedError("the vendor refused the key: 401")


def test_a_refused_key_fails_the_run_at_once(
    session: Session,  # noqa: F811 — the imported fixture
) -> None:
    double = _KeyRefused()
    deps = _deps(session, double)
    _seed(session, "ACTIVE")

    run, disclosed = start_run(session, deps, _USER, _START)
    assert (run.status, disclosed, run.check_count) == ("failed", [], 0)
    assert double.attempts == 1


class _Unconfirmed(_Batches):
    """The first submit's answer never arrives: it may or may not have been taken."""

    def __init__(self, error: ClearinghouseError) -> None:
        super().__init__()
        self.error = error
        self.attempts = 0

    def submit_eligibility_batch(self, checks: list[BatchCheck], *, name: str) -> str:
        self.attempts += 1
        if self.attempts == 1:
            raise self.error
        return super().submit_eligibility_batch(checks, name=name)


@pytest.mark.parametrize(
    "error",
    [ClearinghouseUnavailableError("timed out"), ClearinghouseError("rate limited")],
)
def test_a_submit_with_no_answer_is_never_sent_again(
    session: Session,  # noqa: F811 — the imported fixture
    error: ClearinghouseError,
) -> None:
    double = _Unconfirmed(error)
    deps = _deps(session, double)
    cov = _seed(session, "ACTIVE")

    run, disclosed = start_run(session, deps, _USER, _START)
    # It may have gone out, so it is disclosed and counted as sent.
    assert (len(disclosed), run.check_count) == (1, 1)
    assert _collect_until_settled(session, deps, run.id, _START) == "complete"

    assert double.attempts == 1
    item = _items(session, run.id)[cov["ACTIVE"]]
    assert (item.status, item.error_code) == ("failed", UNCONFIRMED)
    assert session.get(EligibilityRefreshRunRow, run.id).status == "complete"  # type: ignore[union-attr]


class _UnconfirmedThenSilent(_Unconfirmed):
    """The first chunk's submit is never confirmed; the batches that go out never finish."""

    def poll_eligibility_batch(self, batch_id: str) -> BatchPoll:
        return BatchPoll(results=[], finished=False)


def _mixed_pass(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, dict[str, str], EligibilityDeps]:
    """A primary pass in two chunks of one: the first unconfirmed, the second a real batch.

    Returns the coverages keyed ``unsure`` and ``sent``.
    """
    monkeypatch.setattr(eligibility_refresh, "BATCH_LIMIT", 1)
    double = _UnconfirmedThenSilent(ClearinghouseUnavailableError("timed out"))
    deps = _deps(session, double)
    by_member = _seed(session, "ALPHA", "BRAVO")
    run, disclosed = start_run(session, deps, _USER, _START)
    assert (len(disclosed), len(double.batches)) == (2, 1)
    (sent,) = (c.request.subscriber.memberId for c in double.batches["batch-1"])
    (unsure,) = set(by_member) - {sent}
    return run.id, {"unsure": by_member[unsure], "sent": by_member[sent]}, deps


def _report_codes(session: Session, run_id: str, cov: dict[str, str]) -> dict[str, str | None]:
    report = report_view(session, run_id)
    assert report is not None
    codes = {r.patient_id: r.error_code for r in report.rows}
    return {
        role: codes[session.get(PatientCoverageRow, c).patient_id]  # type: ignore[union-attr]
        for role, c in cov.items()
    }


def test_a_stalled_pass_reports_an_unconfirmed_check_as_unconfirmed(
    session: Session,  # noqa: F811 — the imported fixture
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id, cov, deps = _mixed_pass(session, monkeypatch)

    state, _ = collect(session, deps, _USER, run_id, _START + timedelta(hours=25))
    assert state == "failed"
    assert _report_codes(session, run_id, cov) == {"unsure": UNCONFIRMED, "sent": "no_answer"}


def test_an_abandoned_pass_reports_an_unconfirmed_check_as_unconfirmed(
    session: Session,  # noqa: F811 — the imported fixture
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id, cov, _ = _mixed_pass(session, monkeypatch)

    fail_run(session, run_id, _START, "The admin who started this refresh left.")
    assert _report_codes(session, run_id, cov) == {"unsure": UNCONFIRMED, "sent": "no_answer"}
