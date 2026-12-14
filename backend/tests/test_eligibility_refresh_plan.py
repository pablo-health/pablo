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
from app.models.eligibility import CarveoutAdministrator, EligibilitySummary
from app.models.eligibility_wire import (
    EligibilityDependent,
    EligibilityEncounter,
    EligibilityProvider,
    EligibilityRequest,
    EligibilitySubscriber,
)

_NOW = datetime(2027, 1, 4, tzinfo=UTC)


def _request(**subscriber: str | None) -> EligibilityRequest:
    fields: dict[str, str | None] = {
        "memberId": "M1",
        "firstName": "Ann",
        "lastName": "Lee",
        "dateOfBirth": "19800101",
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


class TestLearnedHints:
    """What a payer profile changes: the first check, carve-outs, skipped follow-ups."""

    def test_first_checks_split_by_the_service_type_each_payer_answers(self) -> None:
        items = [
            ItemState("a", "pending", None, None),
            ItemState("b", "pending", None, None, lead="A6"),
            ItemState("c", "pending", None, "BH1"),
        ]
        assert plan_next_pass(items, []) == PassPlan("primary", "MH", ("a",))
        first = [_pass("primary", "MH", "a")]
        assert plan_next_pass(items, first) == PassPlan("primary", "A6", ("b",))
        # A known carve-out goes straight to the administrator, not to the card's payer.
        second = [*first, _pass("primary", "A6", "b")]
        assert plan_next_pass(items, second) == PassPlan("carveout", "MH", ("c",))

    def test_a_direct_carveout_is_not_sent_to_the_administrator_twice(self) -> None:
        direct = ItemState("c", "done", _summary(deductible=None), "BH1")
        passes = [_pass("carveout", "MH", "c")]
        # Its first check was the carve-out pass; the follow-ups are service types only.
        assert plan_next_pass([direct], passes) == PassPlan("service_type", "CF", ("c",))

    def test_a_known_carveout_the_administrator_did_not_answer_is_asked_at_its_card_once(
        self,
    ) -> None:
        fell_back = ItemState("c", "pending", None, None)  # the engine dropped its route
        passes = [_pass("carveout", "MH", "c")]
        assert plan_next_pass([fell_back], passes) == PassPlan("primary", "MH", ("c",))
        passes.append(_pass("primary", "MH", "c"))
        assert plan_next_pass([fell_back], passes) is None

    def test_a_learned_lead_is_followed_up_with_the_service_types_it_skipped(self) -> None:
        thin = ItemState("t", "done", _summary(deductible=None), None, lead="A6")
        passes = [_pass("primary", "A6", "t")]
        assert plan_next_pass([thin], passes) == PassPlan("service_type", "MH", ("t",))
        passes.append(_pass("service_type", "MH", "t"))
        assert plan_next_pass([thin], passes) == PassPlan("service_type", "CF", ("t",))
        passes.append(_pass("service_type", "CF", "t"))
        assert plan_next_pass([thin], passes) is None

    def test_a_skipped_follow_up_passes_its_item_on_to_the_next(self) -> None:
        skips = ItemState("s", "done", _summary(deductible=None), None, skip=frozenset({"CF"}))
        passes = [_pass("primary", "MH", "s", "thin")]
        assert plan_next_pass([skips, _THIN], passes) == PassPlan("service_type", "CF", ("thin",))
        passes.append(_pass("service_type", "CF", "thin"))
        assert plan_next_pass([skips, _THIN], passes) == PassPlan(
            "service_type", "A6", ("s", "thin")
        )
