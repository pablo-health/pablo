# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The practice's services across its clinicians, for the owner and admins.

Row security across clinicians, and all-or-nothing on real rows, are proven in
``tests_integration/database/test_practice_services_db.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from app.main import app
from app.routes import practice_services
from app.routes.scheduling import get_appointment_type_repository
from app.scheduling_engine.models.appointment_type import AppointmentType
from app.scheduling_engine.repositories.appointment_type import InMemoryAppointmentTypeRepository
from app.scheduling_engine.services.service_identity import service_key
from app.scheduling_engine.services.service_when import read_when

from tests.test_availability_week_access import (  # noqa: F401 — fixtures, used by name
    COLLEAGUE,
    ME,
    OUTSIDER,
    OWNER,
    as_admin,
    as_owner,
    members,
    practice,
)
from tests.test_availability_week_routes import rules  # noqa: F401 — a fixture, used by name
from tests.test_practice_admin_routes import _code
from tests.test_service_when_routes import _times, _week

if TYPE_CHECKING:
    from collections.abc import Iterator
    from unittest.mock import MagicMock

    from app.scheduling_engine.repositories.availability_rule import (
        InMemoryAvailabilityRuleRepository,
    )
    from fastapi.testclient import TestClient

SERVICES = "/api/practice/services"
INTAKE = f"{SERVICES}?name=Intake&minutes=60"
_T0 = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def types(client: TestClient, members: MagicMock) -> Iterator[InMemoryAppointmentTypeRepository]:  # noqa: F811
    """The owner's and colleague's Intake (60 min, one fee) and the colleague's Intake 90 min."""
    repo = InMemoryAppointmentTypeRepository()
    for i, (user_id, name, minutes) in enumerate(
        [(OWNER, "Intake", 60), (COLLEAGUE, " intake ", 60), (COLLEAGUE, "Intake long", 90)]
    ):
        repo.create(
            AppointmentType(
                id=f"{user_id}-{i}",
                user_id=user_id,
                name=name,
                duration_minutes=minutes,
                default_fee_cents=15000,
                created_at=_T0.replace(day=i + 1),
            )
        )
    app.dependency_overrides[get_appointment_type_repository] = lambda: repo
    app.dependency_overrides[practice_services.get_upcoming_counter] = lambda: _upcoming.get
    clinicians = sorted([OWNER, ME, COLLEAGUE])
    with (
        patch.object(practice_services, "get_db_session", return_value=members),
        patch.object(practice_services, "practice_clinicians", return_value=clinicians),
    ):
        yield repo
    _upcoming.clear()


#: Upcoming appointments by type id, for the counter the routes are given.
_upcoming: dict[str, int] = {}


def _mine(types: InMemoryAppointmentTypeRepository, user_id: str) -> list[tuple[str, int]]:
    return sorted((t.name, t.duration_minutes) for t in types.list_by_user(user_id))


def _service(client: TestClient, name: str, minutes: int) -> dict[str, Any]:
    listed = client.get(SERVICES)
    assert listed.status_code == 200, listed.text
    found: list[dict[str, Any]] = [
        s
        for s in listed.json()["data"]
        if service_key(s["name"], s["duration_minutes"]) == service_key(name, minutes)
    ]
    return found[0]


def test_service_key_ignores_spaces_and_case_and_keeps_the_length() -> None:
    assert service_key(" Intake ", 60) == service_key("INTAKE", 60)
    assert service_key("Intake", 60) != service_key("Intake", 90)


@pytest.mark.usefixtures("types")
def test_a_clinician_who_is_not_an_admin_is_403_and_nothing_changes(
    client: TestClient, types: InMemoryAppointmentTypeRepository
) -> None:
    for response in (
        client.get(SERVICES),
        client.post(SERVICES, json={"name": "Couples", "user_ids": [ME]}),
        client.patch(INTAKE, json={"default_fee_cents": 1}),
        client.put(f"{SERVICES}/clinicians?name=Intake&minutes=60", json={"user_ids": [ME]}),
        client.put(f"{SERVICES}/when?name=Intake&minutes=60", json={"days": _week()}),
        client.delete(INTAKE),
    ):
        assert response.status_code == 403, response.text
        assert _code(response) == "NOT_PRACTICE_ADMIN"
    assert _mine(types, ME) == []
    assert _mine(types, OWNER) == [("Intake", 60)]


@pytest.mark.parametrize("role", ["as_admin", "as_owner"])
def test_one_name_and_length_is_one_service_across_clinicians(
    request: pytest.FixtureRequest,
    client: TestClient,
    types: InMemoryAppointmentTypeRepository,
    role: str,
) -> None:
    request.getfixturevalue(role)
    listed = client.get(SERVICES)
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["clinicians"][0]["user_id"] == ME
    assert [(s["name"], s["duration_minutes"], s["offered_by"]) for s in body["data"]] == [
        ("Intake", 60, [OWNER, COLLEAGUE]),
        ("Intake long", 90, [COLLEAGUE]),
    ]
    assert body["data"][0]["default_fee_cents"] == 15000
    assert body["data"][0]["varies"] == []
    assert body["data"][0]["when_varies"] is False
    # Reading seeds nobody's services.
    assert _mine(types, ME) == []


