# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What changed between a coverage's previous eligibility answer and its latest."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from app.claims.eligibility_changes import changes_for_coverage, eligibility_changes
from app.models.coverage import PatientCoverage
from app.models.eligibility import CarveoutAdministrator, EligibilitySummary, VisitLimit
from app.repositories.coverage import InMemoryPatientCoverageRepository

_FIXTURES = Path(__file__).parent / "fixtures" / "clearinghouse"
_FIRST = datetime(2026, 9, 6, 15, 0, tzinfo=UTC)
_SECOND = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)

_BASE: dict[str, Any] = {
    "status": "active",
    "checked_at": _FIRST,
    "plan_name": "PPO",
    "plan_begin": "2026-01-01",
    "copay_cents": 2500,
    "coinsurance_pct": 20.0,
    "deductible_remaining_cents": 50000,
    "visit_limit": VisitLimit(remaining=10, total=20),
    "requires_authorization": False,
    "carveout_administrator": CarveoutAdministrator(name="Behavioral Admin", payer_id="BH1"),
}

_OTHER: dict[str, Any] = {
    "status": "inactive",
    "plan_name": "HMO",
    "plan_begin": "2027-01-01",
    "copay_cents": 4000,
    "coinsurance_pct": 30.0,
    "deductible_remaining_cents": 20000,
    "visit_limit": VisitLimit(remaining=4, total=20),
    "requires_authorization": True,
    "carveout_administrator": CarveoutAdministrator(name="Other Admin", payer_id="BH2"),
}


def _summary(**overrides: Any) -> EligibilitySummary:
    return EligibilitySummary(**(_BASE | {"checked_at": _SECOND} | overrides))


@pytest.mark.parametrize("field", sorted(_OTHER))
def test_one_field_differing_yields_one_entry_naming_it(field: str) -> None:
    previous = EligibilitySummary(**_BASE)
    latest = _summary(**{field: _OTHER[field]})

    (change,) = eligibility_changes(previous, latest, "M1", "M1")

    assert change.field == field
    assert change.before == _BASE[field]
    assert change.after == _OTHER[field]


def test_member_id_differing_yields_one_entry() -> None:
    (change,) = eligibility_changes(EligibilitySummary(**_BASE), _summary(), "M1", "M2")

    assert (change.field, change.before, change.after) == ("member_id", "M1", "M2")


def test_identical_answers_yield_nothing() -> None:
    assert eligibility_changes(EligibilitySummary(**_BASE), _summary(), "M1", "M1") == []


@pytest.mark.parametrize("field", sorted(set(_OTHER) - {"status"}))  # status is never missing
def test_a_field_missing_on_either_side_is_not_compared(field: str) -> None:
    blank = _summary(**{field: None})
    changed = _summary(**{field: _OTHER[field]})

    assert eligibility_changes(EligibilitySummary(**_BASE), blank, "M1", "M1") == []
    assert eligibility_changes(blank, changed, "M1", "M1") == []


def test_a_member_id_missing_on_either_side_is_not_compared() -> None:
    previous = EligibilitySummary(**_BASE)
    assert eligibility_changes(previous, _summary(), None, "M2") == []
    assert eligibility_changes(previous, _summary(), "M1", None) == []


def test_a_rising_deductible_reads_as_a_reset() -> None:
    previous = _summary(deductible_remaining_cents=0)
    latest = _summary(deductible_remaining_cents=150000)

    (change,) = eligibility_changes(previous, latest, "M1", "M1")

    assert (change.kind, change.before, change.after) == ("deductible_reset", 0, 150000)


def test_a_falling_deductible_reads_as_changed() -> None:
    previous = _summary(deductible_remaining_cents=150000)
    latest = _summary(deductible_remaining_cents=50000)

    (change,) = eligibility_changes(previous, latest, "M1", "M1")

    assert (change.kind, change.before, change.after) == ("deductible_changed", 150000, 50000)


def test_other_fields_read_as_changed() -> None:
    (change,) = eligibility_changes(_summary(), _summary(copay_cents=4000), "M1", "M1")
    assert change.kind == "changed"


def test_the_first_answer_has_nothing_to_compare() -> None:
    assert eligibility_changes(None, _summary(), None, "M1") == []


# --- stored answers -----------------------------------------------------------


