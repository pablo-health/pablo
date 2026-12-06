# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Integration test: ``a9d4e7c2f163`` converts each type's window on a real tenant.

Builds a tenant at the parent revision with two clinicians, one working
Mon/Wed/Fri and one with no rules (Mon-Fri), runs the real migration, and
reads back each type. The window arithmetic is unit-tested in
``tests/test_booking_window_migration.py``; this proves the rows and the RLS
flags.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from app.db import PLATFORM_SCHEMA
from app.db.migrate_tenants import TenantStatus, _alembic_config_for, upgrade_tenant_schema
from app.db.provisioning import _ALEMBIC_INI_PATH, create_practice_schema
from sqlalchemy import text

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_PARENT = "361800c1a06c"
_UNDER_TEST = "a9d4e7c2f163"
_MWF = str(uuid.UUID(int=1))
_NO_RULES = str(uuid.UUID(int=2))
_TABLES = ("appointment_types", "availability_rules")
_T0 = datetime(2026, 12, 1, tzinfo=UTC)

# name: (user, min_notice_hours, earliest, horizon, unit) -> (min_notice_hours, horizon)
_CASES = {
    "two days out": ((_MWF, None, 2, 10, "business"), (97, 10)),
    "next day": ((_MWF, None, 1, 10, "business"), (None, 10)),
    "same day": ((_NO_RULES, 4, 0, 5, "business"), (4, 4)),
    "week notice": ((_NO_RULES, 168, 3, 21, "days"), (168, 21)),
    "day notice": ((_NO_RULES, 24, 3, 21, "days"), (121, 21)),
}


def _forced(conn) -> dict[str, bool]:
    rows = conn.execute(
        text(
            "SELECT relname, relforcerowsecurity FROM pg_class"
            " WHERE relnamespace = current_schema()::regnamespace AND relname = ANY(:t)"
        ),
        {"t": list(_TABLES)},
    )
    return dict(rows.all())


@pytest.fixture
def tenant(engine):
    schema = f"practice_test_booking_window_{uuid.uuid4().hex[:8]}"
    create_practice_schema(engine, schema)
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {schema}, {PLATFORM_SCHEMA}, public"))
        cfg = _alembic_config_for(schema)
        cfg.attributes["connection"] = conn
        cfg.attributes["version_table_schema"] = schema
        command.downgrade(cfg, _PARENT)
        for table in _TABLES:
            conn.execute(text(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY"))
        for day in (0, 2, 4):
            conn.execute(
                text(
                    "INSERT INTO availability_rules (id, user_id, rule_type, enforcement, params,"
                    " created_at) VALUES (:id, :u, 'working_hours', 'hard', :p, :ts)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "u": _MWF,
                    "p": json.dumps({"day_of_week": day}),
                    "ts": _T0,
                },
            )
        for name, ((user, notice, earliest, horizon, unit), _) in _CASES.items():
            conn.execute(
                text(
                    "INSERT INTO appointment_types (id, user_id, name, min_notice_hours,"
                    " earliest_offer_business_days, horizon, horizon_unit)"
                    " VALUES (:id, :u, :n, :notice, :e, :h, :unit)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "u": user,
                    "n": name,
                    "notice": notice,
                    "e": earliest,
                    "h": horizon,
                    "unit": unit,
                },
            )
        for table in _TABLES:
            conn.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
        before = _forced(conn)
    yield schema, before
    with engine.begin() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))


def test_each_type_keeps_its_window_as_notice_and_calendar_days(engine, tenant) -> None:
    schema, forced_before = tenant
    # If the chain is re-pointed, the fixture must walk back to the new parent.
    script = ScriptDirectory.from_config(Config(str(_ALEMBIC_INI_PATH)))
    assert script.get_revision(_UNDER_TEST).down_revision == _PARENT

    result = upgrade_tenant_schema(engine, schema)
    assert result.status is TenantStatus.SUCCESS, result.detail

    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {schema}, {PLATFORM_SCHEMA}, public"))
        assert _forced(conn) == forced_before
        conn.execute(text("ALTER TABLE appointment_types NO FORCE ROW LEVEL SECURITY"))
        rows = conn.execute(
            text(
                "SELECT name, min_notice_hours, horizon, earliest_offer_business_days, horizon_unit"
                " FROM appointment_types"
            )
        ).all()
    assert {r[0]: (r[1], r[2]) for r in rows} == {name: want for name, (_, want) in _CASES.items()}
    assert {(r[3], r[4]) for r in rows} == {(0, "days")}
