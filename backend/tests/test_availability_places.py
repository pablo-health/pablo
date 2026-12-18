# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A time is offered only where the block, the service's place and its window agree.

Monday 2027-01-04 in UTC, so a slot's start reads as the wall clock.
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from app.scheduling_engine.models.availability import AvailabilityRule
from app.scheduling_engine.models.slot_place import VIDEO, PlaceFacts, SlotPlace
from app.scheduling_engine.repositories.appointment import InMemoryAppointmentRepository
from app.scheduling_engine.repositories.availability_rule import (
    AvailabilityRuleRepository,
    InMemoryAvailabilityRuleRepository,
)
from app.scheduling_engine.services.availability import AvailabilityEngine

if TYPE_CHECKING:
    from app.scheduling_engine.models.appointment_type import WhereOffered

USER = "user-1"
DAY = "2027-01-04"
OFFICE_A = "0c6a1f6e-0000-4000-8000-00000000000a"
OFFICE_B = "0c6a1f6e-0000-4000-8000-00000000000b"
AT_A = SlotPlace("office", OFFICE_A)
AT_B = SlotPlace("office", OFFICE_B)
IN_PERSON, VIDEO_ONLY, EITHER = "type-in-person", "type-video", "type-either"
WHERE: dict[str, WhereOffered] = {IN_PERSON: "in_person", VIDEO_ONLY: "video", EITHER: "either"}
_ids = itertools.count()


def _office(start: str, end: str, office: str = OFFICE_A, *, video: bool = True) -> dict[str, Any]:
    return {
        "day_of_week": 0,
        "start": start,
        "end": end,
        "place": "office",
        "location_id": office,
        "video_from_office": video,
    }


def _video(start: str, end: str) -> dict[str, Any]:
    return {"day_of_week": 0, "start": start, "end": end, "place": "video"}


def _rule(params: dict[str, Any], type_id: str | None = None) -> AvailabilityRule:
    return AvailabilityRule(
        id=f"rule-{next(_ids)}",
        user_id=USER,
        rule_type="working_hours",
        enforcement="hard",
        params=params,
        appointment_type_id=type_id,
    )


def _engine(
    *blocks: dict[str, Any],
    windows: tuple[tuple[str, str, str], ...] = (),
    closed: frozenset[str] = frozenset(),
    window_day: int = 0,
) -> AvailabilityEngine:
    rules = InMemoryAvailabilityRuleRepository()
    rules.facts = PlaceFacts(where_offered=WHERE, closed_location_ids=closed)
    for params in blocks:
        rules.create(_rule(params))
    for type_id, start, end in windows:
        rules.create(_rule({"day_of_week": window_day, "start": start, "end": end}, type_id))
    return AvailabilityEngine(rules, InMemoryAppointmentRepository())


def _offered(
    engine: AvailabilityEngine,
    type_id: str | None,
    duration: int = 60,
    at: SlotPlace | None = None,
) -> list[tuple[str, list[SlotPlace]]]:
    result = engine.get_free_slots(USER, DAY, duration, appointment_type_id=type_id, at=at)
    return [(s.start[11:16], s.places) for s in result.slots]


MORNING = ["09:00", "10:00", "11:00"]
EVENING = ["17:00", "18:00", "19:00"]


def _each(starts: list[str], places: list[SlotPlace]) -> list[tuple[str, list[SlotPlace]]]:
    return [(start, places) for start in starts]


def test_an_office_block_taking_video_hosts_every_service() -> None:
    engine = _engine(_office("09:00", "12:00"))
    assert _offered(engine, IN_PERSON) == _each(MORNING, [AT_A])
    assert _offered(engine, VIDEO_ONLY) == _each(MORNING, [VIDEO])
    assert _offered(engine, EITHER) == _each(MORNING, [AT_A, VIDEO])


def test_an_office_block_without_video_hosts_in_person_only() -> None:
    engine = _engine(_office("09:00", "12:00", video=False))
    assert _offered(engine, IN_PERSON) == _each(MORNING, [AT_A])
    assert _offered(engine, VIDEO_ONLY) == []
    assert _offered(engine, EITHER) == _each(MORNING, [AT_A])


def test_a_video_block_hosts_video_only() -> None:
    engine = _engine(_video("09:00", "12:00"))
    assert _offered(engine, VIDEO_ONLY) == _each(MORNING, [VIDEO])
    assert _offered(engine, IN_PERSON) == []
    assert _offered(engine, EITHER) == _each(MORNING, [VIDEO])


def test_an_office_morning_and_a_video_evening() -> None:
    takes_video = _engine(_office("09:00", "12:00"), _video("17:00", "20:00"))
    assert _offered(takes_video, IN_PERSON) == _each(MORNING, [AT_A])
    assert _offered(takes_video, VIDEO_ONLY) == _each(MORNING + EVENING, [VIDEO])
    no_video = _engine(_office("09:00", "12:00", video=False), _video("17:00", "20:00"))
    assert _offered(no_video, VIDEO_ONLY) == _each(EVENING, [VIDEO])


def test_no_slot_spans_two_blocks() -> None:
    engine = _engine(_office("09:00", "12:00", video=False), _video("12:00", "15:00"))
    assert _offered(engine, EITHER, duration=50) == [
        ("09:00", [AT_A]),
        ("09:50", [AT_A]),
        ("10:40", [AT_A]),
        ("12:00", [VIDEO]),
        ("12:50", [VIDEO]),
        ("13:40", [VIDEO]),
    ]