def _captured_271(member_id: str | None = None) -> dict[str, Any]:
    answer: dict[str, Any] = json.loads((_FIXTURES / "eligibility_271_active.json").read_text())
    if member_id is not None:
        answer["subscriber"]["memberId"] = member_id
    return answer


def _coverage(**fields: Any) -> PatientCoverage:
    base: dict[str, Any] = {
        "id": "cov-1",
        "patient_id": "patient-1",
        "payer_id": "payer-row",
        "member_id": "UHC123456",
        "created_at": _FIRST,
        "updated_at": _FIRST,
    }
    return PatientCoverage(**(base | fields))


def test_stored_answers_differing_only_in_member_id_yield_one_entry() -> None:
    coverage = _coverage(
        previous_271=_captured_271(),
        previous_verified_at=_FIRST,
        last_271=_captured_271("UHC999999"),
        verified_at=_SECOND,
    )

    (change,) = changes_for_coverage(coverage)

    assert (change.field, change.before, change.after) == ("member_id", "UHC123456", "UHC999999")


def test_a_coverage_with_one_answer_has_no_changes() -> None:
    assert changes_for_coverage(_coverage(last_271=_captured_271(), verified_at=_FIRST)) == []


# --- the in-memory repository keeps the same contract as Postgres -------------


def test_in_memory_shift_keeps_the_previous_answer_across_a_clear() -> None:
    repo = InMemoryPatientCoverageRepository()
    repo.create(_coverage())
    first, second = _captured_271(), _captured_271("UHC999999")

    repo.shift_answer("cov-1", first, _FIRST)
    cleared = repo.shift_answer("cov-1", None, None)
    assert (cleared.last_271, cleared.previous_271) == (None, first)

    latest = repo.shift_answer("cov-1", second, _SECOND)
    assert (latest.previous_271, latest.previous_verified_at) == (first, _FIRST)
    assert (latest.last_271, latest.verified_at) == (second, _SECOND)


def test_in_memory_update_leaves_the_answers_alone() -> None:
    repo = InMemoryPatientCoverageRepository()
    stored = repo.create(_coverage())
    repo.shift_answer("cov-1", _captured_271(), _FIRST)

    updated = repo.update(stored.model_copy(update={"plan_name": "New plan"}))

    assert updated.plan_name == "New plan"
    assert updated.last_271 == _captured_271()


# --- a rejection is not an answer about coverage ------------------------------


def _fixture(name: str) -> dict[str, Any]:
    answer: dict[str, Any] = json.loads((_FIXTURES / f"eligibility_271_{name}.json").read_text())
    return answer


def _repo_with_coverage() -> InMemoryPatientCoverageRepository:
    repo = InMemoryPatientCoverageRepository()
    repo.create(_coverage())
    return repo


def test_a_rejection_between_two_answers_is_skipped_in_the_comparison() -> None:
    repo = _repo_with_coverage()
    repo.shift_answer("cov-1", _fixture("active"), _FIRST)

    rejected = repo.shift_answer("cov-1", _fixture("aaa_invalid_member_id"), _SECOND)
    assert rejected.previous_271 == _fixture("active")
    assert changes_for_coverage(rejected) == []

    latest = repo.shift_answer("cov-1", _fixture("inactive"), _SECOND)
    changes = {c.field: (c.before, c.after) for c in changes_for_coverage(latest)}

    assert latest.previous_271 == _fixture("active")
    assert changes["status"] == ("active", "inactive")
    assert changes["member_id"] == ("UHC123456", "UHCINACTIVE")


def test_two_rejections_in_a_row_keep_the_real_answer_as_previous() -> None:
    repo = _repo_with_coverage()
    repo.shift_answer("cov-1", _fixture("active"), _FIRST)
    repo.shift_answer("cov-1", _fixture("aaa_invalid_member_id"), _FIRST)

    latest = repo.shift_answer("cov-1", _fixture("aaa_invalid_member_id"), _SECOND)

    assert (latest.previous_271, latest.previous_verified_at) == (_fixture("active"), _FIRST)


def test_a_rejection_as_the_first_answer_leaves_previous_empty() -> None:
    repo = _repo_with_coverage()
    repo.shift_answer("cov-1", _fixture("aaa_invalid_member_id"), _FIRST)

    latest = repo.shift_answer("cov-1", _fixture("active"), _SECOND)

    assert (latest.previous_271, latest.previous_verified_at) == (None, None)
    assert changes_for_coverage(latest) == []
