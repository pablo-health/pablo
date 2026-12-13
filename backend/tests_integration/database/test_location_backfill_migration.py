# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Integration test: ``8bdceeb8d8d2`` gives a practice its first office and every block a place.

Builds a practice at the parent revision with a clinician's week, a type and
the other rule types, runs the real migration, and reads back the offices, the
rules, the types and the RLS flags. The stamp itself is unit-tested in
``tests/test_location_backfill_migration.py``.
"""

from __future__ import annotations

import importlib.util
import json
import os
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from app.db import PLATFORM_SCHEMA
from app.db.migrate_tenants import TenantStatus, _alembic_config_for, upgrade_tenant_schema
from app.db.provisioning import _ALEMBIC_INI_PATH, create_practice_schema
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Iterator

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_PATH = Path(__file__).parents[2] / "alembic/versions/8bdceeb8d8d2_practice_locations.py"
_spec = importlib.util.spec_from_file_location("practice_locations_migration", _PATH)
assert _spec is not None
assert _spec.loader is not None
migration = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migration)

_PARENT = "a9d4e7c2f163"
_UNDER_TEST = "8bdceeb8d8d2"
_CLINICIAN = str(uuid.UUID(int=1))
_TYPE = str(uuid.UUID(int=2))
_TABLES = ("availability_rules", "appointment_types", "practice_billing_profile")
_T0 = datetime(2026, 12, 1, tzinfo=UTC)
_ADDRESS = {
    "address_line1": "12 Elm St",
    "address_line2": "Suite 4",
    "city": "Albany",
    "state": "NY",
    "postal_code": "12207",
}

# name: (rule_type, params, type-scoped)
_BLOCKS = {
    "monday": ("working_hours", {"day_of_week": 0, "start": "09:00", "end": "17:00"}, False),
    "legacy, no hours": ("working_hours", {"day_of_week": 2}, False),
}
_UNTOUCHED = {
    "service window": ("working_hours", {"day_of_week": 0, "start": "10:00", "end": "12:00"}, True),
    "lunch": ("block_time_range", {"start": "12:00", "end": "13:00"}, False),
    "floating": (
        "floating_block",
        {
            "duration_minutes": 60,
            "window_start": "11:30",
            "window_end": "14:00",
            "days_of_week": [0],
            "label": "Lunch",
        },
        False,
    ),
    "buffer": ("buffer_after", {"minutes": 10}, False),
    "cap": ("max_per_day", {"max": 4}, False),
    "defaults": ("session_defaults", {"duration_minutes": 50}, False),
}


def _on(conn, schema: str) -> None:
    conn.execute(text(f"SET search_path = {schema}, {PLATFORM_SCHEMA}, public"))


def _rls_flags(conn) -> dict[str, tuple[bool, bool]]:
    """Each table's row security as (enabled, forced)."""
    rows = conn.execute(
        text(
            "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class"
            " WHERE relnamespace = current_schema()::regnamespace AND relname = ANY(:t)"
        ),
        {"t": list(_TABLES)},
    )
    return {name: (enabled, forced) for name, enabled, forced in rows}


@contextmanager
def _unforced(conn) -> Iterator[None]:
    """Read and write as the owner, then put back exactly the flags found."""
    flags = _rls_flags(conn)
    for table in _TABLES:
        conn.execute(text(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY"))
    yield
    for table, (_, forced) in flags.items():
        if forced:
            conn.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))


def _build(engine, *, address: dict[str, str] | None) -> tuple[str, dict[str, tuple[bool, bool]]]:
    schema = f"practice_test_locations_{uuid.uuid4().hex[:8]}"
    create_practice_schema(engine, schema)
    with engine.begin() as conn:
        _on(conn, schema)
        cfg = _alembic_config_for(schema)
        cfg.attributes["connection"] = conn
        cfg.attributes["version_table_schema"] = schema
        command.downgrade(cfg, _PARENT)
        forced = _rls_flags(conn)
        with _unforced(conn):
            _seed(conn, address)
    return schema, forced


def _seed(conn, address: dict[str, str] | None) -> None:
    conn.execute(
        text(
            "INSERT INTO appointment_types (id, user_id, name, audience)"
            " VALUES (:id, :u, 'Session', 'existing')"
        ),
        {"id": _TYPE, "u": _CLINICIAN},
    )
    for rule_id, (rule_type, params, scoped) in {**_BLOCKS, **_UNTOUCHED}.items():
        conn.execute(
            text(
                "INSERT INTO availability_rules (id, user_id, rule_type, enforcement, params,"
                " appointment_type_id, created_at)"
                " VALUES (:id, :u, :rt, 'hard', CAST(:p AS jsonb), :t, :ts)"
            ),
            {
                "id": str(uuid.uuid5(uuid.NAMESPACE_URL, rule_id)),
                "u": _CLINICIAN,
                "rt": rule_type,
                "p": json.dumps(params),
                "t": _TYPE if scoped else None,
                "ts": _T0,
            },
        )
    if address is not None:
        conn.execute(
            text(
                "INSERT INTO practice_billing_profile (id, legal_name, address_line1,"
                " address_line2, city, state, postal_code, created_at, updated_at)"
                " VALUES (1, 'Elm Counseling', :address_line1, :address_line2, :city,"
                " :state, :postal_code, :ts, :ts)"
            ),
            {**address, "ts": _T0},
        )


