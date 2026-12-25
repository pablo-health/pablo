# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Idle sign-out without Redis, against real PostgreSQL (``platform.idle_sessions``).

The Redis state machine is unit-tested in ``tests/test_idle_session.py``;
this proves the database store gives the same answers.
"""

from __future__ import annotations

import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import pytest
from app.auth import idle_session
from app.auth.idle_session import SessionPeek, check_and_touch, peek
from app.db import create_standalone_session
from app.db.idle_session_models import IdleSessionRow
from fastapi import HTTPException
from sqlalchemy import delete, select

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

pytestmark = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL") or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_IDLE = 900
_T0 = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)


class _Clock:
    def __init__(self) -> None:
        self.now = _T0

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> Iterator[_Clock]:
    fake = _Clock()
    settings = MagicMock()
    settings.is_development = False
    settings.idle_timeout_seconds = _IDLE
    settings.idle_session_fail_open = False
    settings.session_absolute_lifetime_seconds = 0
    with (
        patch.object(idle_session, "get_redis_client", return_value=None),
        patch.object(idle_session, "get_settings", return_value=settings),
        patch.object(idle_session, "utc_now", side_effect=lambda: fake.now),
    ):
        yield fake


@pytest.fixture
def token() -> Iterator[dict[str, Any]]:
    claims = {"uid": f"idle-{uuid.uuid4().hex}", "auth_time": int(time.time())}
    yield claims
    session = create_standalone_session()
    try:
        session.execute(delete(IdleSessionRow).where(IdleSessionRow.session_hash == _hash(claims)))
        session.commit()
    finally:
        session.close()


def _hash(claims: dict[str, Any]) -> str:
    return idle_session._session_hash(claims["uid"], claims["auth_time"])


def _row(claims: dict[str, Any]) -> IdleSessionRow | None:
    session = create_standalone_session()
    try:
        return session.scalars(
            select(IdleSessionRow).where(IdleSessionRow.session_hash == _hash(claims))
        ).one_or_none()
    finally:
        session.close()


def _assert_code(exc: pytest.ExceptionInfo[HTTPException], status: int, code: str) -> None:
    assert exc.value.status_code == status
    assert exc.value.detail["error"]["code"] == code  # type: ignore[index]


def test_first_request_seeds_a_row_keyed_by_hash(clock: _Clock, token: dict[str, Any]) -> None:
    check_and_touch(token)
    row = _row(token)
    assert row is not None
    assert row.last_active_at == _T0
    assert row.revoked_at is None
    assert token["uid"] not in row.session_hash


def test_session_idle_past_the_timeout_gets_idle_timeout(
    clock: _Clock, token: dict[str, Any]
) -> None:
    check_and_touch(token)
    clock.advance(_IDLE)
    with pytest.raises(HTTPException) as exc:
        check_and_touch(token)
    _assert_code(exc, 401, "IDLE_TIMEOUT")
    row = _row(token)
    assert row is not None
    assert row.revoked_at == _T0 + timedelta(seconds=_IDLE)


def test_an_idled_out_session_stays_out(clock: _Clock, token: dict[str, Any]) -> None:
    check_and_touch(token)
    clock.advance(_IDLE + 1)
    with pytest.raises(HTTPException):
        check_and_touch(token)
    # A refreshed token keeps auth_time: same row, still refused, never re-seeded.
    clock.advance(1)
    with pytest.raises(HTTPException) as exc:
        check_and_touch({**token, "iat": int(time.time()) + 3600})
    _assert_code(exc, 401, "IDLE_TIMEOUT")
    assert peek(token) == SessionPeek(enforced=True, active=False, seconds_remaining=0)


def test_activity_keeps_the_session_alive(clock: _Clock, token: dict[str, Any]) -> None:
    check_and_touch(token)
    for _ in range(4):
        clock.advance(_IDLE - 60)
        check_and_touch(token)
    row = _row(token)
    assert row is not None
    assert row.last_active_at == clock.now


def test_heartbeat_is_written_at_most_once_a_minute(clock: _Clock, token: dict[str, Any]) -> None:
    check_and_touch(token)
    clock.advance(30)
    check_and_touch(token)
    row = _row(token)
    assert row is not None
    assert row.last_active_at == _T0
    clock.advance(30)
    check_and_touch(token)
    row = _row(token)
    assert row is not None
    assert row.last_active_at == _T0 + timedelta(seconds=60)


def test_background_request_does_not_extend_the_window(
    clock: _Clock, token: dict[str, Any]
) -> None:
    check_and_touch(token)
    clock.advance(_IDLE - 60)
    check_and_touch(token, refresh=False)
    clock.advance(60)
    with pytest.raises(HTTPException) as exc:
        check_and_touch(token, refresh=False)
    _assert_code(exc, 401, "IDLE_TIMEOUT")


def test_peek_reports_time_left_and_writes_nothing(clock: _Clock, token: dict[str, Any]) -> None:
    assert peek(token) == SessionPeek(enforced=True, active=True, seconds_remaining=_IDLE)
    assert _row(token) is None
    check_and_touch(token)
    clock.advance(300)
    assert peek(token) == SessionPeek(enforced=True, active=True, seconds_remaining=_IDLE - 300)
    row = _row(token)
    assert row is not None
    assert row.last_active_at == _T0


def test_a_failed_write_allows_the_request(clock: _Clock, token: dict[str, Any]) -> None:
    def failing_commit() -> Session:
        session = create_standalone_session()
        session.commit = MagicMock(side_effect=RuntimeError("write refused"))  # type: ignore[method-assign]
        return session

    with patch.object(idle_session, "create_standalone_session", failing_commit):
        check_and_touch(token)  # no raise
    assert _row(token) is None


def test_a_failed_read_fails_closed(clock: _Clock, token: dict[str, Any]) -> None:
    def failing_read() -> Session:
        session = create_standalone_session()
        session.execute = MagicMock(side_effect=RuntimeError("read timed out"))  # type: ignore[method-assign]
        return session

    with (
        patch.object(idle_session, "create_standalone_session", failing_read),
        pytest.raises(HTTPException) as exc,
    ):
        check_and_touch(token)
    _assert_code(exc, 503, "IDLE_CHECK_UNAVAILABLE")


def test_a_new_sign_in_purges_expired_rows(clock: _Clock, token: dict[str, Any]) -> None:
    stale = {"uid": f"idle-{uuid.uuid4().hex}", "auth_time": token["auth_time"]}
    check_and_touch(stale)
    clock.advance(32 * 24 * 60 * 60)
    check_and_touch(token)
    assert _row(stale) is None
    assert _row(token) is not None
