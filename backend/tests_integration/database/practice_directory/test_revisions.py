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
_BILLING_CLIENT = "c20b91cbd71b"
_BILLING_CLIENT_PARENT = "ab4a75456da2"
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

            _walk(engine, schema, "downgrade", _NO_CLIENT_RATE_PARENT)
            assert _claim_source_catalog(engine, schema) == (_ROLE, pinned)
            assert "rate_cents" in _claim_source_columns(engine, schema)
            assert _role_reads_rate(engine, schema)

            # Mid-chain the head body reads visit columns not added yet, so only the grant.
            _walk(engine, schema, "upgrade", _NO_CLIENT_RATE)
            assert not _role_reads_rate(engine, schema)

            _walk(engine, schema, "upgrade", "head")
            assert _claim_source_catalog(engine, schema) == (_ROLE, pinned)
            assert "rate_cents" not in _claim_source_columns(engine, schema)
        finally:
            _drop(engine, schema)


def _billing_client_owner(engine: Engine, schema: str) -> str | None:
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE oid = to_regprocedure(:fn)"),
            {"fn": f"{schema}.practice_billing_client(uuid)"},
        ).scalar()


def _billing_arms(engine: Engine, schema: str) -> list[str]:
    with engine.connect() as conn:
        return sorted(
            conn.execute(
                text(
                    "SELECT tablename FROM pg_policies WHERE schemaname = :s"
                    " AND policyname = 'rls_practice_billing'"
                ),
                {"s": schema},
            ).scalars()
        )


class TestTheBillingClientRevision:
    """It adds the billing read of a client, and its downgrade takes the money arms with it."""

    def test_it_sits_on_its_parent(self) -> None:
        script = ScriptDirectory.from_config(Config(str(_ALEMBIC_INI_PATH)))
        assert script.get_revision(_BILLING_CLIENT).down_revision == _BILLING_CLIENT_PARENT

    def test_it_downgrades_and_upgrades_again(self, engine: Engine) -> None:
        schema = _new_schema(engine, "billing_client")
        money = [
            "eligibility_refresh_items",
            "patient_charges",
            "patient_coverage",
            "patient_payment_methods",
        ]
        try:
            assert _billing_client_owner(engine, schema) == _ROLE
            assert _role_reads_rate(engine, schema)
            assert set(money) <= set(_billing_arms(engine, schema))

            _walk(engine, schema, "downgrade", _BILLING_CLIENT_PARENT)
            assert _billing_client_owner(engine, schema) is None
            assert not _role_reads_rate(engine, schema)
            assert _billing_arms(engine, schema) == ["claim_events", "claim_lines", "claims"]

            _walk(engine, schema, "upgrade", "head")
            assert _billing_client_owner(engine, schema) == _ROLE
            assert _role_reads_rate(engine, schema)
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


_BILLED_CODES = "1cdd5616ef8e"
_BILLED_CODES_PARENT = "f4da99702a7c"


def _billed_codes_state(engine: Engine, schema: str) -> tuple[list[tuple[str, str]], list[str]]:
    """The three functions and their owners, and the visit coder's policies that call the check."""
    with engine.connect() as conn:
        functions = conn.execute(
            text(
                "SELECT p.proname::text, pg_get_userbyid(p.proowner) FROM pg_proc p"
                " WHERE p.pronamespace = CAST(:s AS regnamespace) AND p.proname IN"
                " ('practice_caller_bills', 'practice_visit_codes', 'practice_bill_visit_codes')"
                " ORDER BY 1"
            ),
            {"s": schema},
        ).all()
        policies = conn.execute(
            text(
                "SELECT policyname::text FROM pg_policies WHERE schemaname = :s"
                " AND tablename = 'appointments' AND 'pablo_visit_coder' = ANY(roles)"
                " AND qual LIKE '%practice_caller_bills%' ORDER BY 1"
            ),
            {"s": schema},
        ).scalars()
        return [tuple(row) for row in functions], list(policies)


class TestTheBilledCodesRevision:
    """It adds the billing check, read and writer; its downgrade narrows the coder back."""

    def test_it_sits_on_its_parent(self) -> None:
        script = ScriptDirectory.from_config(Config(str(_ALEMBIC_INI_PATH)))
        assert script.get_revision(_BILLED_CODES).down_revision == _BILLED_CODES_PARENT

    def test_it_downgrades_and_upgrades_again(self, engine: Engine) -> None:
        schema = _new_schema(engine, "billed_codes")
        at_head = (
            [
                ("practice_bill_visit_codes", "pablo_visit_coder"),
                ("practice_caller_bills", _ROLE),
                ("practice_visit_codes", _ROLE),
            ],
            ["rls_visit_coder_read", "rls_visit_coder_write"],
        )
        try:
            assert _billed_codes_state(engine, schema) == at_head

            _walk(engine, schema, "downgrade", _BILLED_CODES_PARENT)
            assert _billed_codes_state(engine, schema) == ([], [])
            with engine.connect() as conn:
                write = conn.execute(
                    text(
                        "SELECT count(*) FROM pg_policies WHERE schemaname = :s"
                        " AND policyname = 'rls_visit_coder_write'"
                    ),
                    {"s": schema},
                ).scalar()
            assert write == 1

            _walk(engine, schema, "upgrade", "head")
            assert _billed_codes_state(engine, schema) == at_head
        finally:
            _drop(engine, schema)
