# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The whole week, read as painted blocks and saved in one write.

A save replaces the practice-wide hours and recurring breaks, all or nothing,
and leaves time off, limits, buffers, flexible breaks and every rule for one
service exactly as they were.
"""

from __future__ import annotations

import copy
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any, ClassVar
from zoneinfo import ZoneInfo

import pytest
from app.main import app
from app.routes.scheduling import get_appointment_repository, get_availability_rule_repository
from app.scheduling_engine.models.appointment import Appointment, AppointmentStatus
from app.scheduling_engine.models.availability import AvailabilityRule
from app.scheduling_engine.repositories.appointment import InMemoryAppointmentRepository

from tests.test_block_place_on_write import NOW, _office, _StoredRules

if TYPE_CHECKING:
    from app.practice_locations.repository import InMemoryPracticeLocationRepository
    from app.scheduling_engine.repositories.availability_rule import (
        InMemoryAvailabilityRuleRepository,
    )
    from fastapi.testclient import TestClient

WEEK = "/api/availability/week"
ME = "test-user-123"
MONDAY = "2027-01-04"


@pytest.fixture(autouse=True)
def rules(client: TestClient) -> InMemoryAvailabilityRuleRepository:
    repo = _StoredRules()
    app.dependency_overrides[get_availability_rule_repository] = lambda: repo
    return repo


def _rule(rules: InMemoryAvailabilityRuleRepository, rule_type: str, **fields: Any) -> None:
    rules.create(
        AvailabilityRule(
            id=fields.pop("id", str(uuid.uuid4())),
            user_id=ME,
            rule_type=rule_type,
            enforcement=fields.pop("enforcement", "hard"),
            params=fields.pop("params"),
            **fields,
        )
    )


def _block(day: int, start: str, end: str, office: str | None = None, **more: Any) -> Any:
    if office is None:
        return {"day_of_week": day, "start": start, "end": end, "place": "video", **more}
    return {
        "day_of_week": day,
        "start": start,
        "end": end,
        "place": "office",
        "location_id": office,
        **more,
    }


def _put(client: TestClient, blocks: list[Any], **week: Any) -> Any:
    return client.put(WEEK, json={"repeats": "every_week", "blocks": blocks, **week})


def _stored(rules: InMemoryAvailabilityRuleRepository) -> list[tuple[str, Any]]:
    return sorted(
        ((r.rule_type, r.params) for r in rules.list_by_user(ME)),
        key=lambda pair: (pair[0], str(pair[1])),
    )


def _slots(client: TestClient, day: str = MONDAY, duration: int = 60) -> list[dict[str, Any]]:
    """The day's slots, each ``start`` as the clinician's own HH:MM."""
    zone = ZoneInfo(client.get(WEEK).json()["timezone"])
    resp = client.get(f"/api/availability/slots?date={day}&duration={duration}")
    assert resp.status_code == 200, resp.text
    return [
        {**slot, "start": datetime.fromisoformat(slot["start"]).astimezone(zone).strftime("%H:%M")}
        for slot in resp.json()["slots"]
    ]


@pytest.fixture
def west(practice_locations: InMemoryPracticeLocationRepository) -> str:
    return _office(practice_locations, "Westside")


@pytest.fixture
def midtown(practice_locations: InMemoryPracticeLocationRepository) -> str:
    return _office(practice_locations, "Midtown")


class TestTwoOfficesOnAMonday:
    def test_saved_week_is_two_blocks_and_the_slots_agree(
        self,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,
        west: str,
        midtown: str,
    ) -> None:
        blocks = [_block(0, "09:00", "12:00", west), _block(0, "13:00", "17:00", midtown)]
        resp = _put(client, blocks)
        assert resp.status_code == 200, resp.text

        stored = rules.list_by_user(ME)
        assert [(r.rule_type, r.appointment_type_id) for r in stored] == [
            ("working_hours", None),
            ("working_hours", None),
        ]
        assert sorted(r.params["location_id"] for r in stored) == sorted([west, midtown])

        got = client.get(WEEK).json()
        assert got["repeats"] == "every_week"
        assert got["can_edit"] is True
        assert got["user_id"] == ME
        assert [(b["start"], b["end"], b["location_id"]) for b in got["blocks"]] == [
            ("09:00", "12:00", west),
            ("13:00", "17:00", midtown),
        ]
        assert got == resp.json()

        slots = _slots(client)
        starts = [s["start"] for s in slots]
        assert starts == ["09:00", "10:00", "11:00", "13:00", "14:00", "15:00", "16:00"]
        for slot in slots:
            office = west if slot["start"] < "12:00" else midtown
            assert {"kind": "office", "location_id": office} in slot["places"]

    def test_same_place_overlap_comes_back_as_one_block(
        self, client: TestClient, rules: InMemoryAvailabilityRuleRepository, west: str
    ) -> None:
        resp = _put(client, [_block(0, "09:00", "12:00", west), _block(0, "11:00", "14:00", west)])
        assert resp.status_code == 200, resp.text
        assert [(b["start"], b["end"]) for b in resp.json()["blocks"]] == [("09:00", "14:00")]
        assert len(rules.list_by_user(ME)) == 1

    def test_video_and_office_blocks_store_their_place(
        self, client: TestClient, rules: InMemoryAvailabilityRuleRepository, west: str
    ) -> None:
        blocks = [
            _block(1, "09:00", "12:00", west, video_from_office=False),
            _block(1, "13:00", "15:00"),
        ]
        assert _put(client, blocks).status_code == 200
        assert _stored(rules) == [
            (
                "working_hours",
                {"day_of_week": 1, "start": "09:00", "end": "12:00", "place": "office",
                 "location_id": west, "video_from_office": False},
            ),
            (
                "working_hours",
                {"day_of_week": 1, "start": "13:00", "end": "15:00", "place": "video"},
            ),
        ]  # fmt: skip


class TestAllOrNothing:
    @pytest.fixture
    def before(
        self, client: TestClient, rules: InMemoryAvailabilityRuleRepository, west: str
    ) -> list[tuple[str, Any]]:
        assert _put(client, [_block(2, "09:00", "17:00", west)]).status_code == 200
        return _stored(rules)

    def test_an_archived_office_is_422_and_the_week_is_unchanged(
        self,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,
        practice_locations: InMemoryPracticeLocationRepository,
        west: str,
        before: list[tuple[str, Any]],
    ) -> None:
        closed = _office(practice_locations, "Old", archived=True)
        resp = _put(
            client, [_block(0, "09:00", "12:00", west), _block(1, "09:00", "12:00", closed)]
        )
        assert resp.status_code == 422, resp.text
        assert _stored(rules) == before

    def test_an_unknown_office_is_422(
        self, client: TestClient, rules: InMemoryAvailabilityRuleRepository, before: Any
    ) -> None:
        assert _put(client, [_block(0, "09:00", "12:00", str(uuid.uuid4()))]).status_code == 422
        assert _stored(rules) == before

    def test_end_before_start_is_422(
        self, client: TestClient, rules: InMemoryAvailabilityRuleRepository, west: str, before: Any
    ) -> None:
        resp = _put(client, [_block(0, "09:00", "12:00", west), _block(1, "12:00", "09:00", west)])
        assert resp.status_code == 422
        assert _stored(rules) == before

    def test_two_places_at_once_is_409(
        self,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,
        west: str,
        midtown: str,
        before: Any,
    ) -> None:
        resp = _put(
            client, [_block(0, "09:00", "12:00", west), _block(0, "11:00", "14:00", midtown)]
        )
        assert resp.status_code == 409, resp.text
        assert _stored(rules) == before

    def test_an_archived_office_already_on_the_week_may_stay(
        self,
        client: TestClient,
        practice_locations: InMemoryPracticeLocationRepository,
        west: str,
    ) -> None:
        assert _put(client, [_block(0, "09:00", "12:00", west)]).status_code == 200
        office = practice_locations.get(west)
        assert office is not None
        office.archived_at = NOW
        practice_locations.save(office)
        resp = _put(client, [_block(0, "09:00", "12:00", west), _block(1, "09:00", "12:00")])
        assert resp.status_code == 200, resp.text

    def test_a_week_from_before_offices_stays_in_person_when_office_1_is_archived(
        self,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,
        practice_locations: InMemoryPracticeLocationRepository,
    ) -> None:
        _office(practice_locations, "Old", archived=True)
        new = _office(practice_locations, "New")
        _rule(rules, "working_hours", params={"day_of_week": 0, "start": "09:00", "end": "17:00"})

        def offered() -> list[tuple[str, list[str]]]:
            return [(s["start"], sorted(p["kind"] for p in s["places"])) for s in _slots(client)]

        before = offered()
        assert before
        assert all(kinds == ["office", "video"] for _, kinds in before)
        got = client.get(WEEK).json()
        assert [b["location_id"] for b in got["blocks"]] == [new]

        resp = _put(client, got["blocks"])
        assert resp.status_code == 200, resp.text
        assert resp.json()["blocks"] == got["blocks"]
        assert offered() == before


class TestRepeats:
    def test_every_week_with_a_week_tagged_block_is_422(
        self, client: TestClient, west: str
    ) -> None:
        resp = _put(client, [_block(0, "09:00", "12:00", west, week="a")])
        assert resp.status_code == 422

    def test_two_weeks_without_week_a_start_is_422(self, client: TestClient, west: str) -> None:
        resp = _put(client, [_block(0, "09:00", "12:00", west, week="a")], repeats="two_weeks")
        assert resp.status_code == 422

    def test_two_weeks_with_an_untagged_block_is_422(self, client: TestClient, west: str) -> None:
        resp = _put(
            client,
            [_block(0, "09:00", "12:00", west)],
            repeats="two_weeks",
            week_a_start="2027-01-04",
        )
        assert resp.status_code == 422

    def test_a_two_week_pattern_round_trips(
        self, client: TestClient, rules: InMemoryAvailabilityRuleRepository, west: str
    ) -> None:
        blocks = [
            _block(0, "09:00", "12:00", west, week="a"),
            _block(0, "13:00", "17:00", week="b"),
        ]
        resp = _put(client, blocks, repeats="two_weeks", week_a_start="2027-01-04")
        assert resp.status_code == 200, resp.text
        assert resp.json()["repeats"] == "two_weeks"
        assert resp.json()["week_a_start"] == "2027-01-04"
        assert {r.params["week_a_start"] for r in rules.list_by_user(ME)} == {"2027-01-04"}
        assert [s["start"] for s in _slots(client, "2027-01-11")] == [
            "13:00", "14:00", "15:00", "16:00",
        ]  # fmt: skip


class TestBreaksBecomeGaps:
    def test_a_saved_lunch_gap_is_no_rule(
        self, client: TestClient, rules: InMemoryAvailabilityRuleRepository, west: str
    ) -> None:
        assert _put(client, [_block(0, "09:00", "12:00", west), _block(0, "13:00", "17:00", west)])
        assert {r.rule_type for r in rules.list_by_user(ME)} == {"working_hours"}

    def test_first_save_turns_recurring_breaks_into_gaps_and_keeps_the_rest(
        self, client: TestClient, rules: InMemoryAvailabilityRuleRepository, west: str
    ) -> None:
        for day in range(5):
            _rule(
                rules,
                "working_hours",
                params={"day_of_week": day, "start": "09:00", "end": "17:00"},
            )
        _rule(rules, "block_time_range", params={"start": "12:00", "end": "13:00"})
        _rule(rules, "block_day_of_week", params={"day_of_week": 4})
        kept = [
            ("block_date_range", {"params": {"start_date": "2027-02-01",
                                             "end_date": "2027-02-05"}}),
            ("block_specific_dates", {"params": {"dates": ["2027-03-01"]}}),
            ("max_per_day", {"params": {"max": 6}, "enforcement": "soft"}),
            ("max_per_week", {"params": {"max": 25}}),
            ("buffer_before", {"params": {"minutes": 10}}),
            ("buffer_after", {"params": {"minutes": 5}}),
            ("session_defaults", {"params": {"duration_minutes": 50}}),
            ("floating_block", {"params": {
                "duration_minutes": 30, "window_start": "11:00", "window_end": "13:00",
                "days_of_week": [0, 1], "label": "Break"}}),
            ("working_hours", {"params": {"day_of_week": 2, "start": "10:00", "end": "12:00"},
                               "appointment_type_id": "type-intake"}),
            ("block_time_range", {"params": {"start": "15:00", "end": "16:00"},
                                  "appointment_type_id": "type-intake"}),
        ]  # fmt: skip
        for rule_type, fields in kept:
            _rule(rules, rule_type, **copy.deepcopy(fields))
        untouched = [
            r for r in rules.list_by_user(ME) if r.rule_type in {t for t, _ in kept}
            and not (r.rule_type == "working_hours" and r.appointment_type_id is None)
            and not (r.rule_type == "block_time_range" and r.appointment_type_id is None)
        ]  # fmt: skip

        loaded = client.get(WEEK).json()
        assert [(b["day_of_week"], b["start"], b["end"]) for b in loaded["blocks"]] == [
            (day, start, end)
            for day in range(4)
            for start, end in (("09:00", "12:00"), ("13:00", "17:00"))
        ]
        loaded_blocks = [{k: v for k, v in b.items() if v is not None} for b in loaded["blocks"]]
        assert _put(client, loaded_blocks).status_code == 200

        after = rules.list_by_user(ME)
        practice_wide = [r for r in after if r.appointment_type_id is None]
        assert "block_time_range" not in {r.rule_type for r in practice_wide}
        assert "block_day_of_week" not in {r.rule_type for r in practice_wide}
        assert [r for r in after if r.id in {u.id for u in untouched}] == untouched
        assert client.get(WEEK).json()["blocks"] == loaded["blocks"]


class TestTheWeekAsRead:
    def test_a_legacy_block_reads_as_office_one_with_video(
        self, client: TestClient, rules: InMemoryAvailabilityRuleRepository, west: str
    ) -> None:
        _rule(rules, "working_hours", params={"day_of_week": 0, "start": "09:00", "end": "17:00"})
        (block,) = client.get(WEEK).json()["blocks"]
        assert block["place"] == "office"
        assert block["location_id"] == west
        assert block["video_from_office"] is True

    def test_an_empty_week(self, client: TestClient) -> None:
        got = client.get(WEEK).json()
        assert got["blocks"] == []
        assert got["bands"] == []
        assert got["repeats"] == "every_week"
        assert got["week_a_start"] is None


class TestFlexibleBreak:
    BAND: ClassVar[dict[str, Any]] = {
        "duration_minutes": 30,
        "window_start": "11:00",
        "window_end": "13:00",
        "days_of_week": [0],
        "label": "Break",
    }

    def test_it_is_a_band_untouched_by_a_save_and_still_kept_free(
        self, client: TestClient, rules: InMemoryAvailabilityRuleRepository, west: str
    ) -> None:
        _rule(rules, "floating_block", id="band-1", params=dict(self.BAND))
        bands = client.get(WEEK).json()["bands"]
        assert bands == [{"rule_id": "band-1", **self.BAND}]

        assert _put(client, [_block(0, "09:00", "17:00", west)]).status_code == 200
        (band,) = [r for r in rules.list_by_user(ME) if r.rule_type == "floating_block"]
        assert band.params == self.BAND
        assert band.id == "band-1"

        appts = InMemoryAppointmentRepository()
        app.dependency_overrides[get_appointment_repository] = lambda: appts
        zone = ZoneInfo(client.get(WEEK).json()["timezone"])
        appts.create(
            Appointment(
                id="appt-1",
                user_id=ME,
                patient_id="patient-1",
                title="Session",
                start_at=datetime(2027, 1, 4, 11, 0, tzinfo=zone),
                end_at=datetime(2027, 1, 4, 12, 30, tzinfo=zone),
                duration_minutes=90,
                status=AppointmentStatus.CONFIRMED,
                session_type="individual",
            )
        )
        starts = [s["start"] for s in _slots(client, duration=30)]
        assert "12:30" not in starts  # it would leave no 30 minutes free between 11 and 1
        assert "13:00" in starts


class _Recorded(_StoredRules):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []

    def lock_week(self, user_id: str) -> None:
        self.calls.append(f"lock {user_id}")

    def list_by_user(self, user_id: str) -> list[AvailabilityRule]:
        self.calls.append("read")
        return super().list_by_user(user_id)


def test_a_save_locks_the_clinicians_week_before_it_reads_it(client: TestClient, west: str) -> None:
    repo = _Recorded()
    app.dependency_overrides[get_availability_rule_repository] = lambda: repo
    assert _put(client, [_block(0, "09:00", "12:00", west)]).status_code == 200
    assert repo.calls[:2] == [f"lock {ME}", "read"]
