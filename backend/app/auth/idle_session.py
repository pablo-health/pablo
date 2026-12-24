# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Server-enforced idle session timeout (HIPAA §164.312(a)(2)(iii)).

Firebase refresh tokens last ~30 days, so a Safari tab restored from
bfcache or a fresh app launch silently re-authenticates the user
against PHI long after they've stopped touching the device. The
frontend `IdleTimeout` component handles the warning dialog and
proactive logout for active tabs, but it can be bypassed (suspended
JS, tampered client, replayed token). This module is the backend
safety net that rejects any request whose session has gone idle for
longer than ``settings.idle_timeout_seconds``.

Design: two Redis keys per (uid, auth_time):

  idle:session:{uid}:{auth_time}    long-TTL marker — "we've seen this sign-in"
  idle:activity:{uid}:{auth_time}   short-TTL heartbeat — refreshed on each request
                                    except background ones (see below)

The pair lets us disambiguate the three "missing key" cases that a
single-key design conflates:

  marker present, activity present  → active session; refresh activity.
  marker present, activity missing  → activity TTL expired → idle timeout.
                                       Delete marker, set revoked tombstone;
                                       reject 401 IDLE_TIMEOUT.
  marker missing                    → first request after sign-in (or Redis
                                       flush). Create both; allow. A flush
                                       silently resets every active session's
                                       idle window — accepted tradeoff vs.
                                       false-positive lockouts.

A third key, idle:revoked:{uid}:{auth_time}, tombstones a timed-out
session. Without it, "marker missing" can't distinguish a fresh sign-in
from a session burned minutes ago — a refresh-token swap reuses the same
auth_time, so the next request would revive the session via the
"create both, allow" branch. The tombstone makes idle-out terminal for
that auth_time; only a real re-auth (new auth_time) recovers.

Background requests: a request that carries ``X-Pablo-Background: 1`` was
started by a timer (a poll), not by the person at the keyboard. It is
checked like any other — rejected once the session has idled out — but it
does not refresh the heartbeat. Without that distinction a visible tab that
polls every minute would never idle out, which is the unattended screen this
control exists for. Requests without the header refresh as before, so API
clients that never send it behave exactly as they always have.

Without Redis the same state lives in ``platform.idle_sessions``, one row
per sign-in: ``last_active_at`` is the heartbeat and ``revoked_at`` the
tombstone. The heartbeat is written at most once a minute, so a session
can idle out up to that much early, never late.

Absolute lifetime: a sign-in older than
``settings.session_absolute_lifetime_seconds`` (from ``auth_time``, which a
token refresh keeps) gets 401 SESSION_EXPIRED however active it is.

