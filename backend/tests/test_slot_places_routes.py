# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Where a service is offered, set on the type API and honoured by the slots API."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from app.main import app
from app.routes.scheduling import (
    get_appointment_type_repository,
    get_availability_rule_repository,
)
from app.scheduling_engine.models.availability import AvailabilityRule
from app.scheduling_engine.models.slot_place import PlaceFacts
from app.scheduling_engine.repositories.appointment_type import InMemoryAppointmentTypeRepository
from app.scheduling_engine.repositories.availability_rule import InMemoryAvailabilityRuleRepository

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

ME = "test-user-123"
MONDAY = "2027-01-04"
OFFICE = "0c6a1f6e-0000-4000-8000-00000000000a"
TYPES = "/api/appointment-types"


class _RulesReadingTypes(InMemoryAvailabilityRuleRepository):
    """Place facts read from the type repository, as the Postgres repository reads its table."""

    def __init__(self, types: InMemoryAppointmentTypeRepository) -> None:
        super().__init__()
        self._types = types

    def place_facts(self, user_id: str) -> PlaceFacts:
        return PlaceFacts(
            where_offered={t.id: t.where_offered for t in self._types.list_by_user(user_id)}
        )


@pytest.fixture(autouse=True)
def rules(client: TestClient) -> InMemoryAvailabilityRuleRepository:
    types = InMemoryAppointmentTypeRepository()
    repo = _RulesReadingTypes(types)
    app.dependency_overrides[get_availability_rule_repository] = lambda: repo
    app.dependency_overrides[get_appointment_type_repository] = lambda: types
    return repo


def _office_monday(rules: InMemoryAvailabilityRuleRepository, *, video: bool) -> None:
    rules.create(
        AvailabilityRule(
            id=f"block-{video}",
            user_id=ME,
            rule_type="working_hours",
            enforcement="hard",
            params={
                "day_of_week": 0,
                "start": "09:00",
                "end": "11:00",
                "place": "office",
                "location_id": OFFICE,
                "video_from_office": video,
            },
        )
    )


def _new_type(client: TestClient, **fields: Any) -> dict[str, Any]:
    resp = client.post(TYPES, json={"name": "Check-in", "duration_minutes": 60, **fields})
    assert resp.status_code == 201, resp.text
    return dict(resp.json())


def _slots(client: TestClient, type_id: str | None = None) -> list[dict[str, Any]]:
    query = f"?date={MONDAY}&duration=60" + (f"&appointment_type_id={type_id}" if type_id else "")
    resp = client.get(f"/api/availability/slots{query}")
    assert resp.status_code == 200, resp.text
    return list(resp.json()["slots"])


def test_a_new_type_is_offered_either_way(client: TestClient) -> None:
    created = _new_type(client)
    assert created["where_offered"] == "either"
    assert client.get(TYPES).json()["data"][0]["where_offered"] == "either"


def test_where_offered_round_trips(client: TestClient) -> None:
    created = _new_type(client, where_offered="in_person")
    assert created["where_offered"] == "in_person"
    resp = client.patch(f"{TYPES}/{created['id']}", json={"where_offered": "video"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["where_offered"] == "video"
    resp = client.patch(f"{TYPES}/{created['id']}", json={"name": "Renamed"})
    assert resp.json()["where_offered"] == "video"


@pytest.mark.parametrize("value", ["office", "phone", None])
def test_where_offered_refuses_anything_else(client: TestClient, value: str | None) -> None:
    created = _new_type(client)
    resp = client.patch(f"{TYPES}/{created['id']}", json={"where_offered": value})
    assert resp.status_code == 422
    assert client.post(TYPES, json={"name": "Other", "where_offered": value}).status_code == 422


def test_a_video_service_on_an_office_day_without_video_has_no_slots(
    client: TestClient, rules: InMemoryAvailabilityRuleRepository
) -> None:
    _office_monday(rules, video=False)
    video = _new_type(client, where_offered="video")
    assert _slots(client, video["id"]) == []


def test_a_video_service_on_an_office_day_with_video_is_offered_by_video(
    client: TestClient, rules: InMemoryAvailabilityRuleRepository
) -> None:
    _office_monday(rules, video=True)
    video = _new_type(client, where_offered="video")
    slots = _slots(client, video["id"])
    assert len(slots) == 2  # 09:00 and 10:00 on the clinician's clock
    assert all(s["places"] == [{"kind": "video", "location_id": None}] for s in slots)


def test_one_office_offers_at_most_one_office_and_one_video_per_slot(
    client: TestClient, rules: InMemoryAvailabilityRuleRepository
) -> None:
    _office_monday(rules, video=True)
    either = _new_type(client)
    for slots in (_slots(client, either["id"]), _slots(client)):
        assert slots
        for slot in slots:
            assert slot["places"] == [
                {"kind": "office", "location_id": OFFICE},
                {"kind": "video", "location_id": None},
            ]
