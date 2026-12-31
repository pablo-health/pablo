# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Roles behavior."""

from __future__ import annotations

import os
import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.exc import DBAPIError

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

from .helpers import (
    _ROLE,
    _drop,
    _new_schema,
    _platform_revision,
    _walk_down,
)

_DB_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _DB_URL or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason=(
        "PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres "
        "or run via make test-integration."
    ),
)


#: Each definer role and the platform revision that makes it.
_DEFINER_ROLES = pytest.mark.parametrize(
    ("role", "revision"),
    [
        (_ROLE, "d4a7e2c91b06_practice_directory_role.py"),
        ("pablo_visit_coder", "91d86b57775e_visit_coder_role.py"),
    ],
)


class TestTheRoles:
    def test_the_app_role_does_not_bypass_rls(self, engine: Engine) -> None:
        """If this fails, every isolation assertion here is meaningless."""
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
            ).one()
        assert (row.rolsuper, row.rolbypassrls) == (False, False)

    @_DEFINER_ROLES
    def test_the_definer_role_cannot_log_in_or_bypass_rls(
        self, engine: Engine, role: str, revision: str
    ) -> None:
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT rolcanlogin, rolbypassrls, rolsuper FROM pg_roles WHERE rolname = :r"),
                {"r": role},
            ).one()
        assert (row.rolcanlogin, row.rolbypassrls, row.rolsuper) == (False, False, False)

    @_DEFINER_ROLES
    def test_the_app_role_can_hand_it_ownership_but_inherits_nothing(
        self, engine: Engine, role: str, revision: str
    ) -> None:
        with engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT pg_has_role(current_user, :r, 'SET') AS can_set, "
                    "pg_has_role(current_user, :r, 'USAGE') AS inherits"
                ),
                {"r": role},
            ).one()
        assert row.can_set is True
        assert row.inherits is False


class TestTheMigrationFailsLoudly:
    @_DEFINER_ROLES
    def test_a_user_who_cannot_be_granted_the_role_is_told_how_to_fix_it(
        self, engine: Engine, role: str, revision: str
    ) -> None:
        sql = _platform_revision(revision).ENSURE_ROLE_SQL
        user = f"no_createrole_{uuid.uuid4().hex[:8]}"
        password = uuid.uuid4().hex
        with engine.connect() as conn:
            conn.execute(text(f"CREATE ROLE {user} LOGIN NOCREATEROLE PASSWORD '{password}'"))
            conn.commit()
        limited = create_engine(
            make_url(_DB_URL).set(username=user, password=password), pool_pre_ping=True
        )
        try:
            with limited.connect() as conn, pytest.raises(DBAPIError) as raised:
                conn.execute(text(sql))
            message = str(raised.value)
            assert f"cannot be granted {role}" in message
            assert "docs/SELF_HOSTING_HIPAA_GUIDE.md, Database roles" in message
        finally:
            limited.dispose()
            with engine.connect() as conn:
                conn.execute(text(f"DROP ROLE {user}"))
                conn.commit()

    @_DEFINER_ROLES
    def test_it_is_a_no_op_for_the_user_that_already_holds_it(
        self, engine: Engine, role: str, revision: str
    ) -> None:
        with engine.connect() as conn:
            conn.execute(text(_platform_revision(revision).ENSURE_ROLE_SQL))
            conn.commit()

    @_DEFINER_ROLES
    def test_a_membership_that_inherits_is_granted_again_without_inheriting(
        self, engine: Engine, role: str, revision: str
    ) -> None:
        """A hand-run grant, or createrole_self_grant, may have left INHERIT TRUE."""
        inherits = text("SELECT pg_has_role(current_user, :r, 'USAGE')")
        with engine.connect() as conn:
            try:
                conn.execute(text(f"GRANT {role} TO current_user WITH INHERIT TRUE, SET TRUE"))
                conn.commit()
                assert conn.execute(inherits, {"r": role}).scalar() is True

                conn.execute(text(_platform_revision(revision).ENSURE_ROLE_SQL))
                conn.commit()

                assert conn.execute(inherits, {"r": role}).scalar() is False
            finally:
                conn.rollback()
                conn.execute(text(f"GRANT {role} TO current_user WITH INHERIT FALSE, SET TRUE"))
                conn.commit()


