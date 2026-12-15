# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A practice hold's message switch, and the request gate's refusal.

The database half (placing, releasing, the audit rows and the public doors) is
in ``tests_integration/database/test_practice_hold_db.py``.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from app.db import _current_tenant_schema, _request_session
from app.db.middleware import DatabaseSessionMiddleware, _practice_hold_refusal
from app.practice_hold import (
    HOLD_STATUS_PATH,
    PRACTICE_HOLD_STATE,
    PRACTICE_ON_HOLD,
    PracticeHold,
    reachable_while_held,
)
from app.settings import Settings

FIRST = "Someone will be in touch."
LATER = "Write to us to keep using your account."


def _hold(held_at: datetime, *, days: int | None = 2) -> PracticeHold:
    return PracticeHold(
        id="h1",
        practice_id="p1",
        reason="checking details",
        message=FIRST,
        later_message=None if days is None else LATER,
        later_after_business_days=days,
        held_at=held_at,
        held_by="operator",
    )


def _utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=UTC)


class TestCurrentMessage:
    """Business days are Monday to Friday less federal holidays, in America/New_York."""

    def test_without_a_later_message_the_first_one_stays(self) -> None:
        hold = _hold(_utc(2026, 12, 11, 20), days=None)
        assert hold.current_message(_utc(2027, 3, 1, 12)) == FIRST

    @pytest.mark.parametrize(
        ("now", "expected"),
        [
            (_utc(2026, 12, 12, 15), FIRST),  # Saturday
            (_utc(2026, 12, 14, 15), FIRST),  # Monday, business day 1
            (_utc(2026, 12, 15, 15), FIRST),  # Tuesday, business day 2
            (_utc(2026, 12, 16, 15), LATER),  # Wednesday: two have passed
        ],
    )
    def test_a_friday_hold_switches_after_two_business_days(
        self, now: datetime, expected: str
    ) -> None:
        hold = _hold(_utc(2026, 12, 11, 20))  # Friday 3pm in New York
        assert hold.current_message(now) == expected

    @pytest.mark.parametrize(
        ("now", "expected"),
        [
            (_utc(2026, 12, 25, 15), FIRST),  # Christmas, a Friday
            (_utc(2026, 12, 28, 15), FIRST),  # Monday, business day 2
            (_utc(2026, 12, 29, 15), LATER),
        ],
    )
    def test_a_holiday_is_not_a_business_day(self, now: datetime, expected: str) -> None:
        hold = _hold(_utc(2026, 12, 23, 15))  # Wednesday; Thursday is day 1
        assert hold.current_message(now) == expected

    def test_the_switch_is_at_midnight_in_the_deployment_zone(self) -> None:
        hold = _hold(_utc(2026, 12, 11, 20))
        # Tuesday 23:59:59 and Wednesday 00:00 in New York.
        assert hold.current_message(_utc(2026, 12, 16, 4, 59, 59)) == FIRST
        assert hold.current_message(_utc(2026, 12, 16, 5)) == LATER

    def test_the_hold_day_is_read_in_the_deployment_zone(self) -> None:
        # Thursday 10pm in New York is already Friday in UTC. Counted from
        # Thursday, Monday is day 2 and Tuesday shows the later message;
        # counted from the UTC Friday it would not until Wednesday.
        hold = _hold(_utc(2026, 12, 11, 3))
        assert hold.current_message(_utc(2026, 12, 14, 15)) == FIRST
        assert hold.current_message(_utc(2026, 12, 15, 15)) == LATER


class TestSettings:
    def test_a_later_message_needs_its_business_days(self) -> None:
        with pytest.raises(ValueError, match="set together"):
            Settings(practice_hold_later_message=LATER)

    def test_business_days_need_a_later_message(self) -> None:
        with pytest.raises(ValueError, match="set together"):
            Settings(practice_hold_later_after_business_days=2)

    def test_an_unknown_zone_is_refused(self) -> None:
        with pytest.raises(ValueError, match="Nowhere"):
            Settings(practice_hold_timezone="Nowhere/Atlantis")


