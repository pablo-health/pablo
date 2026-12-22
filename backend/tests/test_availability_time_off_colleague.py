# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Time off for a colleague, through ``/api/availability/rules?user_id=``.

The practice owner or an admin may list, add and remove a colleague's time off
(a range of dates or single dates); limits, buffers and hours stay the
clinician's own. Row security across clinicians is proven against Postgres in
``tests_integration/database/test_availability_week_cross_clinician.py``.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pytest
from app.scheduling_engine.models.availability import AvailabilityRule

from tests.test_availability_week_access import (  # noqa: F401 — fixtures, used by name
    COLLEAGUE,
    ME,
    OUTSIDER,
    as_admin,
    as_owner,
    members,
    practice,
)
from tests.test_availability_week_routes import rules  # noqa: F401 — a fixture, used by name
from tests.test_practice_admin_routes import _code

if TYPE_CHECKING:
    from app.scheduling_engine.repositories.availability_rule import (
        InMemoryAvailabilityRuleRepository,
    )
    from fastapi.testclient import TestClient

RULES = "/api/availability/rules"
DATE_RANGE = {
    "rule_type": "block_date_range",
    "params": {"start_date": "2027-02-01", "end_date": "2027-02-03"},
}
SICK_DAY = {"rule_type": "block_specific_dates", "params": {"dates": ["2027-03-01"]}}
TIME_OFF = [DATE_RANGE, SICK_DAY]
LIMIT = {"rule_type": "max_per_day", "params": {"max": 4}}


def _seed(repo: InMemoryAvailabilityRuleRepository, user_id: str, body: dict[str, Any]) -> str:
    rule = repo.create(
        AvailabilityRule(
            id=str(uuid.uuid4()),
            user_id=user_id,
            rule_type=body["rule_type"],
            enforcement="hard",
            params=body["params"],
        )
    )
    return rule.id


def _types(repo: InMemoryAvailabilityRuleRepository, user_id: str) -> list[str]:
    return sorted(rule.rule_type for rule in repo.list_by_user(user_id))


def _query(user_id: str | None) -> str:
    return "" if user_id is None else f"?user_id={user_id}"


class TestOwnTimeOff:
    @pytest.mark.parametrize("user_id", [None, ME])
    @pytest.mark.parametrize("body", [*TIME_OFF, LIMIT], ids=lambda b: b["rule_type"])
    def test_a_clinician_adds_lists_and_removes_their_own_as_today(
        self,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,  # noqa: F811 — the imported fixture
        user_id: str | None,
        body: dict[str, Any],
    ) -> None:
        added = client.post(RULES + _query(user_id), json=body)
        assert added.status_code == 201, added.text
        assert added.json()["user_id"] == ME
        assert [r["id"] for r in client.get(RULES + _query(user_id)).json()["data"]] == [
            added.json()["id"]
        ]
        removed = client.delete(f"{RULES}/{added.json()['id']}{_query(user_id)}")
        assert removed.status_code == 204
        assert rules.list_by_user(ME) == []


class TestAColleaguesTimeOff:
    # OUTSIDER pins 403 before 404: a non-admin must not learn who is in the practice.
    @pytest.mark.parametrize("target", [COLLEAGUE, OUTSIDER])
    def test_a_clinician_who_is_not_an_admin_is_403(
        self,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,  # noqa: F811 — the imported fixture
        target: str,
    ) -> None:
        kept = _seed(rules, target, SICK_DAY)
        for response in (
            client.get(RULES + _query(target)),
            client.post(RULES + _query(target), json=DATE_RANGE),
            client.delete(f"{RULES}/{kept}{_query(target)}"),
        ):
            assert response.status_code == 403
            assert _code(response) == "NOT_PRACTICE_ADMIN"
        assert _types(rules, target) == ["block_specific_dates"]
        assert rules.list_by_user(ME) == []

    @pytest.mark.parametrize("role", ["as_admin", "as_owner"])
    @pytest.mark.parametrize("body", TIME_OFF, ids=lambda b: b["rule_type"])
    def test_an_admin_or_the_owner_adds_lists_and_removes_it(
        self,
        request: pytest.FixtureRequest,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,  # noqa: F811 — the imported fixture
        role: str,
        body: dict[str, Any],
    ) -> None:
        request.getfixturevalue(role)
        mine = _seed(rules, ME, SICK_DAY)
        _seed(rules, COLLEAGUE, LIMIT)

        added = client.post(RULES + _query(COLLEAGUE), json=body)
        assert added.status_code == 201, added.text
        assert added.json()["user_id"] == COLLEAGUE
        assert _types(rules, COLLEAGUE) == sorted([body["rule_type"], "max_per_day"])

        # Only the colleague's time off is listed: their limits stay their own.
        listed = client.get(RULES + _query(COLLEAGUE))
        assert listed.status_code == 200
        assert [r["id"] for r in listed.json()["data"]] == [added.json()["id"]]

        assert client.delete(f"{RULES}/{added.json()['id']}{_query(COLLEAGUE)}").status_code == 204
        assert _types(rules, COLLEAGUE) == ["max_per_day"]
        assert [rule.id for rule in rules.list_by_user(ME)] == [mine]

    @pytest.mark.usefixtures("as_admin")
    def test_limits_and_buffers_stay_the_colleagues_own(
        self,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,  # noqa: F811 — the imported fixture
    ) -> None:
        limit = _seed(rules, COLLEAGUE, LIMIT)
        for response in (
            client.post(RULES + _query(COLLEAGUE), json=LIMIT),
            client.post(
                RULES + _query(COLLEAGUE),
                json={"rule_type": "buffer_before", "params": {"minutes": 10}},
            ),
            client.delete(f"{RULES}/{limit}{_query(COLLEAGUE)}"),
        ):
            assert response.status_code == 403
            assert _code(response) == "TIME_OFF_ONLY"
        assert [rule.id for rule in rules.list_by_user(COLLEAGUE)] == [limit]
        assert rules.list_by_user(ME) == []

    @pytest.mark.usefixtures("as_admin")
    def test_an_admin_cannot_remove_their_own_rule_through_a_colleague(
        self,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,  # noqa: F811 — the imported fixture
    ) -> None:
        mine = _seed(rules, ME, SICK_DAY)
        response = client.delete(f"{RULES}/{mine}{_query(COLLEAGUE)}")
        assert response.status_code == 404
        assert [rule.id for rule in rules.list_by_user(ME)] == [mine]

    @pytest.mark.usefixtures("as_admin")
    def test_someone_outside_the_practice_is_404_even_for_an_admin(
        self,
        client: TestClient,
        rules: InMemoryAvailabilityRuleRepository,  # noqa: F811 — the imported fixture
    ) -> None:
        kept = _seed(rules, OUTSIDER, SICK_DAY)
        for response in (
            client.get(RULES + _query(OUTSIDER)),
            client.post(RULES + _query(OUTSIDER), json=DATE_RANGE),
            client.delete(f"{RULES}/{kept}{_query(OUTSIDER)}"),
        ):
            assert response.status_code == 404
            assert _code(response) == "NOT_A_CLINICIAN"
        assert _types(rules, OUTSIDER) == ["block_specific_dates"]
