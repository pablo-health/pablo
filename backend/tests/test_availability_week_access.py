# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Whose week a request reads and saves.

Every clinician reads and saves their own week. The practice owner or an admin
may also read and save a colleague's, and list the practice's clinicians to
choose from; anyone else gets 403, and an id that is not a clinician of the
practice is 404. Row security across clinicians is proven against Postgres in
``tests_integration/database/test_availability_week_cross_clinician.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import pytest
from app.routes import availability_week, schedule_owner

from tests.test_availability_week_routes import (  # noqa: F401 — rules is a fixture, used by name
    _block,
    rules,
)
from tests.test_block_place_on_write import _office
from tests.test_practice_admin_routes import _code, _user

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.models import User
    from app.practice_locations.repository import InMemoryPracticeLocationRepository
    from app.repositories.practice_admin import InMemoryPracticeAdminRepository
    from app.repositories.user import InMemoryUserRepository
    from app.scheduling_engine.repositories.availability_rule import (
        InMemoryAvailabilityRuleRepository,
    )
    from fastapi.testclient import TestClient

WEEK = "/api/availability/week"
CLINICIANS = "/api/availability/week/clinicians"
ME = "test-user-123"
OWNER = "owner-0000"
COLLEAGUE = "colleague-1111"
OUTSIDER = "outsider-2222"
SCHEMA = "practice_test"


@pytest.fixture
def practice() -> SimpleNamespace:
    """The caller's practice; a test makes the caller its owner by changing ``owner_user_id``."""
    return SimpleNamespace(
        id="test-practice",
        owner_email="owner@example.com",
        owner_user_id=OWNER,
        schema_name=SCHEMA,
    )


@pytest.fixture(autouse=True)
def members(
    practice: SimpleNamespace, mock_user: User, mock_user_repo: InMemoryUserRepository
) -> Iterator[MagicMock]:
    """The practice: the owner, the caller and a colleague. The outsider is elsewhere."""
    for member in (
        mock_user,
        _user(OWNER, "owner@example.com", "Olive Owner"),
        _user(COLLEAGUE, "colleague@example.com", "Avery Colleague"),
        _user(OUTSIDER, "outsider@example.com", "Nobody Here"),
    ):
        mock_user_repo.update(member)
    mock_user_repo.update_preferences(COLLEAGUE, {"timezone": "America/Chicago"})

    session = MagicMock()
    session.get.return_value = practice
    clinicians = sorted([OWNER, ME, COLLEAGUE])
    with (
        patch("app.auth.service._resolve_practice", return_value=(practice.id, SCHEMA)),
        patch("app.db.get_db_session", return_value=session),
        patch.object(availability_week, "get_db_session", return_value=session),
        patch.object(schedule_owner, "get_db_session", return_value=session),
        patch.object(availability_week, "practice_clinicians", return_value=clinicians),
        patch.object(schedule_owner, "practice_clinicians", return_value=clinicians),
    ):
        yield session


@pytest.fixture
def as_admin(practice_admins: InMemoryPracticeAdminRepository) -> None:
    practice_admins.grant(ME, OWNER, datetime(2026, 1, 1, tzinfo=UTC))


@pytest.fixture
def as_owner(practice: SimpleNamespace) -> None:
    practice.owner_user_id = ME
    practice.owner_email = "test@example.com"


@pytest.fixture
def office(practice_locations: InMemoryPracticeLocationRepository) -> str:
    return _office(practice_locations, "Westside")


def _put(client: TestClient, user_id: str | None, office: str, start: str = "09:00") -> Any:
    query = "" if user_id is None else f"?user_id={user_id}"
    return client.put(
        WEEK + query,
        json={"repeats": "every_week", "blocks": [_block(0, start, "12:00", office)]},
    )


def _starts(repo: InMemoryAvailabilityRuleRepository, user_id: str) -> list[str]:
    return sorted(rule.params["start"] for rule in repo.list_by_user(user_id))