class TestReachableWhileHeld:
    @pytest.mark.parametrize(
        "path",
        [
            HOLD_STATUS_PATH,
            "/api/admin/practices/p1/hold",
            "/api/admin/practices/p1/hold/release",
        ],
    )
    def test_the_notice_and_the_operator_routes_stay_open(self, path: str) -> None:
        assert reachable_while_held(path)

    @pytest.mark.parametrize(
        "path",
        [
            "/api/users/me/status",
            "/api/patients",
            "/api/practice/hold/extra",
            "/api/admin/practices/p1/hold/release/x",
            "/api/admin/practices/p1/x/hold",
            "/api/admin/users",
        ],
    )
    def test_everything_else_is_refused(self, path: str) -> None:
        assert not reachable_while_held(path)


def _request(path: str, message: str | None) -> MagicMock:
    request = MagicMock()
    request.state = type("State", (), {})()
    request.url.path = path
    setattr(request.state, PRACTICE_HOLD_STATE, message)
    return request


class TestRefusal:
    def test_a_held_member_gets_403_with_the_message(self) -> None:
        response = _practice_hold_refusal(_request("/api/patients", FIRST))
        assert response is not None
        assert response.status_code == 403
        assert json.loads(bytes(response.body)) == {
            "error": {"code": PRACTICE_ON_HOLD, "message": FIRST, "details": {}}
        }

    def test_the_notice_read_is_not_refused(self) -> None:
        assert _practice_hold_refusal(_request(HOLD_STATUS_PATH, FIRST)) is None

    def test_a_practice_not_on_hold_is_not_refused(self) -> None:
        assert _practice_hold_refusal(_request("/api/patients", None)) is None


@pytest.fixture
def _clean_context_vars() -> Any:
    session_token = _request_session.set(None)
    schema_token = _current_tenant_schema.set(None)
    yield
    _request_session.reset(session_token)
    _current_tenant_schema.reset(schema_token)


@pytest.mark.usefixtures("_clean_context_vars")
class TestDispatch:
    """The prelude finds the hold; ``dispatch`` answers before the route runs."""

    @staticmethod
    def _dispatch(path: str, hold: PracticeHold | None) -> tuple[Any, list[str]]:
        reached: list[str] = []
        request = MagicMock()
        request.state = type("State", (), {})()
        request.url.path = path
        session = MagicMock(new=[], dirty=[], deleted=[])

        def _resolve(req: Any) -> tuple[str, str]:
            req.state.resolved_practice_id = "p1"
            return "practice_p1", "resolved"

        async def _call_next(req: Any) -> MagicMock:
            reached.append(req.url.path)
            return MagicMock(status_code=200)

        middleware = DatabaseSessionMiddleware(app=MagicMock())
        with (
            patch("app.db.middleware.get_session_factory", return_value=lambda: session),
            patch("app.db.middleware._verify_and_stash_clinician_identity"),
            patch("app.db.middleware._resolve_schema_from_request", _resolve),
            patch("app.db.middleware.set_tenant_schema"),
            patch("app.practice_hold.active_hold", return_value=hold) as lookup,
        ):
            response = asyncio.run(middleware.dispatch(request, _call_next))
        lookup.assert_called_once_with(session, "p1")
        return response, reached

    def test_a_held_practice_is_refused_before_the_route(self) -> None:
        response, reached = self._dispatch("/api/patients", _hold(_utc(2026, 12, 11, 20)))
        assert response.status_code == 403
        assert reached == []

    def test_the_notice_read_reaches_its_route(self) -> None:
        _response, reached = self._dispatch(HOLD_STATUS_PATH, _hold(_utc(2026, 12, 11, 20)))
        assert reached == [HOLD_STATUS_PATH]

    def test_a_practice_not_on_hold_reaches_its_route(self) -> None:
        response, reached = self._dispatch("/api/patients", None)
        assert response.status_code == 200
        assert reached == ["/api/patients"]
