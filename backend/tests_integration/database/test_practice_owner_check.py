# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The row policies' practice-owner test answers no; it never raises.

A database holds several practices. A role may hold USAGE on one practice's
schema and on ``platform`` and nothing else. Reading a row of its own practice
must give it the row or no row, whoever is armed, however many other practices
exist and whatever their owners are.

Rows are seeded as the superuser with ``session_replication_role = replica``,
so each table needs only its own columns, not its parents. The reads are made
as a fresh LOGIN role that is neither superuser nor BYPASSRLS.
"""

from __future__ import annotations

import os
import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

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

_OWNER, _OTHER_OWNER, _CLIENT, _GROUP = (str(uuid.uuid4()) for _ in range(4))

#: One row per table, each with only the columns the table requires.
_SEEDS: dict[str, str] = {
    "claims": (
        "INSERT INTO {s}.claims (id, control_number, patient_id, coverage_id, payer_id, state,"
        " total_charge_cents, diagnosis_codes, billing_snapshot, subscriber_snapshot,"
        " created_at, updated_at) VALUES ({id}, 'CN1', {client}, gen_random_uuid(),"
        " gen_random_uuid(), 'draft', 0, '[]', '{{}}', '{{}}', now(), now())"
    ),
    "claim_lines": (
        "INSERT INTO {s}.claim_lines (id, claim_id, patient_id, line_number,"
        " line_control_number, service_date, cpt, modifiers, charge_cents, dx_pointers,"
        " created_at) VALUES ({id}, gen_random_uuid(), {client}, 1, 'L1', current_date,"
        " '90837', '[]', 0, '[]', now())"
    ),
    "claim_events": (
        "INSERT INTO {s}.claim_events (id, claim_id, patient_id, kind, detail, occurred_at,"
        " created_at) VALUES ({id}, gen_random_uuid(), {client}, 'submitted', '{{}}', now(),"
        " now())"
    ),
    "patient_charges": (
        "INSERT INTO {s}.patient_charges (id, patient_id, kind, method, amount_cents, status,"
        " created_by_user_id, created_at) VALUES ({id}::text, {client}, 'session', 'card', 100,"
        " 'pending', 'someone', now())"
    ),
    "patient_coverage": (
        "INSERT INTO {s}.patient_coverage (id, patient_id, payer_id, member_id, created_at,"
        " updated_at) VALUES ({id}, {client}, gen_random_uuid(), 'M-1', now(), now())"
    ),
    "patient_payment_methods": (
        "INSERT INTO {s}.patient_payment_methods (id, patient_id, stripe_customer_id,"
        " created_by_user_id, created_at) VALUES ({id}::text, {client}, 'cus_1', 'someone',"
        " now())"
    ),
    "eligibility_refresh_items": (
        "INSERT INTO {s}.eligibility_refresh_items (id, run_id, coverage_id, patient_id, status)"
        " VALUES ({id}, gen_random_uuid(), gen_random_uuid(), {client}, 'pending')"
    ),
    "audit_logs": (
        "INSERT INTO {s}.audit_logs (id, timestamp, expires_at, user_id, action, resource_type,"
        " resource_id, patient_id) VALUES ({id}, now(), now() + interval '1 day', 'someone',"
        " 'viewed', 'patient', 'r1', {client})"
    ),
    "client_merges": (
        "INSERT INTO {s}.client_merges (id, survivor_id, merged_id, merged_by, merged_at,"
        " survivor_before, merged_before, state) VALUES ({id}, {client}, gen_random_uuid(),"
        " gen_random_uuid(), now(), '{{}}', '{{}}', 'done')"
    ),
    "client_merge_moves": (
        "INSERT INTO {s}.client_merge_moves (id, merge_id, seq, table_name, pk, column_name,"
        " kind) VALUES ({id}, gen_random_uuid(), 1, 'patients', '{{}}', 'patient_id', 'moved')"
    ),
    "group_sessions": (
        "INSERT INTO {s}.group_sessions (id, group_id, start_at, end_at) VALUES ({id},"
        " {group}, now(), now() + interval '1 hour')"
    ),
}

_BILLING = (
    "claims",
    "claim_lines",
    "claim_events",
    "patient_charges",
    "patient_coverage",
    "patient_payment_methods",
    "eligibility_refresh_items",
)


class _World:
    def __init__(self, schema: str, others: list[str], rows: dict[str, str], reader: Engine):
        self.schema, self.others, self.rows, self.reader = schema, others, rows, reader


def _superuser() -> Engine:
    url = os.environ.get("INTEGRATION_SUPERUSER_DATABASE_URL")
    if not url:
        pytest.skip("INTEGRATION_SUPERUSER_DATABASE_URL is not set")
    return create_engine(url)


@pytest.fixture(scope="module")
def world(engine: Engine) -> Iterator[_World]:
    """Practice A with one row in each table; B owned by another user; C with no owner."""
    from app.db.provisioning import create_practice_schema

    tag = uuid.uuid4().hex[:8]
    schema, other, ownerless = (f"practice_test_owner_{n}_{tag}" for n in ("a", "b", "c"))
    for name in (schema, other, ownerless):
        create_practice_schema(engine, name)
    rows = {table: str(uuid.uuid4()) for table in _SEEDS}
    role, secret = f"owner_check_reader_{tag}", uuid.uuid4().hex
    superuser = _superuser()
    with superuser.begin() as conn:
        for name, owner in ((schema, _OWNER), (other, _OTHER_OWNER), (ownerless, None)):
            conn.execute(
                text(
                    "INSERT INTO platform.practices (id, name, schema_name, owner_email,"
                    " owner_user_id, product, status, is_active, created_at)"
                    " VALUES (:id, 'Practice', :schema, 'owner@example.com',"
                    " CAST(:owner AS uuid), 'pablo', 'active', TRUE, now())"
                ),
                {"id": f"test-{name}", "schema": name, "owner": owner},
            )
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        for table, sql in _SEEDS.items():
            conn.execute(
                text(
                    sql.format(
                        s=schema,
                        id=f"CAST('{rows[table]}' AS uuid)",
                        client=f"CAST('{_CLIENT}' AS uuid)",
                        group=f"CAST('{_GROUP}' AS uuid)",
                    )
                )
            )
        conn.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD '{secret}' NOBYPASSRLS"))
        conn.execute(text(f"GRANT USAGE ON SCHEMA {schema}, platform TO {role}"))
        conn.execute(text(f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {role}"))
        conn.execute(text(f"GRANT SELECT ON platform.practices TO {role}"))
    reader = create_engine(engine.url.set(username=role, password=secret))
    try:
        yield _World(schema, [other, ownerless], rows, reader)
    finally:
        reader.dispose()
        with superuser.begin() as conn:
            for name in (schema, other, ownerless):
                conn.execute(
                    text("DELETE FROM platform.practices WHERE id = :id"), {"id": f"test-{name}"}
                )
                conn.execute(text(f'DROP SCHEMA IF EXISTS "{name}" CASCADE'))
            conn.execute(text(f"DROP OWNED BY {role}"))
            conn.execute(text(f"DROP ROLE {role}"))
        superuser.dispose()


def _read(conn: Connection, world: _World, table: str, user: str | None) -> int:
    conn.execute(text(f"SET search_path = {world.schema}, platform, public"))
    conn.execute(text("SELECT set_config('app.current_user_id', :u, false)"), {"u": user or ""})
    return int(
        conn.execute(
            text(f"SELECT count(*) FROM {world.schema}.{table} WHERE id::text = :id"),  # noqa: S608
            {"id": world.rows[table]},
        ).scalar_one()
    )


_WHO = pytest.mark.parametrize(
    "user", [None, _OTHER_OWNER, _OWNER], ids=["unarmed", "another_practice_owner", "owner"]
)


@_WHO
@pytest.mark.parametrize("table", sorted(_SEEDS))
def test_a_role_with_one_schema_reads_a_row_without_an_error(
    world: _World, table: str, user: str | None
) -> None:
    with world.reader.connect() as conn:
        seen = _read(conn, world, table, user)
    if user != _OWNER:
        assert seen == 0
    elif table in _BILLING:
        assert seen == 1


def _owns(world: _World, oid: int, setting: str | None) -> bool:
    """The function's answer for the table *oid*, asked as the reader."""
    with world.reader.connect() as conn:
        if setting is None:
            conn.execute(text("RESET app.current_user_id"))
        else:
            conn.execute(
                text("SELECT set_config('app.current_user_id', :u, false)"), {"u": setting}
            )
        return bool(
            conn.execute(
                text("SELECT platform.armed_user_owns_practice(CAST(CAST(:o AS oid) AS regclass))"),
                {"o": oid},
            ).scalar_one()
        )