class TestOwnWeek:
    @pytest.mark.parametrize("user_id", [None, ME])
    def test_a_clinician_reads_and_saves_their_own(
        self,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,  # noqa: F811 — the imported fixture
        office: str,
        user_id: str | None,
    ) -> None:
        saved = _put(client, user_id, office)
        assert saved.status_code == 200, saved.text
        assert saved.json()["user_id"] == ME
        assert _starts(rules, ME) == ["09:00"]

        query = "" if user_id is None else f"?user_id={user_id}"
        read = client.get(WEEK + query)
        assert read.status_code == 200
        assert read.json()["user_id"] == ME
        assert read.json()["can_edit"] is True


class TestAColleaguesWeek:
    # OUTSIDER pins 403 before 404: a non-admin must not learn who is in the practice.
    @pytest.mark.parametrize("target", [COLLEAGUE, OUTSIDER])
    def test_a_clinician_who_is_not_an_admin_is_403_on_read_and_save(
        self,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,  # noqa: F811 — the imported fixture
        office: str,
        target: str,
    ) -> None:
        read = client.get(f"{WEEK}?user_id={target}")
        assert read.status_code == 403
        assert _code(read) == "NOT_PRACTICE_ADMIN"

        saved = _put(client, target, office)
        assert saved.status_code == 403
        assert _code(saved) == "NOT_PRACTICE_ADMIN"
        assert rules.list_by_user(target) == []
        assert rules.list_by_user(ME) == []

    @pytest.mark.parametrize("role", ["as_admin", "as_owner"])
    def test_an_admin_or_the_owner_reads_and_saves_it(
        self,
        request: pytest.FixtureRequest,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,  # noqa: F811 — the imported fixture
        office: str,
        role: str,
    ) -> None:
        request.getfixturevalue(role)
        _put(client, None, office, start="08:00")

        saved = _put(client, COLLEAGUE, office)
        assert saved.status_code == 200, saved.text
        assert _starts(rules, COLLEAGUE) == ["09:00"]
        assert _starts(rules, ME) == ["08:00"]

        read = client.get(f"{WEEK}?user_id={COLLEAGUE}")
        assert read.status_code == 200
        week = read.json()
        assert (week["user_id"], week["name"], week["timezone"], week["can_edit"]) == (
            COLLEAGUE,
            "Avery Colleague",
            "America/Chicago",
            True,
        )
        assert [b["start"] for b in week["blocks"]] == ["09:00"]
        assert week == saved.json()

    def test_a_colleagues_week_is_read_and_saved_as_that_colleague(
        self, client: TestClient, members: MagicMock, office: str, as_admin: None
    ) -> None:
        assert client.get(f"{WEEK}?user_id={COLLEAGUE}").status_code == 200
        assert _put(client, COLLEAGUE, office).status_code == 200
        armed_as = [
            call.args[1]["value"]
            for call in members.execute.call_args_list
            if len(call.args) > 1 and call.args[1].get("value") == COLLEAGUE
        ]
        assert len(armed_as) == 2

    def test_someone_outside_the_practice_is_404_even_for_an_admin(
        self,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,  # noqa: F811 — the imported fixture
        office: str,
        as_admin: None,
    ) -> None:
        for response in (client.get(f"{WEEK}?user_id={OUTSIDER}"), _put(client, OUTSIDER, office)):
            assert response.status_code == 404
            assert _code(response) == "NOT_A_CLINICIAN"
        assert rules.list_by_user(OUTSIDER) == []


class TestWhoToChooseFrom:
    def test_a_clinician_who_is_not_an_admin_is_403(self, client: TestClient) -> None:
        response = client.get(CLINICIANS)
        assert response.status_code == 403
        assert _code(response) == "NOT_PRACTICE_ADMIN"

    @pytest.mark.parametrize("role", ["as_admin", "as_owner"])
    def test_an_admin_sees_every_clinician_by_name_themself_first(
        self, request: pytest.FixtureRequest, client: TestClient, role: str
    ) -> None:
        request.getfixturevalue(role)
        response = client.get(CLINICIANS)
        assert response.status_code == 200, response.text
        assert response.json() == {
            "data": [
                {"user_id": ME, "name": "Test Therapist"},
                {"user_id": COLLEAGUE, "name": "Avery Colleague"},
                {"user_id": OWNER, "name": "Olive Owner"},
            ]
        }
