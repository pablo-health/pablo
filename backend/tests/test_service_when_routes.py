# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""When a service is offered, read as a week and saved whole, for the caller's own service."""

from __future__ import annotations

import contextlib
import copy
import uuid
from datetime import datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import pytest
from app.main import app
from app.routes import service_when
from app.routes.scheduling import (
    get_appointment_type_repository,
    get_availability_rule_repository,
    get_savepoint,
)
from app.routes.service_when import practice_has_one_clinician
from app.scheduling_engine.models.appointment_type import AppointmentType
from app.scheduling_engine.models.availability import AvailabilityRule, RuleType
from app.scheduling_engine.repositories.appointment_type import InMemoryAppointmentTypeRepository

from tests.test_availability_week_routes import ME, _rule
from tests.test_block_place_on_write import TYPE_ID, _StoredRules

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.scheduling_engine.repositories.availability_rule import (
        InMemoryAvailabilityRuleRepository,
    )
    from fastapi.testclient import TestClient

WHEN = f"/api/appointment-types/{TYPE_ID}/when"
FOLLOW_UP = "type-follow-up"
COLLEAGUES = "type-colleague"
#: A Monday; Monday to Sunday follow.
WEEK = [f"2027-01-{day:02d}" for day in range(4, 11)]


@pytest.fixture(autouse=True)
def rules(client: TestClient) -> Iterator[InMemoryAvailabilityRuleRepository]:
    """A fresh rule store, and the caller's two services beside a colleague's."""
    repo = _StoredRules()
    types = InMemoryAppointmentTypeRepository()
    types.create(AppointmentType(id=TYPE_ID, user_id=ME, name="Intake"))
    types.create(AppointmentType(id=FOLLOW_UP, user_id=ME, name="Follow-up"))
    types.create(AppointmentType(id=COLLEAGUES, user_id="colleague-9", name="Intake"))
    app.dependency_overrides[get_availability_rule_repository] = lambda: repo
    app.dependency_overrides[get_appointment_type_repository] = lambda: types
    app.dependency_overrides[practice_has_one_clinician] = lambda: True
    yield repo
    app.dependency_overrides.pop(practice_has_one_clinician, None)


def _any_week() -> list[dict[str, Any]]:
    return [{"day_of_week": d, "offered": "any", "ranges": []} for d in range(7)]


def _week(**days: dict[str, Any]) -> list[dict[str, Any]]:
    """Seven ``any`` days, with ``days`` (keyed ``d0`` to ``d6``) put in."""
    week = _any_week()
    for key, day in days.items():
        week[int(key[1])] = {"day_of_week": int(key[1]), **day}
    return week


def _times(*ranges: tuple[str, str], only: bool = False) -> dict[str, Any]:
    return {
        "offered": "times",
        "ranges": [
            {"start": s, "end": e, "only_this_service": only, "enforcement": "hard"}
            for s, e in ranges
        ],
    }


def _snapshot(rules: InMemoryAvailabilityRuleRepository) -> list[tuple[str, Any]]:
    return sorted((r.id, r.updated_at) for r in rules.list_by_user(ME))


def _starts(client: TestClient, day: str, type_id: str) -> list[str]:
    zone = ZoneInfo(client.get("/api/availability/week").json()["timezone"])
    resp = client.get(
        f"/api/availability/slots?date={day}&duration=60&appointment_type_id={type_id}"
    )
    assert resp.status_code == 200, resp.text
    return [
        datetime.fromisoformat(s["start"]).astimezone(zone).strftime("%H:%M")
        for s in resp.json()["slots"]
    ]


def _weekdays_9_to_5(rules: InMemoryAvailabilityRuleRepository) -> None:
    for day in range(5):
        _rule(
            rules, RuleType.WORKING_HOURS,
            params={"day_of_week": day, "start": "09:00", "end": "17:00", "place": "video"},
        )  # fmt: skip


def test_a_service_with_no_times_of_its_own_is_offered_any_time(client: TestClient) -> None:
    resp = client.get(WHEN)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"days": _any_week(), "one_clinician": True, "warnings": []}


