# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The absolute session lifetime: a sign-in ends after a set time, however active.

Counted from ``auth_time``, which an identity provider keeps on a token
refresh (Firebase and OIDC both carry the original sign-in time forward), so a
refreshed token, with a new ``iat`` and ``exp``, cannot extend it.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import pytest
from app.auth import idle_session
from app.auth.idle_session import SessionPeek, check_and_touch, peek
from fastapi import HTTPException

if TYPE_CHECKING:
    from collections.abc import Iterator

_LIFETIME = 12 * 60 * 60
_NOW = 1_800_000_000.0


def _token(signed_in_ago: int, **extra: Any) -> dict[str, Any]:
    return {"uid": "user-1", "auth_time": int(_NOW) - signed_in_ago, **extra}


def _settings(lifetime: int = _LIFETIME) -> MagicMock:
    settings = MagicMock()
    settings.is_development = False
    settings.idle_timeout_seconds = 900
    settings.idle_session_fail_open = False
    settings.session_absolute_lifetime_seconds = lifetime
    return settings


@pytest.fixture(params=["redis", "database"])
def store(request: pytest.FixtureRequest) -> Iterator[MagicMock]:
    """Both stores, each answering "active" so only the lifetime can refuse."""
    redis = MagicMock()
    redis.exists.side_effect = lambda key: 0 if key.startswith("idle:revoked") else 1
    redis.ttl.return_value = 600
    with (
        patch.object(time, "time", return_value=_NOW),
        patch.object(
            idle_session,
            "get_redis_client",
            return_value=redis if request.param == "redis" else None,
        ),
        patch.object(idle_session, "_db_check_and_touch") as db_check,
        patch.object(idle_session, "_db_peek_remaining_seconds", return_value=600),
    ):
        yield db_check


def _assert_session_expired(exc: pytest.ExceptionInfo[HTTPException]) -> None:
    assert exc.value.status_code == 401
    assert exc.value.detail["error"]["code"] == "SESSION_EXPIRED"  # type: ignore[index]


def test_a_sign_in_inside_its_lifetime_is_allowed(store: MagicMock) -> None:
    with patch.object(idle_session, "get_settings", return_value=_settings()):
        check_and_touch(_token(_LIFETIME - 60))
        assert peek(_token(_LIFETIME - 60)).active


def test_a_sign_in_past_its_lifetime_gets_session_expired(store: MagicMock) -> None:
    with (
        patch.object(idle_session, "get_settings", return_value=_settings()),
        pytest.raises(HTTPException) as exc,
    ):
        check_and_touch(_token(_LIFETIME + 61))
    _assert_session_expired(exc)
    store.assert_not_called()


def test_a_refreshed_token_does_not_extend_the_lifetime(store: MagicMock) -> None:
    refreshed = _token(_LIFETIME + 61, iat=int(_NOW) - 5, exp=int(_NOW) + 3595)
    with (
        patch.object(idle_session, "get_settings", return_value=_settings()),
        pytest.raises(HTTPException) as exc,
    ):
        check_and_touch(refreshed)
    _assert_session_expired(exc)


def test_peek_past_the_lifetime_gets_session_expired(store: MagicMock) -> None:
    with (
        patch.object(idle_session, "get_settings", return_value=_settings()),
        pytest.raises(HTTPException) as exc,
    ):
        peek(_token(_LIFETIME + 61))
    _assert_session_expired(exc)


def test_a_minute_of_clock_skew_is_allowed(store: MagicMock) -> None:
    with patch.object(idle_session, "get_settings", return_value=_settings()):
        check_and_touch(_token(_LIFETIME + 59))


def test_zero_turns_the_lifetime_off(store: MagicMock) -> None:
    with patch.object(idle_session, "get_settings", return_value=_settings(lifetime=0)):
        check_and_touch(_token(30 * 24 * 60 * 60))
        assert peek(_token(30 * 24 * 60 * 60)) == SessionPeek(
            enforced=True, active=True, seconds_remaining=600
        )


def test_dev_mode_skips_the_lifetime() -> None:
    settings = _settings()
    settings.is_development = True
    with (
        patch.object(time, "time", return_value=_NOW),
        patch.object(idle_session, "get_settings", return_value=settings),
    ):
        check_and_touch(_token(_LIFETIME * 2))
