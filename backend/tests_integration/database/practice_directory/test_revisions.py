# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Revisions behavior."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from app.db.provisioning import _ALEMBIC_INI_PATH
from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

from .catalog import (
    _config,
    _directory_policies,
    _owner,
    _walk,
)
from .helpers import (
    _A,
    _COLUMNS,
    _PARENT_REVISION,
    _ROLE,
    _as,
    _Chart,
    _chart,
    _directory,
    _drop,
    _new_schema,
)

_DB_URL = os.environ.get("DATABASE_URL", "")
_VISIT_PAID = "76377404541f"
_VISIT_PAID_PARENT = "c3e81f5a0d27"
_NO_CLIENT_RATE = "5ee4889a9239"
_NO_CLIENT_RATE_PARENT = "e3b7c1d9a5f2"
_PHONE = "ab4a75456da2"
_PHONE_PARENT = "1d885ce528ef"

pytestmark = pytest.mark.skipif(
    not _DB_URL or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason=(
        "PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres "
        "or run via make test-integration."
    ),
)


class TestRewalkingTheRevision:
    """The migrator no longer owns the function once the access pass runs."""

    def test_a_schema_built_from_the_template_upgrades_again_after_a_stamp_back(
        self, engine: Engine
    ) -> None:
        schema = _new_schema(engine, "directory_rewalk")
        try:
            with engine.begin() as conn:
                conn.execute(
                    text(f"UPDATE {schema}.alembic_version SET version_num = :r"),  # noqa: S608
                    {"r": _PARENT_REVISION},
                )
            _walk(engine, schema, "upgrade", "head")

            assert _owner(engine, schema) == _ROLE
            assert _config(engine, schema) == [f"search_path=pg_catalog, {schema}, pg_temp"]
            mine = _chart(engine, schema, _A, _Chart("Ada", "Lovelace"))
            conn = _as(engine, schema, _A)
            try:
                assert _directory(conn) == {mine: [_A]}
            finally:
                conn.close()
        finally:
            _drop(engine, schema)

    def test_it_downgrades_and_upgrades_again_as_the_app_role(self, engine: Engine) -> None:
        schema = _new_schema(engine, "directory_down")
        try:
            _walk(engine, schema, "downgrade", _PARENT_REVISION)
            assert _owner(engine, schema) is None
            assert _directory_policies(engine, schema) == set()

            _walk(engine, schema, "upgrade", "head")
            assert _owner(engine, schema) == _ROLE
            assert _config(engine, schema) == [f"search_path=pg_catalog, {schema}, pg_temp"]
            assert _directory_policies(engine, schema) == {
                "patients",
                "patient_clinicians",
                "appointments",
                "patient_coverage",
                "appointment_types",
                "clinician_profiles",
                "notes",
                "therapy_sessions",
                "claims",
                "claim_lines",
                "patient_charges",
            }
        finally:
            _drop(engine, schema)


def _claim_source_catalog(engine: Engine, schema: str) -> tuple[str | None, list[str] | None]:
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT pg_get_userbyid(proowner), proconfig FROM pg_proc "
                "WHERE oid = to_regprocedure(:fn)"
            ),
            {"fn": f"{schema}.practice_claim_source(uuid)"},
        ).one()
    return row[0], row[1]


def _claim_source_columns(engine: Engine, schema: str) -> list[str]:
    conn = _as(engine, schema, _A)
    try:
        return list(
            conn.execute(
                text("SELECT * FROM practice_claim_source(CAST(:a AS uuid))"),
                {"a": "00000000-0000-0000-0000-000000000000"},
            ).keys()
        )
    finally:
        conn.close()


