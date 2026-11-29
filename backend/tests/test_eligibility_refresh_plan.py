# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The refresh's pure parts: what a batch would refuse, and which pass comes next."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.claims.eligibility_refresh_plan import (
    ItemState,
    PassPlan,
    PassState,
    batch_problem,
    for_batch,
    plan_next_pass,
    poll_delay_seconds,
)
from app.models.claims_transport import (
    EligibilityDependent,
    EligibilityEncounter,
    EligibilityProvider,
    EligibilityRequest,
    EligibilitySubscriber,
)
from app.models.eligibility import CarveoutAdministrator, EligibilitySummary

_NOW = datetime(2027, 1, 4, tzinfo=UTC)


def _request(**subscriber: str | None) -> EligibilityRequest:
    fields: dict[str, str | None] = {
        "memberId": "M1",
        "firstName": "Ann",
        "lastName": "Lee",
        "dateOfBirth": "19800101",
        "gender": "F",
    } | subscriber
    return EligibilityRequest(
        tradingPartnerServiceId="87726",
        provider=EligibilityProvider(npi="1999999984", organizationName="Practice"),
        subscriber=EligibilitySubscriber.model_validate(fields),
        encounter=EligibilityEncounter(serviceTypeCodes=["MH"]),
    )


class TestBatchProblem:
    def test_a_complete_request_has_none(self) -> None:
        assert batch_problem(_request()) is None

    @pytest.mark.parametrize(
        ("field", "value", "says"),
        [
            ("memberId", " ", "member id"),
            ("firstName", None, "name"),
            ("lastName", "", "name"),
            ("dateOfBirth", None, "date of birth"),
            ("dateOfBirth", "1980-01-01", "date of birth"),
            ("gender", "U", "M or F"),
        ],
    )
    def test_each_field_the_vendor_needs(self, field: str, value: str | None, says: str) -> None:
        problem = batch_problem(_request(**{field: value}))
        assert problem is not None
        assert says in problem

    def test_a_dependent_needs_a_date_of_birth_too(self) -> None:
        req = _request().model_copy(
            update={"dependents": [EligibilityDependent(firstName="Kid", lastName="Lee")]}
        )
        assert batch_problem(req) == "A date of birth is needed."


class TestForBatch:
    def test_asks_one_service_type(self) -> None:
        assert for_batch(_request(), "CF").encounter.serviceTypeCodes == ["CF"]  # type: ignore[union-attr]

    def test_an_unspecified_sex_is_left_off_not_refused(self) -> None:
        req = for_batch(_request(gender="U"), "MH")
        assert req.subscriber.gender is None
        assert batch_problem(req) is None


def _summary(
    *,
    status: str = "active",
    deductible: int | None = 0,
    carveout: CarveoutAdministrator | None = None,
) -> EligibilitySummary:
    return EligibilitySummary(
        status=status,  # type: ignore[arg-type]
        checked_at=_NOW,
        deductible_remaining_cents=deductible,
        carveout_administrator=carveout,
    )


_CARVEOUT = CarveoutAdministrator(name="Behavioral Admin")
_FULL = ItemState("full", "done", _summary(), None)
_THIN = ItemState("thin", "done", _summary(deductible=None), None)
_FAILED = ItemState("failed", "failed", _summary(status="error", deductible=None), None)
_CARVED = ItemState("carved", "done", _summary(deductible=None, carveout=_CARVEOUT), "BH1")
_CARVED_NO_ID = ItemState("lost", "done", _summary(deductible=None, carveout=_CARVEOUT), None)
_ITEMS = [_FULL, _THIN, _FAILED, _CARVED, _CARVED_NO_ID]


def _pass(kind: str, service_type: str, *ids: str) -> PassState:
    return PassState(kind, service_type, frozenset(ids))  # type: ignore[arg-type]


_PRIMARY = _pass("primary", "MH", *(i.id for i in _ITEMS))


class TestPlanNextPass:
    def test_first_is_the_primary_pass_over_every_item(self) -> None:
        assert plan_next_pass(_ITEMS, []) == PassPlan(
            "primary", "MH", ("full", "thin", "failed", "carved", "lost")
        )

    def test_carveout_pass_takes_only_carveouts_with_an_administrator_payer_id(self) -> None:
        assert plan_next_pass(_ITEMS, [_PRIMARY]) == PassPlan("carveout", "MH", ("carved",))

    def test_thin_answers_go_to_cf_skipping_a_carveout_nobody_can_reach(self) -> None:
        passes = [_PRIMARY, _pass("carveout", "MH", "carved")]
        assert plan_next_pass(_ITEMS, passes) == PassPlan("service_type", "CF", ("thin", "carved"))

    def test_carveout_is_skipped_when_none_qualifies(self) -> None:
        items = [_FULL, _THIN]
        assert plan_next_pass(items, [_pass("primary", "MH", "full", "thin")]) == PassPlan(
            "service_type", "CF", ("thin",)
        )

    def test_a6_retries_only_what_cf_left_thin(self) -> None:
        passes = [_PRIMARY, _pass("service_type", "CF", "thin")]
        assert plan_next_pass(_ITEMS, passes) == PassPlan("service_type", "A6", ("thin",))

    def test_done_after_a6(self) -> None:
        passes = [
            _PRIMARY,
            _pass("service_type", "CF", "thin"),
            _pass("service_type", "A6", "thin"),
        ]
        assert plan_next_pass(_ITEMS, passes) is None

    def test_done_when_nothing_is_thin(self) -> None:
        assert plan_next_pass([_FULL, _FAILED], [_pass("primary", "MH", "full", "failed")]) is None

    def test_a_recheck_is_the_last_pass(self) -> None:
        assert plan_next_pass(_ITEMS, [_PRIMARY, _pass("recheck", "MH", "failed")]) is None


def test_polls_back_off_to_an_hour() -> None:
    assert [poll_delay_seconds(n) for n in (0, 1, 2)] == [120.0, 240.0, 480.0]
    assert poll_delay_seconds(10) == 3600.0