def _oid(engine: Engine, qualified: str) -> int:
    with engine.connect() as conn:
        return int(
            conn.execute(text("SELECT CAST(to_regclass(:t) AS oid)"), {"t": qualified}).scalar_one()
        )


class TestTheOwnerFunction:
    """True only for the armed owner of the table's practice; otherwise false, never an error."""

    def test_the_owner_of_the_tables_practice_is_the_only_yes(
        self, world: _World, engine: Engine
    ) -> None:
        mine = _oid(engine, f"{world.schema}.patient_charges")
        other, ownerless = (_oid(engine, f"{s}.patient_charges") for s in world.others)

        assert _owns(world, mine, _OWNER)
        assert not _owns(world, mine, _OTHER_OWNER)
        # A schema the reader has no USAGE on: still an answer.
        assert _owns(world, other, _OTHER_OWNER)
        assert not _owns(world, other, _OWNER)
        assert not _owns(world, ownerless, _OWNER)

    @pytest.mark.parametrize(
        "setting",
        [None, "", "not-a-uuid", str(uuid.uuid4())],
        ids=["unset", "empty", "malformed", "stranger"],
    )
    def test_anyone_but_the_owner_gets_no(
        self, world: _World, engine: Engine, setting: str | None
    ) -> None:
        for schema in (world.schema, *world.others):
            assert not _owns(world, _oid(engine, f"{schema}.patient_charges"), setting)

    def test_a_table_whose_schema_was_dropped_gets_no(self, world: _World) -> None:
        schema = f"practice_test_owner_gone_{uuid.uuid4().hex[:8]}"
        superuser = _superuser()
        try:
            with superuser.begin() as conn:
                conn.execute(text(f"CREATE SCHEMA {schema}"))
                conn.execute(text(f"CREATE TABLE {schema}.t (id int)"))
                conn.execute(
                    text(
                        "INSERT INTO platform.practices (id, name, schema_name, owner_email,"
                        " owner_user_id, product, status, is_active, created_at)"
                        " VALUES (:id, 'Gone', :schema, 'owner@example.com',"
                        " CAST(:owner AS uuid), 'pablo', 'active', TRUE, now())"
                    ),
                    {"id": f"test-{schema}", "schema": schema, "owner": _OWNER},
                )
                oid = int(
                    conn.execute(text(f"SELECT CAST('{schema}.t'::regclass AS oid)")).scalar_one()
                )
            assert _owns(world, oid, _OWNER)

            with superuser.begin() as conn:
                conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
            assert not _owns(world, oid, _OWNER)
        finally:
            with superuser.begin() as conn:
                conn.execute(
                    text("DELETE FROM platform.practices WHERE id = :id"), {"id": f"test-{schema}"}
                )
                conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            superuser.dispose()