def test_saving_what_was_read_creates_and_deletes_nothing(
    client: TestClient, rules: InMemoryAvailabilityRuleRepository
) -> None:
    _weekdays_9_to_5(rules)
    hours = {"day_of_week": 1, "start": "09:00", "end": "12:00"}
    _rule(rules, RuleType.WORKING_HOURS, params=hours, appointment_type_id=TYPE_ID)
    _rule(
        rules, RuleType.WORKING_HOURS, params={**hours, "day_of_week": 3},
        appointment_type_id=TYPE_ID, allow_other_types=False, enforcement="soft",
    )  # fmt: skip
    _rule(
        rules,
        RuleType.BLOCK_DAY_OF_WEEK,
        params={"day_of_week": 4},
        appointment_type_id=TYPE_ID,
    )
    _rule(rules, RuleType.MAX_PER_WEEK, params={"max": 2}, appointment_type_id=TYPE_ID)
    before = _snapshot(rules)

    read = client.get(WHEN).json()
    assert [d["offered"] for d in read["days"]] == [
        "any",
        "times",
        "any",
        "times",
        "none",
        "any",
        "any",
    ]
    resp = client.put(WHEN, json={"days": read["days"]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["days"] == read["days"]
    assert _snapshot(rules) == before


def test_tuesday_9_to_12_is_one_rule_for_this_service(
    client: TestClient, rules: InMemoryAvailabilityRuleRepository
) -> None:
    resp = client.put(WHEN, json={"days": _week(d1=_times(("09:00", "12:00")))})
    assert resp.status_code == 200, resp.text
    stored = rules.list_by_user(ME)
    assert [
        (r.rule_type, r.params, r.appointment_type_id, r.allow_other_types) for r in stored
    ] == [
        (
            RuleType.WORKING_HOURS,
            {"day_of_week": 1, "start": "09:00", "end": "12:00"},
            TYPE_ID,
            True,
        )
    ]
    assert resp.json()["days"][1] == _times(("09:00", "12:00")) | {"day_of_week": 1}


def test_a_time_kept_for_this_service_that_leaves_none_for_others_warns(
    client: TestClient, rules: InMemoryAvailabilityRuleRepository
) -> None:
    _weekdays_9_to_5(rules)
    resp = client.put(WHEN, json={"days": _week(d2=_times(("09:00", "17:00"), only=True))})
    assert resp.status_code == 200, resp.text
    assert resp.json()["warnings"] == ["This leaves no Wednesday time for any other service."]


def test_two_services_keeping_one_time_both_hear_it(
    client: TestClient, rules: InMemoryAvailabilityRuleRepository
) -> None:
    _weekdays_9_to_5(rules)
    _rule(
        rules, RuleType.WORKING_HOURS, params={"day_of_week": 0, "start": "11:00", "end": "13:00"},
        appointment_type_id=FOLLOW_UP, allow_other_types=False,
    )  # fmt: skip
    resp = client.put(WHEN, json={"days": _week(d0=_times(("09:00", "12:00"), only=True))})
    assert resp.json()["warnings"] == [
        "This time overlaps one another service already keeps on Monday."
        " Neither is offered the overlap."
    ]


def test_another_service_s_kept_time_does_not_warn_this_one(
    client: TestClient, rules: InMemoryAvailabilityRuleRepository
) -> None:
    _weekdays_9_to_5(rules)
    _rule(
        rules, RuleType.WORKING_HOURS, params={"day_of_week": 2, "start": "09:00", "end": "17:00"},
        appointment_type_id=FOLLOW_UP, allow_other_types=False,
    )  # fmt: skip
    resp = client.put(WHEN, json={"days": _week(d0=_times(("09:00", "12:00")))})
    assert resp.status_code == 200, resp.text
    assert resp.json()["warnings"] == []


@pytest.mark.parametrize("type_id", [COLLEAGUES, str(uuid.uuid4())])
def test_a_colleague_s_or_unknown_service_is_404(
    client: TestClient, rules: InMemoryAvailabilityRuleRepository, type_id: str
) -> None:
    url = f"/api/appointment-types/{type_id}/when"
    assert client.get(url).status_code == 404
    assert client.put(url, json={"days": _week(d1=_times(("09:00", "12:00")))}).status_code == 404
    assert rules.list_by_user(ME) == []


@pytest.mark.parametrize(
    "days",
    [
        _week(d1=_times(("12:00", "09:00"))),
        _week(d1={"offered": "times", "ranges": []}),
        _week(d1={"offered": "any", "ranges": _times(("09:00", "12:00"))["ranges"]}),
        _any_week()[:6],
        list(reversed(_any_week())),
    ],
    ids=["end before start", "times with none", "any with times", "six days", "out of order"],
)
def test_a_week_that_is_not_one_is_422(
    client: TestClient, rules: InMemoryAvailabilityRuleRepository, days: list[Any]
) -> None:
    assert client.put(WHEN, json={"days": days}).status_code == 422
    assert rules.list_by_user(ME) == []


def test_a_failed_write_leaves_the_earlier_rules_in_place(
    client: TestClient, rules: InMemoryAvailabilityRuleRepository
) -> None:
    hours = {"day_of_week": 1, "start": "09:00", "end": "12:00"}
    _rule(rules, RuleType.WORKING_HOURS, params=hours, appointment_type_id=TYPE_ID)
    before = copy.deepcopy(rules._rules)

    @contextlib.contextmanager
    def savepoint() -> Iterator[None]:
        held = copy.deepcopy(rules._rules)
        try:
            yield
        except Exception:
            rules._rules = held
            raise

    def failing_create(rule: AvailabilityRule) -> AvailabilityRule:
        raise RuntimeError("the database went away")

    app.dependency_overrides[get_savepoint] = lambda: savepoint
    rules.create = failing_create  # type: ignore[method-assign]
    try:
        with pytest.raises(RuntimeError):
            client.put(WHEN, json={"days": _week(d1=_times(("13:00", "15:00")))})
    finally:
        app.dependency_overrides.pop(get_savepoint, None)
    assert rules._rules == before


def test_mondays_and_wednesdays_9_to_12_only(
    client: TestClient, rules: InMemoryAvailabilityRuleRepository
) -> None:
    """A new-client visit offered Mon and Wed 9-12, never at another hour or on another day."""
    _weekdays_9_to_5(rules)
    morning = _times(("09:00", "12:00"))
    closed = {"offered": "none", "ranges": []}
    week = _week(d0=morning, d1=closed, d2=morning, d3=closed, d4=closed, d5=closed, d6=closed)
    assert client.put(WHEN, json={"days": week}).status_code == 200

    offered = {day: _starts(client, day, TYPE_ID) for day in WEEK}
    assert offered == {
        WEEK[0]: ["09:00", "10:00", "11:00"],
        WEEK[1]: [],
        WEEK[2]: ["09:00", "10:00", "11:00"],
        WEEK[3]: [],
        WEEK[4]: [],
        WEEK[5]: [],
        WEEK[6]: [],
    }
    assert _starts(client, WEEK[1], FOLLOW_UP)[-1] == "16:00"


def test_the_page_says_you_only_in_a_practice_of_one(client: TestClient) -> None:
    app.dependency_overrides[practice_has_one_clinician] = lambda: False
    assert client.get(WHEN).json()["one_clinician"] is False


@pytest.mark.parametrize(("clinicians", "one"), [(["a"], True), (["a", "b"], False)])
def test_one_clinician_counts_the_practice(
    monkeypatch: pytest.MonkeyPatch, clinicians: list[str], one: bool
) -> None:
    seen: list[str] = []

    def members(_session: object, schema: str) -> list[str]:
        seen.append(schema)
        return clinicians

    monkeypatch.setattr(service_when, "practice_clinicians", members)
    monkeypatch.setattr(service_when, "get_db_session", lambda: None)
    ctx = SimpleNamespace(practice_schema="practice_x")
    assert service_when.practice_has_one_clinician(ctx) is one  # type: ignore[arg-type]
    assert seen == ["practice_x"]