class TestTheVisitCoderDowngrade:
    def test_it_leaves_a_role_something_depends_on_and_drops_it_once_nothing_does(
        self, engine: Engine
    ) -> None:
        """Run on a scratch role, so the shared server keeps the real one."""
        role = f"visit_coder_{uuid.uuid4().hex[:8]}"
        schema = f"downgrade_{uuid.uuid4().hex[:8]}"
        sql = _platform_revision("91d86b57775e_visit_coder_role.py").DROP_ROLE_SQL
        sql = sql.replace("pablo_visit_coder", role)
        exists = text("SELECT count(*) FROM pg_roles WHERE rolname = :r")
        with engine.connect() as conn:
            try:
                conn.execute(text(f"CREATE ROLE {role} NOLOGIN"))
                conn.execute(text(f"CREATE SCHEMA {schema}"))
                conn.execute(text(f"CREATE TABLE {schema}.t (id int)"))
                conn.execute(text(f"GRANT SELECT ON {schema}.t TO {role}"))
                conn.commit()

                conn.execute(text(sql))
                conn.commit()
                assert conn.execute(exists, {"r": role}).scalar() == 1

                conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
                conn.execute(text(sql))
                conn.commit()
                assert conn.execute(exists, {"r": role}).scalar() == 0
            finally:
                conn.rollback()
                conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
                conn.execute(text(f"DROP ROLE IF EXISTS {role}"))
                conn.commit()


_CODE_VISIT = "practice_code_visit"
_CALL_CODE_VISIT = text(
    "SELECT practice_code_visit(gen_random_uuid(), gen_random_uuid(), 'coded', "
    "'99214', NULL, 'note', NULL, NULL, NULL, NULL, false, now())"
)


def _execute_acl(engine: Engine, schema: str) -> tuple[bool, bool, str | None]:
    """Whether PUBLIC and the app's role may call the visit coder, and its ACL as text."""
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT has_function_privilege('public', p.oid, 'EXECUTE'), "
                "has_function_privilege(current_user, p.oid, 'EXECUTE'), p.proacl::text "
                "FROM pg_proc p WHERE p.pronamespace = to_regnamespace(:s) AND p.proname = :f"
            ),
            {"s": schema, "f": _CODE_VISIT},
        ).one()
    return (row[0], row[1], row[2])


class TestOnlyTheAppRoleCallsTheVisitCoder:
    """The visit coder writes, so EXECUTE is the app's role's alone."""

    def test_a_role_with_the_schema_and_no_grant_is_refused(self, engine: Engine) -> None:
        schema = _new_schema(engine, "coder_acl")
        role = f"no_execute_{uuid.uuid4().hex[:8]}"
        secret = uuid.uuid4().hex
        outsider: Engine | None = None
        try:
            with engine.connect() as conn:
                conn.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD '{secret}' NOBYPASSRLS"))
                conn.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {role}"))
                conn.commit()
            outsider = create_engine(engine.url.set(username=role, password=secret))
            with outsider.connect() as conn:
                conn.execute(text(f"SET search_path = {schema}, platform, public"))
                with pytest.raises(DBAPIError, match="permission denied for function"):
                    conn.execute(_CALL_CODE_VISIT)
            assert _execute_acl(engine, schema)[:2] == (False, True)
        finally:
            if outsider is not None:
                outsider.dispose()
            _drop(engine, schema)
            with engine.connect() as conn:
                conn.execute(text(f"DROP ROLE IF EXISTS {role}"))
                conn.commit()

    def test_the_revision_takes_public_away_and_its_downgrade_gives_it_back(
        self, engine: Engine
    ) -> None:
        from app.db.migrate_tenants import upgrade_tenant_schema

        schema = _new_schema(engine, "coder_acl_walk")
        try:
            provisioned = _execute_acl(engine, schema)
            assert provisioned[:2] == (False, True)

            _walk_down(engine, schema, "c6e368e9e5d8")
            assert _execute_acl(engine, schema)[:2] == (True, True)

            assert upgrade_tenant_schema(engine, schema).status.value == "success"
            assert _execute_acl(engine, schema) == provisioned
        finally:
            _drop(engine, schema)