_INLINE_TEST = "to_regclass"


def _old_owner_test(qualified_table: str) -> str:
    """The inline owner test the policies and the merge guard used before the function."""
    return (
        "EXISTS (SELECT 1 FROM platform.practices p WHERE p.owner_user_id::text = "  # noqa: S608
        "current_setting('app.current_user_id', true) AND to_regclass(p.schema_name || "
        f"'.{qualified_table.split('.')[1]}') = '{qualified_table}'::regclass)"
    )


def _inline_tests(engine: Engine, schema: str) -> list[str]:
    """Every policy and function of *schema* that still carries the inline owner test."""
    with engine.connect() as conn:
        policies = conn.execute(
            text(
                "SELECT tablename || '.' || policyname FROM pg_policies WHERE schemaname = :s"
                " AND (coalesce(qual, '') || coalesce(with_check, '')) LIKE :p"
            ),
            {"s": schema, "p": f"%{_INLINE_TEST}%"},
        ).scalars()
        functions = conn.execute(
            text(
                "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
                " WHERE n.nspname = :s AND p.prosrc LIKE :p"
            ),
            {"s": schema, "p": f"%{_INLINE_TEST}%"},
        ).scalars()
        return sorted([*policies, *functions])


def _executors(engine: Engine, schema: str, function: str) -> set[str]:
    with engine.connect() as conn:
        return set(
            conn.execute(
                text(
                    "SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC'"
                    " ELSE pg_get_userbyid(a.grantee) END"
                    " FROM pg_proc p, aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a"
                    " WHERE p.oid = to_regprocedure(:f) AND a.privilege_type = 'EXECUTE'"
                ),
                {"f": f"{schema}.{function}"},
            ).scalars()
        )