class TestTheVisitPaidRevision:
    """It replaces a claim source the directory role already owns."""

    def test_it_sits_on_its_parent(self) -> None:
        # If the chain is re-pointed, _VISIT_PAID_PARENT must follow it.
        script = ScriptDirectory.from_config(Config(str(_ALEMBIC_INI_PATH)))
        assert script.get_revision(_VISIT_PAID).down_revision == _VISIT_PAID_PARENT

    def test_it_downgrades_and_upgrades_a_role_owned_claim_source(self, engine: Engine) -> None:
        schema = _new_schema(engine, "visit_paid")
        pinned = [f"search_path=pg_catalog, {schema}, pg_temp"]
        try:
            assert _claim_source_catalog(engine, schema) == (_ROLE, pinned)

            _walk(engine, schema, "downgrade", _VISIT_PAID_PARENT)
            assert _claim_source_catalog(engine, schema) == (_ROLE, pinned)
            assert "visit_paid" not in _claim_source_columns(engine, schema)
            assert "patient_charges" not in _directory_policies(engine, schema)

            _walk(engine, schema, "upgrade", "head")
            assert _claim_source_catalog(engine, schema) == (_ROLE, pinned)
            assert "visit_paid" in _claim_source_columns(engine, schema)
            assert "patient_charges" in _directory_policies(engine, schema)
        finally:
            _drop(engine, schema)


def _role_reads_rate(engine: Engine, schema: str) -> bool:
    with engine.connect() as conn:
        return bool(
            conn.execute(
                text("SELECT has_column_privilege(:r, :t, 'rate_cents', 'SELECT')"),
                {"r": _ROLE, "t": f"{schema}.patients"},
            ).scalar()
        )


class TestTheNoClientRateRevision:
    """The claim source stops returning the client's rate, and the role stops reading it."""

    def test_it_sits_on_its_parent(self) -> None:
        script = ScriptDirectory.from_config(Config(str(_ALEMBIC_INI_PATH)))
        assert script.get_revision(_NO_CLIENT_RATE).down_revision == _NO_CLIENT_RATE_PARENT

    def test_it_downgrades_and_upgrades_a_role_owned_claim_source(self, engine: Engine) -> None:
        schema = _new_schema(engine, "no_client_rate")
        pinned = [f"search_path=pg_catalog, {schema}, pg_temp"]
        try:
            assert "rate_cents" not in _claim_source_columns(engine, schema)
            assert not _role_reads_rate(engine, schema)

            _walk(engine, schema, "downgrade", _NO_CLIENT_RATE_PARENT)
            assert _claim_source_catalog(engine, schema) == (_ROLE, pinned)
            assert "rate_cents" in _claim_source_columns(engine, schema)
            assert _role_reads_rate(engine, schema)

            _walk(engine, schema, "upgrade", "head")
            assert _claim_source_catalog(engine, schema) == (_ROLE, pinned)
            assert "rate_cents" not in _claim_source_columns(engine, schema)
            assert not _role_reads_rate(engine, schema)
        finally:
            _drop(engine, schema)


class TestTheDirectoryPhoneRevision:
    """The directory returns the client's phone, and stays the role's, pinned, both ways."""

    def test_it_sits_on_its_parent(self) -> None:
        script = ScriptDirectory.from_config(Config(str(_ALEMBIC_INI_PATH)))
        assert script.get_revision(_PHONE).down_revision == _PHONE_PARENT

    def test_it_downgrades_and_upgrades_a_role_owned_directory(self, engine: Engine) -> None:
        schema = _new_schema(engine, "directory_phone")
        pinned = [f"search_path=pg_catalog, {schema}, pg_temp"]
        try:
            _walk(engine, schema, "downgrade", _PHONE_PARENT)
            assert (_owner(engine, schema), _config(engine, schema)) == (_ROLE, pinned)
            assert _directory_columns(engine, schema) == [c for c in _COLUMNS if c != "phone"]

            _walk(engine, schema, "upgrade", "head")
            assert (_owner(engine, schema), _config(engine, schema)) == (_ROLE, pinned)
            assert _directory_columns(engine, schema) == _COLUMNS
        finally:
            _drop(engine, schema)


def _directory_columns(engine: Engine, schema: str) -> list[str]:
    conn = _as(engine, schema, _A)
    try:
        return list(conn.execute(text("SELECT * FROM practice_client_directory()")).keys())
    finally:
        conn.close()
