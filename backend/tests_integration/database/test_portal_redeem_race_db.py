# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Texted-code redemptions that arrive together still count every guess and
mint at most one session.

The cap and the single use are checked on the challenge row the redeem read,
so they only hold if a second redeem cannot read that row until the first one
has committed what it wrote. Each caller here runs ``PortalAuthService`` on
its own connection and thread, committing on refusal and on success the way
the redeem route does. A barrier just after the read holds the first caller
until every caller has read too; when the read waits on a row lock, nobody
else can reach the barrier, it times out, and the callers run one at a time.

Run: ``make test-integration``.
"""

from __future__ import annotations

import contextlib
import os
import threading
import time
import uuid
from typing import TYPE_CHECKING

import pytest
from app.portal import tokens
from app.portal.db_store import DbPortalAuthStore, DbPortalSessionStore
from app.portal.delivery import FakeSmsGateway
from app.portal.errors import (
    InvalidStepUpError,
    InviteAlreadyRedeemedError,
    PortalAuthError,
    TooManyAttemptsError,
)
from app.portal.otp import hash_otp
from app.portal.service import PortalAuthConfig, PortalAuthService
from app.portal.store import InviteChallenge
from sqlalchemy import text
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from sqlalchemy.engine import Engine

_DB_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _DB_URL or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason=(
        "PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres "
        "or run via make test-integration."
    ),
)

_KEY = "redeem-race-signing-key-not-a-real-secret"
_PATIENT = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
_RIGHT = "123456"
_WRONG = "000000"
_CAP = PortalAuthConfig(signing_key=_KEY).max_otp_attempts
# Long enough that every unblocked caller reaches the barrier; short enough
# that the serialised runs, which always time out once, stay quick.
_BARRIER_TIMEOUT = 1.5


@pytest.fixture(scope="module")
def schema(engine: Engine) -> Iterator[str]:
    from app.db.provisioning import create_practice_schema

    with engine.connect() as conn:
        conn.execute(text("SET search_path = practice, platform, public"))
        conn.commit()
    name = f"practice_test_redeem_race_{uuid.uuid4().hex[:8]}"
    create_practice_schema(engine, name)
    with engine.begin() as conn:
        conn.execute(text(f"SET LOCAL search_path = {name}, platform, public"))
        conn.execute(text("ALTER TABLE patients NO FORCE ROW LEVEL SECURITY"))
        conn.execute(
            text(
                "INSERT INTO patients (id, first_name, last_name, first_name_lower, "
                "last_name_lower, status, session_count, created_at, updated_at) "
                "VALUES (CAST(:pid AS uuid), 'Test', 'Client', 'test', 'client', "
                "'active', 0, now(), now())"
            ),
            {"pid": _PATIENT},
        )
        conn.execute(text("ALTER TABLE patients FORCE ROW LEVEL SECURITY"))
    yield name
    with engine.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{name}" CASCADE'))
        conn.commit()


class _ReadThenWait(DbPortalAuthStore):
    """Holds each caller just after it has read the challenge."""

    def __init__(self, session: Session, *, tenant: str, barrier: threading.Barrier) -> None:
        super().__init__(session, tenant=tenant)
        self._barrier = barrier

    def get_challenge(self, jti: str) -> InviteChallenge | None:
        challenge = super().get_challenge(jti)
        with contextlib.suppress(threading.BrokenBarrierError):
            self._barrier.wait()
        return challenge


def _invitation(engine: Engine, schema: str, *, attempts: int) -> str:
    """A live invitation with ``_RIGHT`` texted and *attempts* already spent."""
    jti = uuid.uuid4().hex
    now = int(time.time())
    with Session(engine) as session:
        session.execute(text(f"SET search_path = {schema}, platform, public"))
        DbPortalAuthStore(session, tenant=schema).put_challenge(
            InviteChallenge(
                jti=jti,
                patient_id=_PATIENT,
                tenant=schema,
                otp_hash=hash_otp(_RIGHT, pepper=_KEY),
                expires_at=now + 900,
                code_expires_at=now + 600,
                attempts=attempts,
            )
        )
        session.commit()
    return tokens.mint_invite_token(
        signing_key=_KEY,
        claims=tokens.InviteClaims(jti=jti, patient_id=_PATIENT, tenant=schema, purpose="intake"),
        lifetime=tokens.TokenLifetime(issued_at=now, ttl_seconds=900),
    )


def _race(
    engine: Engine, schema: str, calls: list[Callable[[PortalAuthService], object]]
) -> list[object]:
    """Run each call on its own connection at once; return what each produced
    (a session, or the refusal it raised), in call order."""
    barrier = threading.Barrier(len(calls), timeout=_BARRIER_TIMEOUT)
    outcomes: list[object] = [None] * len(calls)

    def run(i: int) -> None:
        with Session(engine) as session:
            session.execute(text(f"SET search_path = {schema}, platform, public"))
            service = PortalAuthService(
                config=PortalAuthConfig(signing_key=_KEY),
                store=_ReadThenWait(session, tenant=schema, barrier=barrier),
                sessions=DbPortalSessionStore(session),
                sms=FakeSmsGateway(),
                now=lambda: int(time.time()),
            )
            try:
                outcomes[i] = calls[i](service)
            except PortalAuthError as refused:
                outcomes[i] = refused
            session.commit()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(calls))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads)
    return outcomes


def _row(engine: Engine, schema: str, token: str) -> tuple[int, bool, int]:
    """(attempts, consumed, sessions minted for the patient) after the race."""
    jti = tokens.verify_invite_token(signing_key=_KEY, token=token).jti
    with engine.connect() as conn:
        conn.execute(text(f"SET search_path = {schema}, platform, public"))
        attempts, consumed = conn.execute(
            text("SELECT attempts, consumed FROM companion_auth_challenges WHERE jti = :j"),
            {"j": jti},
        ).one()
        minted = conn.execute(
            text("SELECT count(*) FROM companion_sessions WHERE patient_id = CAST(:p AS uuid)"),
            {"p": _PATIENT},
        ).scalar_one()
    return int(attempts), bool(consumed), int(minted)


def _sessions_before(engine: Engine, schema: str) -> int:
    with engine.connect() as conn:
        conn.execute(text(f"SET search_path = {schema}, platform, public"))
        return int(
            conn.execute(
                text("SELECT count(*) FROM companion_sessions WHERE patient_id = CAST(:p AS uuid)"),
                {"p": _PATIENT},
            ).scalar_one()
        )


def _redeem(token: str, otp: str) -> Callable[[PortalAuthService], object]:
    return lambda service: service.redeem(token=token, otp=otp)


def test_concurrent_wrong_codes_get_no_more_guesses_than_the_cap(
    engine: Engine, schema: str
) -> None:
    spent = _CAP - 3
    token = _invitation(engine, schema, attempts=spent)

    outcomes = _race(engine, schema, [_redeem(token, _WRONG)] * 6)

    attempts, _consumed, _minted = _row(engine, schema, token)
    assert attempts == _CAP
    # Exactly the guesses left were checked; the rest were refused unchecked.
    assert sum(isinstance(o, InvalidStepUpError) for o in outcomes) == _CAP - spent
    assert sum(isinstance(o, TooManyAttemptsError) for o in outcomes) == 6 - (_CAP - spent)


def test_two_right_codes_at_once_mint_one_session(engine: Engine, schema: str) -> None:
    token = _invitation(engine, schema, attempts=0)
    before = _sessions_before(engine, schema)

    outcomes = _race(engine, schema, [_redeem(token, _RIGHT)] * 2)

    _attempts, consumed, minted = _row(engine, schema, token)
    assert consumed is True
    assert minted - before == 1
    assert sum(isinstance(o, InviteAlreadyRedeemedError) for o in outcomes) == 1


def test_a_right_code_racing_a_wrong_one_on_the_last_guess(engine: Engine, schema: str) -> None:
    """One of them is the last guess. Run one at a time, either the right code
    signs in and the wrong one meets a spent invitation, or the wrong one uses
    up the cap and the right one is refused. Never both a session and a sixth
    guess."""
    token = _invitation(engine, schema, attempts=_CAP - 1)
    before = _sessions_before(engine, schema)

    _race(engine, schema, [_redeem(token, _RIGHT), _redeem(token, _WRONG)])

    attempts, consumed, minted = _row(engine, schema, token)
    assert (attempts, consumed, minted - before) in {
        (_CAP - 1, True, 1),
        (_CAP, False, 0),
    }


def test_a_resend_in_the_middle_of_wrong_codes_buys_no_guesses(engine: Engine, schema: str) -> None:
    token = _invitation(engine, schema, attempts=_CAP - 2)

    def resend(service: PortalAuthService) -> None:
        service.request_code(token=token, phone_for=lambda _patient: "+15555550123")

    _race(engine, schema, [_redeem(token, _WRONG), resend, _redeem(token, _WRONG), resend])

    attempts, _consumed, _minted = _row(engine, schema, token)
    assert attempts == _CAP