def test_the_block_the_place_and_the_window_all_agree() -> None:
    window = ((IN_PERSON, "08:00", "13:00"),)
    office_day = _engine(_office("09:00", "17:00"), windows=window)
    assert _offered(office_day, IN_PERSON) == _each([*MORNING, "12:00"], [AT_A])
    video_morning = _engine(_video("09:00", "12:00"), windows=window)
    result = video_morning.get_free_slots(USER, DAY, 60, appointment_type_id=IN_PERSON)
    assert result.configured
    assert result.slots == []


def test_a_window_on_another_weekday_leaves_the_day_whole() -> None:
    tuesday = ((IN_PERSON, "08:00", "10:00"),)
    engine = _engine(_office("09:00", "17:00"), windows=tuesday, window_day=1)
    day = [f"{hour:02d}:00" for hour in range(9, 17)]
    assert _offered(engine, IN_PERSON) == _each(day, [AT_A])


def test_slots_run_in_time_order_whatever_order_the_blocks_were_stored() -> None:
    engine = _engine(_video("17:00", "20:00"), _office("09:00", "12:00"))
    assert _offered(engine, EITHER) == [
        *_each(MORNING, [AT_A, VIDEO]),
        *_each(EVENING, [VIDEO]),
    ]


def test_asking_for_one_place() -> None:
    engine = _engine(_office("09:00", "12:00"), _video("17:00", "20:00"))
    assert _offered(engine, EITHER, at=VIDEO) == _each(MORNING + EVENING, [VIDEO])
    assert _offered(engine, EITHER, at=AT_B) == []
    assert _offered(engine, EITHER, at=AT_A) == _each(MORNING, [AT_A])
    assert _offered(engine, EITHER, at=SlotPlace("office")) == _each(MORNING, [AT_A])
    assert _offered(engine, VIDEO_ONLY, at=AT_A) == []


def test_an_archived_office_still_takes_video() -> None:
    closed = frozenset({OFFICE_A})
    engine = _engine(_office("09:00", "12:00"), closed=closed)
    assert _offered(engine, IN_PERSON) == []
    assert _offered(engine, VIDEO_ONLY) == _each(MORNING, [VIDEO])
    assert _offered(engine, EITHER) == _each(MORNING, [VIDEO])
    without_video = _engine(_office("09:00", "12:00", video=False), closed=closed)
    assert _offered(without_video, EITHER) == []


def test_another_office_stays_open_when_one_is_archived() -> None:
    engine = _engine(_office("09:00", "12:00", OFFICE_B), closed=frozenset({OFFICE_A}))
    assert _offered(engine, IN_PERSON) == _each(MORNING, [AT_B])


def test_no_travel_time_between_offices() -> None:
    engine = _engine(_office("09:00", "12:00"), _office("12:00", "17:00", OFFICE_B))
    offered = _offered(engine, IN_PERSON)
    assert ("11:00", [AT_A]) in offered
    assert ("12:00", [AT_B]) in offered
    afternoon = ["12:00", "13:00", "14:00", "15:00", "16:00"]
    assert [start for start, _ in offered] == MORNING + afternoon


class _PlainRepository(AvailabilityRuleRepository):
    """A repository written before places: it does not know about place facts."""

    def __init__(self, rules: list[AvailabilityRule]) -> None:
        self._rules = rules

    def get(self, rule_id: str, user_id: str) -> AvailabilityRule | None:
        return next((r for r in self._rules if r.id == rule_id and r.user_id == user_id), None)

    def list_by_user(self, user_id: str) -> list[AvailabilityRule]:
        return [r for r in self._rules if r.user_id == user_id]

    def create(self, rule: AvailabilityRule) -> AvailabilityRule:
        raise NotImplementedError

    def update(self, rule: AvailabilityRule) -> AvailabilityRule:
        raise NotImplementedError

    def delete(self, rule_id: str, user_id: str) -> bool:
        raise NotImplementedError


def test_defaults_narrow_nothing() -> None:
    legacy = {"day_of_week": 0, "start": "09:00", "end": "12:00"}
    plain = AvailabilityEngine(_PlainRepository([_rule(legacy)]), InMemoryAppointmentRepository())
    assert _offered(plain, IN_PERSON) == _each(MORNING, [SlotPlace("office"), VIDEO])
    # A listing that names no service is judged "either", whatever the services say.
    narrowed = _engine(_office("09:00", "12:00", video=False))
    assert _offered(narrowed, None) == _each(MORNING, [AT_A])
    assert _offered(_engine(_video("09:00", "12:00")), None) == _each(MORNING, [VIDEO])


def test_existing_call_shapes_still_work() -> None:
    engine = _engine(_office("09:00", "12:00"))
    # routes/public_booking.py: user, date and duration positionally, the type by keyword.
    listed = engine.get_free_slots(USER, DAY, 60, appointment_type_id=IN_PERSON)
    assert [s.start[11:16] for s in listed.slots] == MORNING
    # routes/patient_booking.py listing: tz and a type that may be None.
    listed = engine.get_free_slots(USER, DAY, 60, tz=UTC, appointment_type_id=None)
    assert [s.start[11:16] for s in listed.slots] == MORNING
    start = datetime(2027, 1, 4, 13, tzinfo=UTC)
    checked = engine.check_conflicts(USER, start, start.replace(hour=14), tz=UTC)
    assert [c.message for c in checked.conflicts] == ["Outside working hours (09:00-12:00)"]
