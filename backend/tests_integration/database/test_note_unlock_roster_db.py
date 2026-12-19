# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who owns the practice, and who has left it, as the unlock rule reads them.

Over the real registry, because "left" is three facts in three tables: the
account's membership, the practice it names, and the account's status.

Requires ``DATABASE_URL`` + ``DATABASE_BACKEND=postgres``. Run:
``make test-integration``.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests_integration.database.test_practice_owner_db import (  # noqa: F401 — fixture
    pytestmark,
    registry,
)

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

    from tests_integration.database.test_practice_owner_db import _Registry


def _join(engine: Engine, user_id: str, practice_id: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO platform.practice_members (user_id, practice_id, joined_at,"
                " joined_via) VALUES (CAST(:u AS uuid), :p, now(), 'invite')"
            ),
            {"u": user_id, "p": practice_id},
        )


def _set(engine: Engine, sql: str, **params: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(sql), params)


@pytest.fixture
def practice(engine: Engine, registry: _Registry) -> tuple[str, str]:  # noqa: F811
    """A practice with a recorded owner. Returns ``(practice_id, owner_id)``."""
    owner_id, owner_email = registry.account("owner")
    practice_id = registry.practice("unlock", owner_email)
    _set(
        engine,
        "UPDATE platform.practices SET owner_user_id = CAST(:o AS uuid) WHERE id = :p",
        o=owner_id,
        p=practice_id,
    )
    _join(engine, owner_id, practice_id)
    return practice_id, owner_id


def test_the_owner_is_the_recorded_owner(engine: Engine, practice: tuple[str, str]) -> None:
    from app.services.note_unlock import SessionPracticeRoster

    practice_id, owner_id = practice
    with Session(engine) as session:
        assert SessionPracticeRoster(session, practice_id).owner_id() == owner_id
        assert SessionPracticeRoster(session, None).owner_id() is None
        assert SessionPracticeRoster(session, "no-such-practice").owner_id() is None


def test_a_member_has_not_left(
    engine: Engine,
    registry: _Registry,  # noqa: F811
    practice: tuple[str, str],
) -> None:
    from app.services.note_unlock import SessionPracticeRoster

    practice_id, _ = practice
    signer, _ = registry.account("signer")
    _join(engine, signer, practice_id)
    with Session(engine) as session:
        assert SessionPracticeRoster(session, practice_id).has_left(signer) is False


@pytest.mark.parametrize("how", ["no_membership", "other_practice", "disabled"])
def test_a_signer_has_left(
    engine: Engine,
    registry: _Registry,  # noqa: F811
    practice: tuple[str, str],
    how: str,
) -> None:
    from app.services.note_unlock import SessionPracticeRoster

    practice_id, _ = practice
    signer, signer_email = registry.account("signer")
    if how == "other_practice":
        _join(engine, signer, registry.practice("elsewhere", signer_email))
    if how == "disabled":
        _join(engine, signer, practice_id)
        _set(
            engine,
            "UPDATE platform.users SET status = 'disabled' WHERE id = CAST(:u AS uuid)",
            u=signer,
        )
    with Session(engine) as session:
        assert SessionPracticeRoster(session, practice_id).has_left(signer) is True


@pytest.mark.parametrize("signer", [str(uuid.uuid4()), "not-an-account-id"])
def test_a_signer_with_no_account_has_left(
    engine: Engine, practice: tuple[str, str], signer: str
) -> None:
    from app.services.note_unlock import SessionPracticeRoster

    practice_id, _ = practice
    with Session(engine) as session:
        assert SessionPracticeRoster(session, practice_id).has_left(signer) is True