@pytest.fixture
def schemas(engine):
    built: list[str] = []

    def build(address: dict[str, str] | None) -> tuple[str, dict[str, tuple[bool, bool]]]:
        schema, forced = _build(engine, address=address)
        built.append(schema)
        return schema, forced

    yield build
    with engine.begin() as conn:
        for schema in built:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))


def _read(engine, schema: str) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], set[str]]:
    with engine.begin() as conn:
        _on(conn, schema)
        with _unforced(conn):
            return _rows(conn)


def _rows(conn) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], set[str]]:
    offices = [
        dict(r._mapping)
        for r in conn.execute(
            text(
                "SELECT id::text, name, position, color, icon, archived_at, address_line1,"
                " address_line2, city, state, postal_code FROM practice_locations"
            )
        )
    ]
    rules = {
        str(r[0]): r[1]
        for r in conn.execute(text("SELECT id::text, params FROM availability_rules"))
    }
    where = {r[0] for r in conn.execute(text("SELECT where_offered FROM appointment_types"))}
    return offices, rules, where


def _rule_id(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, name))


def _upgrade(engine, schema: str) -> None:
    result = upgrade_tenant_schema(engine, schema)
    assert result.status is TenantStatus.SUCCESS, result.detail


def test_the_revision_sits_on_its_parent() -> None:
    # If the chain is re-pointed, _PARENT must follow it.
    script = ScriptDirectory.from_config(Config(str(_ALEMBIC_INI_PATH)))
    assert script.get_revision(_UNDER_TEST).down_revision == _PARENT


def test_the_practice_address_becomes_office_one_and_every_block_is_placed_there(
    engine, schemas
) -> None:
    schema, forced_before = schemas(_ADDRESS)
    _upgrade(engine, schema)

    with engine.begin() as conn:
        _on(conn, schema)
        assert _rls_flags(conn) == forced_before
    offices, rules, where = _read(engine, schema)
    assert len(offices) == 1
    office = offices[0]
    assert {k: office[k] for k in ("name", "position", "color", "icon", "archived_at")} == {
        "name": "Office",
        "position": 1,
        "color": None,
        "icon": None,
        "archived_at": None,
    }
    assert {k: office[k] for k in _ADDRESS} == _ADDRESS
    for name, (_, params, _) in _BLOCKS.items():
        assert rules[_rule_id(name)] == {
            **params,
            "place": "office",
            "location_id": office["id"],
            "video_from_office": True,
        }
    for name, (_, params, _) in _UNTOUCHED.items():
        assert rules[_rule_id(name)] == params, name
    assert where == {"either"}


def test_a_practice_with_no_address_gets_an_office_with_none(engine, schemas) -> None:
    schema, _ = schemas(None)
    _upgrade(engine, schema)

    offices, _, _ = _read(engine, schema)
    assert [(o["name"], o["position"]) for o in offices] == [("Office", 1)]
    assert {k: offices[0][k] for k in _ADDRESS} == dict.fromkeys(_ADDRESS)


def test_running_the_data_step_again_creates_no_second_office(engine, schemas) -> None:
    schema, _ = schemas(_ADDRESS)
    _upgrade(engine, schema)
    before = _read(engine, schema)

    with engine.begin() as conn:
        _on(conn, schema)
        with _unforced(conn):
            migration.backfill(conn)

    assert _read(engine, schema) == before


def test_downgrade_then_upgrade_returns_the_same_rows(engine, schemas) -> None:
    schema, forced_before = schemas(_ADDRESS)
    _upgrade(engine, schema)
    offices, rules, where = _read(engine, schema)

    with engine.begin() as conn:
        _on(conn, schema)
        cfg = _alembic_config_for(schema)
        cfg.attributes["connection"] = conn
        cfg.attributes["version_table_schema"] = schema
        command.downgrade(cfg, _PARENT)
        assert _rls_flags(conn) == forced_before
        with _unforced(conn):
            stripped = {
                str(r[0]): r[1]
                for r in conn.execute(text("SELECT id::text, params FROM availability_rules"))
            }
    assert stripped == {
        _rule_id(name): params for name, (_, params, _) in {**_BLOCKS, **_UNTOUCHED}.items()
    }

    _upgrade(engine, schema)
    offices_again, rules_again, where_again = _read(engine, schema)
    # Office 1 is created afresh, so only its id differs.
    new_id, old_id = offices_again[0]["id"], offices[0]["id"]
    assert [{**o, "id": old_id} for o in offices_again] == offices
    assert json.loads(json.dumps(rules_again).replace(new_id, old_id)) == rules
    assert where_again == where