The pure function ``check_and_touch`` is wired in via
``auth.service.enforce_idle_session`` (FastAPI Depends wrapper) — kept
separate to avoid a circular import between service.py and this module.
"""

import hashlib
import logging
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from fastapi import HTTPException, Request, status
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..db import create_standalone_session
from ..db.idle_session_models import IdleSessionRow
from ..redis_client import get_redis_client
from ..settings import get_settings
from ..utcnow import utc_now

logger = logging.getLogger(__name__)

# Marker TTL matches Firebase's refresh-token lifetime so stale markers
# for abandoned sessions self-expire instead of accumulating forever.
_SESSION_MARKER_TTL_SECONDS = 31 * 24 * 60 * 60

BACKGROUND_REQUEST_HEADER = "X-Pablo-Background"

# A token minted on a host whose clock runs ahead must not read as expired.
_CLOCK_SKEW_LEEWAY_SECONDS = 60
# Longest the database heartbeat goes unwritten while a session is active.
_HEARTBEAT_WRITE_INTERVAL_SECONDS = 60
# Expired rows a new sign-in's first request deletes, to keep the table small.
_PURGE_BATCH = 100


def is_background_request(request: Request) -> bool:
    """True when the client marked this request as timer-driven."""
    return request.headers.get(BACKGROUND_REQUEST_HEADER) == "1"


def _session_marker_key(uid: str, auth_time: int) -> str:
    return f"idle:session:{uid}:{auth_time}"


def _activity_key(uid: str, auth_time: int) -> str:
    return f"idle:activity:{uid}:{auth_time}"


def _revoked_key(uid: str, auth_time: int) -> str:
    return f"idle:revoked:{uid}:{auth_time}"


def _idle_timeout_exc() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={
            "error": {
                "code": "IDLE_TIMEOUT",
                "message": "Session expired due to inactivity. Please sign in again.",
                "details": {},
            }
        },
    )


def _session_expired_exc() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={
            "error": {
                "code": "SESSION_EXPIRED",
                "message": "Session reached its time limit. Please sign in again.",
                "details": {},
            }
        },
    )


def _enforce_absolute_lifetime(auth_time: int, lifetime_seconds: int) -> None:
    """Raise 401 SESSION_EXPIRED when the sign-in is older than the lifetime (0 = off)."""
    if lifetime_seconds <= 0:
        return
    if time.time() - auth_time > lifetime_seconds + _CLOCK_SKEW_LEEWAY_SECONDS:
        raise _session_expired_exc()


@dataclass(frozen=True)
class SessionPeek:
    """Result of a read-only liveness check for one session.

    ``enforced`` is False when the idle control is off (dev mode) — the
    client falls back to its local activity clock.
    ``seconds_remaining`` is None when unknown (enforcement off).
    """

    enforced: bool
    active: bool
    seconds_remaining: int | None


def _session_identifiers(decoded_token: dict[str, Any]) -> tuple[str, int]:
    """Extract (subject, auth_time) or raise 401 INVALID_TOKEN.

    Subject is the provider's stable user id: Firebase puts it in `uid`,
    OIDC issuers (e.g. Keycloak) in `sub`. `auth_time` anchors the marker
    to one authentication event and is stable across token refreshes, so
    the idle clock survives refresh — we keep requiring it as the freshness
    anchor. Firebase always carries it; OIDC interactive (auth-code) flows
    do too. A token missing either fails closed.
    """
    subject = decoded_token.get("uid") or decoded_token.get("sub")
    auth_time = decoded_token.get("auth_time")
    if not subject or not isinstance(auth_time, int):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "error": {
                    "code": "INVALID_TOKEN",
                    "message": "Token missing session identifiers",
                    "details": {},
                }
            },
        )
    return str(subject), auth_time


def session_log_key(decoded_token: dict[str, Any]) -> str | None:
    """A short opaque id for one sign-in, for grouping log lines.

    The same (subject, auth_time) pair the idle markers are keyed on, hashed
    so neither the provider's user id nor the sign-in time reaches a log.
    Stable across token refreshes; a new sign-in gets a new one. ``None``
    when the token lacks either part — this never refuses anything.
    """
    try:
        subject, auth_time = _session_identifiers(decoded_token)
    except HTTPException:
        return None
    return _session_hash(subject, auth_time)[:16]


def check_and_touch(decoded_token: dict[str, Any], *, refresh: bool = True) -> None:
    """Enforce the absolute lifetime and the idle window for this token's session.

    Raises HTTPException 401 SESSION_EXPIRED past the lifetime, 401
    IDLE_TIMEOUT once the heartbeat has run out. Returns silently in dev mode.

    ``refresh=False`` is for background requests: the session is checked
    and a first request still seeds the state, but an existing heartbeat is
    left to run down rather than extended.
    """
    settings = get_settings()
    if settings.is_development:
        return

    subject, auth_time = _session_identifiers(decoded_token)
    _enforce_absolute_lifetime(auth_time, settings.session_absolute_lifetime_seconds)
    idle_ttl = settings.idle_timeout_seconds

    try:
        redis = get_redis_client()
        if redis is None:
            _db_check_and_touch(_session_hash(subject, auth_time), idle_ttl, refresh=refresh)
        else:
            _redis_check_and_touch(redis, subject, auth_time, idle_ttl, refresh=refresh)
    except HTTPException:
        raise
    except Exception as exc:
        # A store error must not silently disable the HIPAA auto-logoff
        # control. Default (fail closed): reject with 503 so the caller
        # retries once the store recovers — without falsely burning the
        # session as an idle timeout. Self-hosters who prefer availability
        # over strict enforcement can opt into allow-through via
        # IDLE_SESSION_FAIL_OPEN=true.
        if settings.idle_session_fail_open:
            logger.error(
                "Idle session check failed; allowing request (IDLE_SESSION_FAIL_OPEN=true): %s",
                exc,
            )
            return
        logger.error("Idle session check failed; failing closed (503): %s", exc)
        raise _check_unavailable_exc() from exc


def _check_unavailable_exc() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={
            "error": {
                "code": "IDLE_CHECK_UNAVAILABLE",
                "message": "Session service temporarily unavailable. Please retry.",
                "details": {},
            }
        },
    )


def _redis_check_and_touch(
    redis: Any, subject: str, auth_time: int, idle_ttl: int, *, refresh: bool
) -> None:
    marker_key = _session_marker_key(subject, auth_time)
    activity_key = _activity_key(subject, auth_time)
    revoked_key = _revoked_key(subject, auth_time)

    if redis.exists(revoked_key):
        # Already timed out; a refresh-token swap must not re-arm it.
        logger.info("Rejected revoked idle session: subject=%s auth_time=%s", subject, auth_time)
        raise _idle_timeout_exc()

    if not redis.exists(marker_key):
        pipe = redis.pipeline()
        pipe.set(marker_key, "1", ex=_SESSION_MARKER_TTL_SECONDS)
        pipe.set(activity_key, "1", ex=idle_ttl)
        pipe.execute()
        return

    if redis.exists(activity_key):
        if refresh:
            redis.set(activity_key, "1", ex=idle_ttl)
        return

    # Marker present, activity absent → idle TTL elapsed. Burn the
    # marker and tombstone this auth_time atomically.
    pipe = redis.pipeline()
    pipe.delete(marker_key)
    pipe.set(revoked_key, "1", ex=_SESSION_MARKER_TTL_SECONDS)
    pipe.execute()
    logger.info("Idle session timeout: subject=%s auth_time=%s", subject, auth_time)
    raise _idle_timeout_exc()


def _session_hash(subject: str, auth_time: int) -> str:
    return hashlib.sha256(f"{subject}:{auth_time}".encode()).hexdigest()


def _db_check_and_touch(session_hash: str, idle_ttl: int, *, refresh: bool) -> None:
    """The Redis state machine over one ``platform.idle_sessions`` row.

    A read error propagates (the caller fails closed); a write error is
    logged and the request allowed, except that an idle-out still refuses.
    """
    now = utc_now()
    key = IdleSessionRow.session_hash == session_hash
    session = create_standalone_session()
    try:
        row = session.execute(
            select(IdleSessionRow.last_active_at, IdleSessionRow.revoked_at).where(key)
        ).one_or_none()
        if row is None:
            seed = insert(IdleSessionRow).values(
                session_hash=session_hash,
                last_active_at=now,
                expires_at=now + timedelta(seconds=_SESSION_MARKER_TTL_SECONDS),
            )
            purge = delete(IdleSessionRow).where(
                IdleSessionRow.session_hash.in_(
                    select(IdleSessionRow.session_hash)
                    .where(IdleSessionRow.expires_at < now)
                    .limit(_PURGE_BATCH)
                )
            )
            _write_or_log(session, seed.on_conflict_do_nothing(), purge)
            return
        if row.revoked_at is not None:
            raise _idle_timeout_exc()
        idle_for = now - row.last_active_at
        if idle_for >= timedelta(seconds=idle_ttl):
            _write_or_log(session, update(IdleSessionRow).where(key).values(revoked_at=now))
            logger.info("Idle session timeout: session=%s", session_hash[:16])
            raise _idle_timeout_exc()
        heartbeat_every = min(_HEARTBEAT_WRITE_INTERVAL_SECONDS, idle_ttl // 10)
        if refresh and idle_for >= timedelta(seconds=heartbeat_every):
            touch = update(IdleSessionRow).where(key, IdleSessionRow.revoked_at.is_(None))
            _write_or_log(session, touch.values(last_active_at=now))
    finally:
        session.close()


def _write_or_log(session: Session, *statements: Any) -> None:
    try:
        for statement in statements:
            session.execute(statement)
        session.commit()
    except Exception:
        session.rollback()
        logger.warning("Idle session write failed; allowing request", exc_info=True)


def _peek_remaining_seconds(redis: Any, subject: str, auth_time: int, idle_ttl: int) -> int:
    """Seconds left in the idle window for this session; 0 when dead."""
    if redis.exists(_revoked_key(subject, auth_time)):
        return 0

    ttl = redis.ttl(_activity_key(subject, auth_time))
    if ttl > 0:
        return int(ttl)

    if redis.exists(_session_marker_key(subject, auth_time)):
        # Marker present, activity expired → idle window has elapsed.
        return 0

    # No keys at all: a session that hasn't made its first enforced
    # request yet (or Redis was flushed). check_and_touch will seed
    # the keys and allow it, so report the full window.
    return idle_ttl


def _db_peek_remaining_seconds(session_hash: str, idle_ttl: int) -> int:
    """``_peek_remaining_seconds`` over the ``platform.idle_sessions`` row."""
    session = create_standalone_session()
    try:
        row = session.execute(
            select(IdleSessionRow.last_active_at, IdleSessionRow.revoked_at).where(
                IdleSessionRow.session_hash == session_hash
            )
        ).one_or_none()
    finally:
        session.close()
    if row is None:
        return idle_ttl
    if row.revoked_at is not None:
        return 0
    idle_for = int((utc_now() - row.last_active_at).total_seconds())
    return max(0, idle_ttl - idle_for)


def peek(decoded_token: dict[str, Any]) -> SessionPeek:
    """Read-only liveness check: report the session's idle state WITHOUT
    refreshing the activity heartbeat.

    This is what lets the frontend ask "is this session still alive?"
    (on dashboard entry, tab restore, and on a poll) without the act of
    asking keeping every open tab's session alive forever. Pure read:
    nothing is created, refreshed, or tombstoned — an idle-elapsed
    session reported here as inactive is burned by ``check_and_touch``
    on its next real request.

    ``seconds_remaining`` is the time left before the session idles out
    absent further requests. A session past its absolute lifetime gets
    401 SESSION_EXPIRED here too, so the client signs in again.
    """
    settings = get_settings()
    if settings.is_development:
        return SessionPeek(enforced=False, active=True, seconds_remaining=None)

    subject, auth_time = _session_identifiers(decoded_token)
    _enforce_absolute_lifetime(auth_time, settings.session_absolute_lifetime_seconds)
    idle_ttl = settings.idle_timeout_seconds

    try:
        redis = get_redis_client()
        if redis is None:
            remaining = _db_peek_remaining_seconds(_session_hash(subject, auth_time), idle_ttl)
        else:
            remaining = _peek_remaining_seconds(redis, subject, auth_time, idle_ttl)
        return SessionPeek(enforced=True, active=remaining > 0, seconds_remaining=remaining)
    except Exception as exc:
        # Mirror check_and_touch's error posture, without inventing a new
        # failure mode for a read-only endpoint: fail open reports
        # unenforced (client falls back to its local clock), fail closed
        # surfaces the same 503 as the enforcing path.
        if settings.idle_session_fail_open:
            logger.error("Idle session peek failed; reporting unenforced: %s", exc)
            return SessionPeek(enforced=False, active=True, seconds_remaining=None)
        logger.error("Idle session peek failed; failing closed (503): %s", exc)
        raise _check_unavailable_exc() from exc
