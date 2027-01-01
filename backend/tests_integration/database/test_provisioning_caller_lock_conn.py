# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""``create_practice_schema`` taking its per-schema lock on the caller's connection.

A caller that already holds a connection for the length of a build passes it
as ``lock_conn``. The build must then hold no connection of its own for the
lock: on a pool of two, the caller's connection plus one for each step is all
there is.

Run: ``make test-integration``.
"""

from __future__ import annotations

import os
import uuid
from typing import TYPE_CHECKING

import pytest
from app.db import provisioning
from sqlalchemy import create_engine, text
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Connection, Engine


_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason=(
        "PostgreSQL not configured. Set DATABASE_URL and "
        "DATABASE_BACKEND=postgres; testcontainers should set both."
    ),
)

# A session-level advisory lock on one bigint key is listed in pg_locks with
# the key's high half in classid and its low half in objid, objsubid = 1.
_LOCK_HOLDERS_SQL = text(
    "SELECT pid FROM pg_locks "
    "WHERE locktype = 'advisory' AND granted AND objsubid = 1 "
    "AND objid::bigint = (hashtext(:s)::bigint & 4294967295) "
    "AND pid <> pg_backend_pid()"
)


@pytest.fixture
def schema(engine: Engine) -> Iterator[str]:
    name = f"practice_test_caller_lock_{uuid.uuid4().hex[:8]}"
    saved_hooks = list(provisioning._post_provision_hooks)
    yield name
    provisioning._post_provision_hooks[:] = saved_hooks
    with engine.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{name}" CASCADE'))
        conn.commit()


@pytest.fixture
def two_connection_engine(engine: Engine) -> Iterator[Engine]:
    """A pool that holds the caller's connection and one more, and waits 2 s for a third."""
    small = create_engine(engine.url, pool_size=2, max_overflow=0, pool_timeout=2)
    yield small
    small.dispose()


def _backend_pid(conn: Connection) -> int:
    return int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())


def test_lock_is_held_on_the_callers_connection_and_released(
    two_connection_engine: Engine, schema: str
) -> None:
    holders: list[list[int]] = []

    def record_holders(eng: Engine, schema_name: str) -> None:
        with eng.connect() as conn:
            holders.append(list(conn.execute(_LOCK_HOLDERS_SQL, {"s": schema_name}).scalars()))

    provisioning.register_post_provision_hook(record_holders)

    with two_connection_engine.connect() as caller:
        caller_pid = _backend_pid(caller)
        caller.commit()

        provisioning.create_practice_schema(two_connection_engine, schema, lock_conn=caller)

        assert holders == [[caller_pid]]
        assert provisioning._has_alembic_version(two_connection_engine, schema)
        # Released on the caller's connection, which is still the caller's to use.
        assert _backend_pid(caller) == caller_pid
        caller.commit()
        with two_connection_engine.connect() as probe:
            assert not probe.execute(_LOCK_HOLDERS_SQL, {"s": schema}).scalars().all()


def test_without_lock_conn_the_build_takes_a_lock_connection_of_its_own(
    two_connection_engine: Engine, schema: str
) -> None:
    """The control: the same pool and caller, with the lock on a third connection, times out."""
    with two_connection_engine.connect() as caller:
        caller.commit()
        with pytest.raises(PoolTimeoutError):
            provisioning.create_practice_schema(two_connection_engine, schema)
