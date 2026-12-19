# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""platform.practices.accept_verbal_ai_notes_consent: on for existing, off for new.

* an **existing** practice, in a database that predates the revision, is on
  after ``a3f8d1c6e297``, so nothing it does changes on upgrade — proven by
  building the schema at head, taking the column away and stamping the
  revision before it;
* a practice **created after** the upgrade is off, waiting for the signed form.

Requires ``DATABASE_URL`` + ``DATABASE_BACKEND=postgres`` and a role with
``CREATEDB``. Run: ``make test-integration``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import create_engine, text

from . import scratch_db

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_REVISION = "a3f8d1c6e297"
_BEFORE = "c7d2e9a4b153"


def _alembic(database_url: str, *args: str) -> None:
    """Run the platform chain in a subprocess; see ``test_platform_chain._alembic``."""
    env = {**os.environ, "DATABASE_URL": database_url, "DATABASE_BACKEND": "postgres"}
    result = subprocess.run(  # noqa: S603 (trusted: this interpreter, test-controlled args)
        [sys.executable, "-m", "alembic", "-n", "platform", *args],
        cwd=_BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        pytest.fail(
            f"alembic {' '.join(args)} failed.\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )


@pytest.fixture
def platform_db() -> Iterator[str]:
    """A throwaway database with the platform chain at head."""
    db = scratch_db.scratch_name("pablo_verbal_ai_notes")
    admin = create_engine(_db_url, isolation_level="AUTOCOMMIT")
    try:
        scratch_db.create(admin, db)
        url = scratch_db.swap_database(_db_url, db)
        _alembic(url, "upgrade", "head")
        yield url
    finally:
        scratch_db.drop(admin, db)
        admin.dispose()


def _insert_practice(engine: Engine, practice_id: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO platform.practices"
                " (id, name, schema_name, owner_email, product, status, is_active, created_at)"
                " VALUES (:id, 'A practice', :schema, 'owner@example.com',"
                "         'pablo', 'active', TRUE, :ts)"
            ),
            {"id": practice_id, "schema": f"practice_{practice_id}", "ts": datetime.now(UTC)},
        )


def _verbal(engine: Engine, practice_id: str) -> object:
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT accept_verbal_ai_notes_consent FROM platform.practices WHERE id = :id"),
            {"id": practice_id},
        ).scalar_one()


def test_existing_practices_are_on_and_new_ones_off_after_the_upgrade(platform_db: str) -> None:
    engine = create_engine(platform_db)
    try:
        with engine.begin() as conn:
            conn.execute(
                text("ALTER TABLE platform.practices DROP COLUMN accept_verbal_ai_notes_consent")
            )
        _alembic(platform_db, "stamp", _BEFORE)
        _insert_practice(engine, "existing1")

        _alembic(platform_db, "upgrade", _REVISION)
        _insert_practice(engine, "new1")

        assert _verbal(engine, "existing1") is True
        assert _verbal(engine, "new1") is False
    finally:
        engine.dispose()


def test_a_new_practice_at_head_is_off(platform_db: str) -> None:
    engine = create_engine(platform_db)
    try:
        _insert_practice(engine, "new1")
        assert _verbal(engine, "new1") is False
    finally:
        engine.dispose()
