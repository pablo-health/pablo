# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The place on a block of the week, as the rule routes store it.

A practice-wide working-hours block is stored with a place: an office (the
first, with video, when none is named) or video. A service's own hours carry
none. One clinician cannot be in two places at once, and every alternating
block of theirs counts weeks from the same Week A.
"""

from __future__ import annotations

import copy
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from app.main import app
from app.practice_locations.model import PracticeLocation
from app.routes.scheduling import (
    get_appointment_type_repository,
    get_availability_rule_repository,
)
from app.scheduling_engine.models.appointment_type import AppointmentType
from app.scheduling_engine.models.availability import AvailabilityRule
from app.scheduling_engine.repositories.appointment_type import InMemoryAppointmentTypeRepository
from app.scheduling_engine.repositories.availability_rule import InMemoryAvailabilityRuleRepository

if TYPE_CHECKING:
    from app.practice_locations.repository import InMemoryPracticeLocationRepository
    from fastapi.testclient import TestClient

RULES = "/api/availability/rules"
ME = "test-user-123"
TYPE_ID = "type-intake"
NOW = datetime(2026, 12, 1, tzinfo=UTC)
MONDAY_9_TO_5 = {"day_of_week": 0, "start": "09:00", "end": "17:00"}


class _StoredRules(InMemoryAvailabilityRuleRepository):
    """Reads hand back copies, as rows from a database would, not the object a route edits."""

    def get(self, rule_id: str, user_id: str) -> AvailabilityRule | None:
        rule = super().get(rule_id, user_id)
        return None if rule is None else copy.deepcopy(rule)

    def list_by_user(self, user_id: str) -> list[AvailabilityRule]:
        return copy.deepcopy(super().list_by_user(user_id))


@pytest.fixture(autouse=True)
def rules(client: TestClient) -> InMemoryAvailabilityRuleRepository:
    repo = _StoredRules()
    types = InMemoryAppointmentTypeRepository()
    types.create(AppointmentType(id=TYPE_ID, user_id=ME, name="Intake"))
    app.dependency_overrides[get_availability_rule_repository] = lambda: repo
    app.dependency_overrides[get_appointment_type_repository] = lambda: types
    return repo


def _office(
    offices: InMemoryPracticeLocationRepository, name: str, *, archived: bool = False
) -> str:
    office = PracticeLocation(
        id=str(uuid.uuid4()),
        name=name,
        position=len(offices.list(include_archived=True)) + 1,
        created_at=NOW,
        updated_at=NOW,
        archived_at=NOW if archived else None,
    )
    offices.save(office)
    return office.id


def _post(client: TestClient, params: dict[str, Any], **rule: Any) -> Any:
    return client.post(
        RULES,
        json={"rule_type": "working_hours", "enforcement": "hard", "params": params, **rule},
    )


def _block(client: TestClient, params: dict[str, Any]) -> dict[str, Any]:
    resp = _post(client, params)
    assert resp.status_code == 201, resp.text
    return dict(resp.json())


class TestTheDefaultPlace:
    def test_a_block_with_no_place_is_the_first_office_with_video(
        self,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,
        practice_locations: InMemoryPracticeLocationRepository,
    ) -> None:
        created = _block(client, MONDAY_9_TO_5)
        (first,) = practice_locations.list()
        assert first.name == "Office"
        stored = rules.get(created["id"], ME)
        assert stored is not None
        assert stored.params == {
            **MONDAY_9_TO_5,
            "place": "office",
            "location_id": first.id,
            "video_from_office": True,
        }
        assert created["params"] == stored.params

    def test_the_first_active_office_when_office_one_is_archived(
        self, client: TestClient, practice_locations: InMemoryPracticeLocationRepository
    ) -> None:
        _office(practice_locations, "Old", archived=True)
        second = _office(practice_locations, "New")
        assert _block(client, MONDAY_9_TO_5)["params"]["location_id"] == second

    def test_every_office_archived_is_422(
        self, client: TestClient, practice_locations: InMemoryPracticeLocationRepository
    ) -> None:
        _office(practice_locations, "Old", archived=True)
        resp = _post(client, MONDAY_9_TO_5)
        assert resp.status_code == 422
        # The same word as a single closed office, and no restore step the page does not offer.
        assert "Every office is closed. Make these video hours instead." in resp.text
        assert "archived" not in resp.text.lower()

    def test_a_video_block_stays_video_with_no_office(self, client: TestClient) -> None:
        params = _block(client, {**MONDAY_9_TO_5, "place": "video"})["params"]
        assert params == {**MONDAY_9_TO_5, "place": "video"}

    def test_video_from_office_off_is_kept(self, client: TestClient) -> None:
        params = _block(client, {**MONDAY_9_TO_5, "video_from_office": False})["params"]
        assert params["video_from_office"] is False

    def test_other_rule_types_are_stored_as_sent(self, client: TestClient) -> None:
        resp = client.post(
            RULES,
            json={"rule_type": "max_per_day", "enforcement": "soft", "params": {"max": 5}},
        )
        assert resp.json()["params"] == {"max": 5}


class TestRefusedPlaces:
    def test_an_unknown_office_is_422(self, client: TestClient, rules: Any) -> None:
        resp = _post(client, {**MONDAY_9_TO_5, "location_id": str(uuid.uuid4())})
        assert resp.status_code == 422
        assert rules.list_by_user(ME) == []

    def test_an_archived_office_is_422(
        self, client: TestClient, practice_locations: InMemoryPracticeLocationRepository
    ) -> None:
        closed = _office(practice_locations, "Closed", archived=True)
        assert _post(client, {**MONDAY_9_TO_5, "location_id": closed}).status_code == 422

    @pytest.mark.parametrize(
        "extra",
        [{"location_id": str(uuid.uuid4())}, {"video_from_office": True}],
    )
    def test_a_video_block_naming_an_office_is_422(
        self, client: TestClient, extra: dict[str, Any]
    ) -> None:
        assert _post(client, {**MONDAY_9_TO_5, "place": "video", **extra}).status_code == 422

    @pytest.mark.parametrize(
        "key",
        [
            {"place": "office"},
            {"place": "video"},
            {"video_from_office": True},
            {"week": "a", "week_a_start": "2027-01-04"},
        ],
    )
    def test_any_place_key_on_a_services_hours_is_422(
        self, client: TestClient, rules: InMemoryAvailabilityRuleRepository, key: dict[str, Any]
    ) -> None:
        resp = _post(client, {**MONDAY_9_TO_5, **key}, appointment_type_id=TYPE_ID)
        assert resp.status_code == 422
        assert rules.list_by_user(ME) == []

    def test_a_services_hours_carry_no_place(self, client: TestClient) -> None:
        resp = _post(client, MONDAY_9_TO_5, appointment_type_id=TYPE_ID)
        assert resp.status_code == 201
        assert resp.json()["params"] == MONDAY_9_TO_5

    @pytest.mark.parametrize("half", [{"week": "a"}, {"week_a_start": "2027-01-04"}])
    def test_week_and_its_start_come_together(
        self, client: TestClient, half: dict[str, Any]
    ) -> None:
        assert _post(client, {**MONDAY_9_TO_5, **half}).status_code == 422


class TestOnePlaceAtATime:
    def test_overlap_in_another_place_is_409(
        self, client: TestClient, rules: InMemoryAvailabilityRuleRepository
    ) -> None:
        _block(client, MONDAY_9_TO_5)
        resp = _post(client, {"day_of_week": 0, "start": "16:00", "end": "18:00", "place": "video"})
        assert resp.status_code == 409
        assert len(rules.list_by_user(ME)) == 1

    def test_overlap_at_another_office_is_409(
        self, client: TestClient, practice_locations: InMemoryPracticeLocationRepository
    ) -> None:
        _block(client, MONDAY_9_TO_5)
        uptown = _office(practice_locations, "Uptown")
        resp = _post(
            client, {"day_of_week": 0, "start": "12:00", "end": "13:00", "location_id": uptown}
        )
        assert resp.status_code == 409

    def test_overlap_in_the_same_place_is_accepted_as_today(self, client: TestClient) -> None:
        _block(client, MONDAY_9_TO_5)
        assert (
            _post(client, {"day_of_week": 0, "start": "12:00", "end": "18:00"}).status_code == 201
        )

    def test_back_to_back_in_two_places_is_accepted(self, client: TestClient) -> None:
        _block(client, MONDAY_9_TO_5)
        video = {"day_of_week": 0, "start": "17:00", "end": "19:00", "place": "video"}
        assert _post(client, video).status_code == 201

    def test_another_day_is_accepted(self, client: TestClient) -> None:
        _block(client, MONDAY_9_TO_5)
        assert (
            _post(client, {**MONDAY_9_TO_5, "day_of_week": 1, "place": "video"}).status_code == 201
        )

    def test_week_a_may_overlap_week_b(self, client: TestClient) -> None:
        anchor = {"week_a_start": "2027-01-04"}
        _block(client, {**MONDAY_9_TO_5, "week": "a", **anchor})
        other = {**MONDAY_9_TO_5, "place": "video", "week": "b", **anchor}
        assert _post(client, other).status_code == 201

    def test_an_every_week_block_meets_both_weeks(self, client: TestClient) -> None:
        _block(client, {**MONDAY_9_TO_5, "week": "b", "week_a_start": "2027-01-04"})
        assert _post(client, {**MONDAY_9_TO_5, "place": "video"}).status_code == 409

    def test_a_legacy_block_with_no_place_reads_as_office_one(
        self,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,
        practice_locations: InMemoryPracticeLocationRepository,
    ) -> None:
        rules.create(_stored(MONDAY_9_TO_5))
        assert _post(client, {**MONDAY_9_TO_5, "place": "video"}).status_code == 409
        practice_locations.ensure_first_office()
        assert (
            _post(client, {"day_of_week": 0, "start": "10:00", "end": "11:00"}).status_code == 201
        )

    def test_a_legacy_block_reads_as_the_first_active_office(
        self,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,
        practice_locations: InMemoryPracticeLocationRepository,
    ) -> None:
        _office(practice_locations, "Old", archived=True)
        new = _office(practice_locations, "New")
        rules.create(_stored(MONDAY_9_TO_5))
        same_office = {"day_of_week": 0, "start": "10:00", "end": "11:00", "location_id": new}
        assert _post(client, same_office).status_code == 201

    def test_another_clinicians_blocks_are_never_considered(
        self, client: TestClient, rules: InMemoryAvailabilityRuleRepository
    ) -> None:
        rules.create(_stored({**MONDAY_9_TO_5, "place": "video"}, user_id="someone-else"))
        assert _post(client, MONDAY_9_TO_5).status_code == 201

    def test_a_services_hours_are_never_considered(
        self, client: TestClient, rules: InMemoryAvailabilityRuleRepository
    ) -> None:
        rules.create(_stored(MONDAY_9_TO_5, appointment_type_id=TYPE_ID))
        assert _post(client, {**MONDAY_9_TO_5, "place": "video"}).status_code == 201


class TestTheTwoWeekPattern:
    def test_an_odd_number_of_weeks_apart_is_422(self, client: TestClient) -> None:
        _block(client, {**MONDAY_9_TO_5, "week": "a", "week_a_start": "2027-01-04"})
        later = {**MONDAY_9_TO_5, "day_of_week": 2, "week": "a", "week_a_start": "2027-01-11"}
        assert _post(client, later).status_code == 422

    def test_an_even_number_of_weeks_apart_is_accepted(self, client: TestClient) -> None:
        _block(client, {**MONDAY_9_TO_5, "week": "a", "week_a_start": "2027-01-04"})
        later = {**MONDAY_9_TO_5, "day_of_week": 2, "week": "b", "week_a_start": "2027-01-20"}
        assert _post(client, later).status_code == 201

    def test_an_earlier_anchor_an_odd_number_of_weeks_back_is_422(self, client: TestClient) -> None:
        _block(client, {**MONDAY_9_TO_5, "week": "a", "week_a_start": "2027-01-04"})
        earlier = {**MONDAY_9_TO_5, "day_of_week": 2, "week": "a", "week_a_start": "2026-12-28"}
        assert _post(client, earlier).status_code == 422

    def test_another_clinicians_pattern_is_never_considered(
        self, client: TestClient, rules: InMemoryAvailabilityRuleRepository
    ) -> None:
        rules.create(
            _stored({**MONDAY_9_TO_5, "week": "a", "week_a_start": "2027-01-04"}, user_id="x")
        )
        mine = {**MONDAY_9_TO_5, "week": "a", "week_a_start": "2027-01-11"}
        assert _post(client, mine).status_code == 201


class TestPatch:
    def test_changing_only_enforcement_keeps_the_stored_place(
        self, client: TestClient, practice_locations: InMemoryPracticeLocationRepository
    ) -> None:
        uptown = _office(practice_locations, "Uptown")
        created = _block(
            client, {**MONDAY_9_TO_5, "location_id": uptown, "video_from_office": False}
        )
        resp = client.patch(f"{RULES}/{created['id']}", json={"enforcement": "soft"})
        assert resp.status_code == 200
        assert resp.json()["params"] == created["params"]

    def test_new_params_fall_back_to_the_defaults(
        self, client: TestClient, practice_locations: InMemoryPracticeLocationRepository
    ) -> None:
        uptown = _office(practice_locations, "Uptown")
        created = _block(client, {**MONDAY_9_TO_5, "location_id": uptown})
        resp = client.patch(f"{RULES}/{created['id']}", json={"params": MONDAY_9_TO_5})
        assert resp.status_code == 200
        first = practice_locations.list()[0]
        assert resp.json()["params"]["location_id"] == first.id

    def test_a_block_may_stay_at_an_office_archived_since(
        self, client: TestClient, practice_locations: InMemoryPracticeLocationRepository
    ) -> None:
        uptown = _office(practice_locations, "Uptown")
        created = _block(client, {**MONDAY_9_TO_5, "location_id": uptown})
        office = practice_locations.get(uptown)
        assert office is not None
        office.archived_at = NOW
        practice_locations.save(office)
        later = {**MONDAY_9_TO_5, "end": "18:00", "location_id": uptown}
        assert client.patch(f"{RULES}/{created['id']}", json={"params": later}).status_code == 200

    def test_moving_a_block_onto_an_archived_office_is_422(
        self, client: TestClient, practice_locations: InMemoryPracticeLocationRepository
    ) -> None:
        created = _block(client, MONDAY_9_TO_5)
        closed = _office(practice_locations, "Closed", archived=True)
        moved = {**MONDAY_9_TO_5, "location_id": closed}
        assert client.patch(f"{RULES}/{created['id']}", json={"params": moved}).status_code == 422

    def test_a_block_is_not_measured_against_itself(self, client: TestClient) -> None:
        created = _block(client, MONDAY_9_TO_5)
        video = {**MONDAY_9_TO_5, "place": "video"}
        assert client.patch(f"{RULES}/{created['id']}", json={"params": video}).status_code == 200

    def test_a_patch_into_another_place_over_other_hours_is_409(self, client: TestClient) -> None:
        _block(client, MONDAY_9_TO_5)
        evening = _block(
            client, {"day_of_week": 0, "start": "18:00", "end": "20:00", "place": "video"}
        )
        overlapping = {"day_of_week": 0, "start": "16:00", "end": "20:00", "place": "video"}
        resp = client.patch(f"{RULES}/{evening['id']}", json={"params": overlapping})
        assert resp.status_code == 409

    def test_scoping_a_placed_block_to_a_service_is_422(self, client: TestClient) -> None:
        created = _block(client, MONDAY_9_TO_5)
        resp = client.patch(f"{RULES}/{created['id']}", json={"appointment_type_id": TYPE_ID})
        assert resp.status_code == 422


def _stored(
    params: dict[str, Any], *, user_id: str = ME, appointment_type_id: str | None = None
) -> AvailabilityRule:
    return AvailabilityRule(
        id=str(uuid.uuid4()),
        user_id=user_id,
        rule_type="working_hours",
        enforcement="hard",
        params=params,
        appointment_type_id=appointment_type_id,
        created_at=NOW,
        updated_at=NOW,
    )