class TestFreshAndUpgradedSchemas:
    """No policy or guard keeps the inline test; the billing read runs for its caller only."""

    def test_the_template_carries_no_inline_test(self) -> None:
        from app.db.rls_runtime import tenant_template_paths

        assert _INLINE_TEST not in tenant_template_paths()[0].read_text()

    def test_a_new_practice_has_none_and_the_narrowed_grant(
        self, world: _World, engine: Engine
    ) -> None:
        from app.db.practice_directory import DIRECTORY_ROLE

        assert _inline_tests(engine, world.schema) == []
        app_role = engine.url.username
        assert _executors(engine, world.schema, "practice_billing_client(uuid)") == {
            DIRECTORY_ROLE,
            app_role,
        }
        assert "PUBLIC" in _executors(engine, world.schema, "practice_client_directory()")

    def test_an_upgraded_practice_has_none_and_the_narrowed_grant(
        self, engine: Engine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.db.practice_directory import DIRECTORY_ROLE
        from app.db.provisioning import create_practice_schema
        from app.db.rls_inference import client_merge
        from app.db.rls_runtime import apply_practice_rls

        from .practice_directory.catalog import _walk

        schema = f"practice_test_owner_up_{uuid.uuid4().hex[:8]}"
        create_practice_schema(engine, schema)
        billing = "practice_billing_client(uuid)"
        try:
            _walk(engine, schema, "downgrade", "d4e1b7a93c52")
            # The downgrade keeps the new merge guard, so put back the one an older database has.
            with monkeypatch.context() as patch:
                patch.setattr(client_merge, "practice_owner_sql", _old_owner_test)
                with engine.begin() as conn:
                    for statement in client_merge.merge_guard_statements(schema):
                        conn.execute(text(statement))
            assert _inline_tests(engine, schema) == [
                "audit_logs.rls_audit_owner_client_read",
                "client_merges_guard",
            ]
            assert "PUBLIC" in _executors(engine, schema, billing)

            _walk(engine, schema, "upgrade", "head")
            with Session(engine) as session:
                apply_practice_rls(session, schema, strict=False)
                session.commit()

            assert _inline_tests(engine, schema) == []
            assert _executors(engine, schema, billing) == {DIRECTORY_ROLE, engine.url.username}
            assert "PUBLIC" in _executors(engine, schema, "practice_client_directory()")
        finally:
            with engine.begin() as conn:
                conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))


def _platform_downgrade(conn: Connection) -> None:
    """Run ``957a137299af``'s downgrade on *conn*."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from .practice_directory.helpers import _platform_revision

    revision = _platform_revision("957a137299af_armed_user_owns_practice.py")
    with Operations.context(MigrationContext.configure(conn)):
        revision.downgrade()


def _function_exists(conn: Connection) -> bool:
    found = conn.execute(
        text("SELECT to_regprocedure('platform.armed_user_owns_practice(regclass)')")
    ).scalar()
    return found is not None


class TestThePlatformDowngrade:
    """It refuses while a policy, a merge guard or the billing check calls it, else drops it."""

    def test_refuses_while_policies_and_guards_call_it(self, world: _World, engine: Engine) -> None:
        with engine.connect() as conn, conn.begin() as outer:
            with pytest.raises(RuntimeError, match=world.schema):
                _platform_downgrade(conn)
            assert _function_exists(conn)
            outer.rollback()

    def test_refuses_for_a_guard_alone_then_drops_when_nothing_calls_it(
        self, world: _World, engine: Engine
    ) -> None:
        with engine.connect() as conn, conn.begin() as outer:
            policies = (
                conn.execute(
                    text(
                        "SELECT DISTINCT quote_ident(pol.polname) || ' ON '"
                        " || pol.polrelid::regclass"
                        " FROM pg_depend d JOIN pg_policy pol ON pol.oid = d.objid"
                        " WHERE d.classid = 'pg_policy'::regclass AND d.refobjid"
                        " = to_regprocedure('platform.armed_user_owns_practice(regclass)')"
                    )
                )
                .scalars()
                .all()
            )
            assert policies
            for policy in policies:
                conn.execute(text(f"DROP POLICY {policy}"))
            with pytest.raises(RuntimeError, match=world.schema):
                _platform_downgrade(conn)

            guards = (
                conn.execute(
                    text(
                        "SELECT p.oid::regprocedure::text FROM pg_proc p"
                        " WHERE p.proname = 'client_merges_guard'"
                    )
                )
                .scalars()
                .all()
            )
            for guard in guards:
                conn.execute(text(f"DROP FUNCTION {guard} CASCADE"))
            # The billing check calls it too; each practice's copy is the directory role's.
            checks = conn.execute(
                text(
                    "SELECT p.oid::regprocedure::text, pg_get_userbyid(p.proowner) FROM pg_proc p"
                    " WHERE p.proname = 'practice_caller_bills'"
                )
            ).all()
            for check, owner in checks:
                conn.execute(text(f"SET LOCAL ROLE {owner}"))
                conn.execute(text(f"DROP FUNCTION {check} CASCADE"))
                conn.execute(text("RESET ROLE"))
            _platform_downgrade(conn)
            assert not _function_exists(conn)
            outer.rollback()
