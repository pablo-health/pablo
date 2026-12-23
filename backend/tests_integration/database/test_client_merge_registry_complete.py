# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Every client-keyed column in a practice schema is moved by a merge or said to stay.

A column the registry missed would leave rows on the archived record after a
merge: a split chart. Read from a freshly provisioned schema, so a new table
fails here the day it is added.
"""

from __future__ import annotations

import os
import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Connection, Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_CLIENT_COLUMNS = text(
    """
    SELECT c.table_name, c.column_name
    FROM information_schema.columns c
    WHERE c.table_schema = :schema
      AND (c.column_name = 'patient_id' OR c.column_name LIKE '%\\_patient\\_id')
    UNION
    SELECT rel.relname, att.attname
    FROM pg_constraint con
    JOIN pg_class rel ON rel.oid = con.conrelid
    JOIN pg_namespace ns ON ns.oid = rel.relnamespace
    JOIN pg_class ref ON ref.oid = con.confrelid
    JOIN unnest(con.conkey) AS k(attnum) ON true
    JOIN pg_attribute att ON att.attrelid = rel.oid AND att.attnum = k.attnum
    WHERE con.contype = 'f' AND ns.nspname = :schema
      AND ref.relname = 'patients' AND ref.relnamespace = ns.oid
    """
)


@pytest.fixture
def schema(engine: Engine) -> Iterator[str]:
    from app.db.provisioning import create_practice_schema

    name = f"practice_test_merge_reg_{uuid.uuid4().hex[:8]}"
    create_practice_schema(engine, name)
    yield name
    with engine.begin() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{name}" CASCADE'))


def _unaccounted(conn: Connection, schema: str) -> set[tuple[str, str]]:
    from app.patients.merge_registry import STAYS, client_columns

    found = {(t, c) for t, c in conn.execute(_CLIENT_COLUMNS, {"schema": schema})}
    known = {(e.table, e.column) for e in client_columns()} | set(STAYS)
    return found - known


def test_every_client_column_is_moved_or_stays(engine: Engine, schema: str) -> None:
    with engine.connect() as conn:
        assert _unaccounted(conn, schema) == set()


def test_a_new_client_keyed_table_is_caught(engine: Engine, schema: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                f'CREATE TABLE "{schema}".merge_probe (id uuid PRIMARY KEY, '
                f'owner_ref uuid REFERENCES "{schema}".patients (id), '
                "referred_patient_id uuid)"
            )
        )
        assert _unaccounted(conn, schema) == {
            ("merge_probe", "owner_ref"),
            ("merge_probe", "referred_patient_id"),
        }


def test_every_registered_column_exists(engine: Engine, schema: str) -> None:
    """A registry entry naming a column the schema lacks would fail every merge."""
    from app.patients.merge_registry import client_columns

    with engine.connect() as conn:
        present = {
            (t, c)
            for t, c in conn.execute(
                text(
                    "SELECT table_name, column_name FROM information_schema.columns "
                    "WHERE table_schema = :schema"
                ),
                {"schema": schema},
            )
        }
    assert {(e.table, e.column) for e in client_columns()} - present == set()


def _wrong_type(conn: Connection, schema: str) -> set[tuple[str, str]]:
    """Registered columns whose ``text_id`` disagrees with the catalog: text_id iff not uuid."""
    from app.patients.merge_registry import client_columns

    types = {
        (t, c): kind
        for t, c, kind in conn.execute(
            text(
                "SELECT table_name, column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = :schema"
            ),
            {"schema": schema},
        )
    }
    return {
        (e.table, e.column)
        for e in client_columns()
        if (e.table, e.column) in types and e.text_id != (types[e.table, e.column] != "uuid")
    }


def test_every_registered_column_declares_its_type(engine: Engine, schema: str) -> None:
    """A uuid column compared as text, or the reverse, would fail every merge."""
    with engine.connect() as conn:
        assert _wrong_type(conn, schema) == set()


def test_a_wrong_type_declaration_is_caught(
    engine: Engine, schema: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.patients import merge_registry
    from app.patients.merge_registry import register_client_merge_table

    monkeypatch.setattr(merge_registry, "_REGISTRY", dict(merge_registry._REGISTRY))
    register_client_merge_table("merge_probe", "client_ref")
    register_client_merge_table("merge_probe", "owner_ref", text_id=True)
    register_client_merge_table("merge_probe", "right_ref", text_id=True)
    with engine.begin() as conn:
        conn.execute(
            text(
                f'CREATE TABLE "{schema}".merge_probe (id uuid PRIMARY KEY, '
                "client_ref varchar(36), owner_ref uuid, right_ref varchar(36))"
            )
        )
        assert _wrong_type(conn, schema) == {
            ("merge_probe", "client_ref"),
            ("merge_probe", "owner_ref"),
        }