@pytest.mark.usefixtures("as_admin")
def test_copies_that_disagree_are_named_in_varies_and_have_no_value(
    client: TestClient,
    types: InMemoryAppointmentTypeRepository,
    rules: InMemoryAvailabilityRuleRepository,  # noqa: F811 — the imported fixture
) -> None:
    colleague = types.get(f"{COLLEAGUE}-1", COLLEAGUE)
    assert colleague is not None
    colleague.where_offered = "video"
    types.update(colleague)
    saved = client.put(
        f"{SERVICES}/when?name=Intake&minutes=60",
        json={"days": _week(d1=_times(("09:00", "12:00")))},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["when"][1]["offered"] == "times"
    assert saved.json()["varies"] == ["where_offered"]
    assert saved.json()["where_offered"] is None
    for user_id, type_id in ((OWNER, f"{OWNER}-0"), (COLLEAGUE, f"{COLLEAGUE}-1")):
        assert read_when(rules.list_by_user(user_id), type_id).days[1].offered == "times"

    rules.delete(
        next(r.id for r in rules.list_by_user(COLLEAGUE) if r.appointment_type_id), COLLEAGUE
    )
    service = _service(client, "Intake", 60)
    assert (service["when"], service["when_varies"]) == (None, True)


@pytest.mark.usefixtures("as_admin")
def test_an_edit_is_written_to_every_copy_and_leaves_unsent_fields(
    client: TestClient, types: InMemoryAppointmentTypeRepository
) -> None:
    changed = client.patch(INTAKE, json={"default_fee_cents": 17500, "duration_minutes": 50})
    assert changed.status_code == 200, changed.text
    assert (changed.json()["duration_minutes"], changed.json()["offered_by"]) == (
        50,
        [OWNER, COLLEAGUE],
    )
    for type_id, user_id in ((f"{OWNER}-0", OWNER), (f"{COLLEAGUE}-1", COLLEAGUE)):
        copy = types.get(type_id, user_id)
        assert copy is not None
        assert (copy.default_fee_cents, copy.duration_minutes, copy.audience) == (
            17500,
            50,
            "existing",
        )
    assert client.patch(INTAKE, json={"offerable": False}).status_code == 404


@pytest.mark.usefixtures("as_admin")
def test_a_fee_the_copies_disagree_on_is_set_for_all_only_when_confirmed(
    client: TestClient, types: InMemoryAppointmentTypeRepository
) -> None:
    colleague = types.get(f"{COLLEAGUE}-1", COLLEAGUE)
    assert colleague is not None
    colleague.default_fee_cents = 12000
    types.update(colleague)
    assert _service(client, "Intake", 60)["varies"] == ["default_fee_cents"]

    for body in ({"default_fee_cents": 16000}, {"cpt": "90791"}):
        refused = client.patch(INTAKE, json=body)
        assert refused.status_code == 409, refused.text
        assert _code(refused) == "FEE_VARIES"
        fees = {
            c["user_id"]: c["default_fee_cents"]
            for c in refused.json()["error"]["details"]["copies"]
        }
        assert fees == {OWNER: 15000, COLLEAGUE: 12000}
    # A field that is not billed needs no confirmation.
    assert client.patch(INTAKE, json={"where_offered": "video"}).status_code == 200

    confirmed = client.patch(INTAKE, json={"default_fee_cents": 16000, "confirm": True})
    assert confirmed.status_code == 200, confirmed.text
    assert (confirmed.json()["default_fee_cents"], confirmed.json()["varies"]) == (16000, [])


@pytest.mark.usefixtures("as_admin")
def test_a_rename_that_collides_for_one_clinician_writes_nothing(
    client: TestClient, types: InMemoryAppointmentTypeRepository
) -> None:
    refused = client.patch(INTAKE, json={"name": "INTAKE LONG"})
    assert refused.status_code == 409, refused.text
    assert _code(refused) == "SERVICE_NAME_TAKEN"
    assert _mine(types, OWNER) == [("Intake", 60)]
    assert _mine(types, COLLEAGUE) == [(" intake ", 60), ("Intake long", 90)]


@pytest.mark.usefixtures("as_admin")
def test_create_add_and_take_off_clinicians(
    client: TestClient,
    types: InMemoryAppointmentTypeRepository,
    rules: InMemoryAvailabilityRuleRepository,  # noqa: F811 — the imported fixture
) -> None:
    created = client.post(
        SERVICES, json={"name": "Couples", "duration_minutes": 80, "user_ids": [ME, OWNER]}
    )
    assert created.status_code == 201, created.text
    assert created.json()["offered_by"] == [OWNER, ME]
    assert ("Couples", 80) in _mine(types, ME)

    assert (
        client.put(
            f"{SERVICES}/when?name=Couples&minutes=80",
            json={"days": _week(d0=_times(("09:00", "12:00")))},
        ).status_code
        == 200
    )
    moved = client.put(
        f"{SERVICES}/clinicians?name=Couples&minutes=80", json={"user_ids": [ME, COLLEAGUE]}
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["offered_by"] == [ME, COLLEAGUE]
    assert moved.json()["when"][0]["offered"] == "times"
    assert ("Couples", 80) not in _mine(types, OWNER)
    copy = moved.json()["type_ids"][COLLEAGUE]
    assert read_when(rules.list_by_user(COLLEAGUE), copy).days[0].offered == "times"


@pytest.mark.usefixtures("as_admin")
@pytest.mark.parametrize(
    "body",
    [{"user_ids": [OUTSIDER]}, {"user_ids": []}],
    ids=["outside the practice", "nobody"],
)
def test_clinicians_outside_the_practice_or_none_are_422(
    client: TestClient, types: InMemoryAppointmentTypeRepository, body: dict[str, Any]
) -> None:
    for response in (
        client.put(f"{SERVICES}/clinicians?name=Intake&minutes=60", json=body),
        client.post(SERVICES, json={"name": "Couples", **body}),
    ):
        assert response.status_code == 422, response.text
    assert _mine(types, OWNER) == [("Intake", 60)]
    assert ("Couples", 50) not in _mine(types, OUTSIDER)


@pytest.mark.usefixtures("as_admin")
def test_an_unknown_service_is_404(
    client: TestClient, types: InMemoryAppointmentTypeRepository
) -> None:
    for response in (
        client.patch(f"{SERVICES}?name=Intake&minutes=90", json={"offerable": False}),
        client.put(f"{SERVICES}/clinicians?name=Nope&minutes=60", json={"user_ids": [ME]}),
        client.delete(f"{SERVICES}?name=Intake&minutes=45"),
    ):
        assert response.status_code == 404, response.text
        assert _code(response) == "SERVICE_NOT_FOUND"


@pytest.mark.usefixtures("as_admin")
def test_taking_off_a_clinician_with_upcoming_appointments_asks_first(
    client: TestClient, types: InMemoryAppointmentTypeRepository
) -> None:
    _upcoming[f"{COLLEAGUE}-1"] = 3
    off = f"{SERVICES}/clinicians?name=Intake&minutes=60"
    asked = client.put(off, json={"user_ids": [OWNER]})
    assert asked.status_code == 409, asked.text
    assert _code(asked) == "UPCOMING_APPOINTMENTS"
    assert asked.json()["error"]["details"]["count"] == 3
    assert (" intake ", 60) in _mine(types, COLLEAGUE)
    refused = client.delete(INTAKE)
    assert refused.status_code == 409, refused.text

    kept = client.put(off, json={"user_ids": [OWNER], "upcoming": "keep"})
    assert kept.status_code == 200, kept.text
    assert kept.json()["offered_by"] == [OWNER]
    assert _mine(types, COLLEAGUE) == [("Intake long", 90)]

    deleted = client.delete(INTAKE)
    assert deleted.status_code == 204, deleted.text
    assert _mine(types, OWNER) == []


@pytest.mark.usefixtures("as_admin")
@pytest.mark.parametrize("field", ["name", "duration_minutes", "audience", "horizon"])
def test_null_for_a_field_every_copy_needs_is_422(
    client: TestClient, types: InMemoryAppointmentTypeRepository, field: str
) -> None:
    resp = client.patch(INTAKE, json={field: None})
    assert resp.status_code == 422, resp.text
    assert _mine(types, OWNER) == [("Intake", 60)]


@pytest.mark.usefixtures("as_admin")
def test_null_clears_the_fee_and_the_code_for_every_copy(
    client: TestClient, types: InMemoryAppointmentTypeRepository
) -> None:
    resp = client.patch(INTAKE, json={"default_fee_cents": None, "cpt": None})
    assert resp.status_code == 200, resp.text
    assert {t.default_fee_cents for t in types.list_by_user(OWNER)} == {None}


@pytest.mark.usefixtures("as_admin")
def test_a_week_save_locks_every_clinician_in_one_order_before_writing(
    client: TestClient,
    types: InMemoryAppointmentTypeRepository,
    rules: InMemoryAvailabilityRuleRepository,  # noqa: F811 — the imported fixture
) -> None:
    """Copies are oldest first (the owner's); both weeks are locked by user id before a write."""
    calls: list[str] = []
    create = rules.create
    with (
        patch.object(rules, "lock_week", side_effect=lambda u: calls.append(f"lock {u}")),
        patch.object(rules, "create", side_effect=lambda r: calls.append("write") or create(r)),
    ):
        saved = client.put(
            f"{SERVICES}/when?name=Intake&minutes=60",
            json={"days": _week(d1=_times(("09:00", "12:00")))},
        )
    assert saved.status_code == 200, saved.text
    assert calls[:2] == [f"lock {u}" for u in sorted([OWNER, COLLEAGUE])]
