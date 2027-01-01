# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import text

from .practice_directory_definitions import (
    _ARMED,
    _CODE_VISIT,
    _CODERS,
    _DEFINERS,
    _GRANTED,
    _POLICY,
    CALLER_BILLS_FUNCTION,
    DIRECTORY_ROLE,
    POLICY_READS,
    VISIT_CODER_POLICY,
    VISIT_CODER_READ_POLICY,
    VISIT_CODER_ROLE,
    _Definer,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.engine import Connection
    from sqlalchemy.orm import Session

from .practice_directory_functions import (
    as_directory_owner,
    directory_function_owner,
    require_directory_role,
)


def apply_practice_directory_access(db: Session | Connection, schema: str) -> None:
    """Give one practice schema's definer functions their owner, grants and policies.

    Idempotent. Each function is handled only once its schema's chain has
    reached the revision that adds it; that revision calls this itself.
    ``schema`` must already be validated by the caller.
    """
    present = [
        (definer, owner)
        for definer in _DEFINERS
        if (owner := directory_function_owner(db, schema, definer.name)) is not None
    ]
    if present:
        _apply_directory_definer_access(db, schema, present)
    # After the directory part, so a schema's grants land in the template's order.
    _apply_visit_coder_access(db, schema)


def _apply_directory_definer_access(
    db: Session | Connection, schema: str, present: list[tuple[_Definer, str]]
) -> None:
    """The directory role's grants and read policies, then each present function's owner."""
    require_directory_role(db)

    db.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {DIRECTORY_ROLE}"))
    for table, columns in _reads(definer for definer, _ in present).items():
        granted = _existing_columns(db, schema, table, columns)
        db.execute(
            text(f"GRANT SELECT ({', '.join(granted)}) ON {schema}.{table} TO {DIRECTORY_ROLE}")
        )
        # Permissive policies OR together, so these widen reads for the
        # directory role only. Every other role keeps exactly its own.
        db.execute(text(f"DROP POLICY IF EXISTS {_POLICY} ON {schema}.{table}"))
        db.execute(
            text(
                f"CREATE POLICY {_POLICY} ON {schema}.{table} "
                f"FOR SELECT TO {DIRECTORY_ROLE} USING ({_ARMED})"
            )
        )

    for table, columns in POLICY_READS:
        # Absent while an earlier revision runs this pass; the one that grants it runs later.
        if granted := _existing_columns(db, schema, table, columns):
            db.execute(
                text(f"GRANT SELECT ({', '.join(granted)}) ON {schema}.{table} TO {DIRECTORY_ROLE}")
            )

    for definer, owner in present:
        _own(db, schema, definer, owner)
        if definer.execute is not None:
            db.execute(text(_execute_for_caller_sql(schema, definer)))


def _apply_visit_coder_access(db: Session | Connection, schema: str) -> None:
    """The visit coder's grants and policies. Its reads need no policy but a biller's."""
    present = [
        (definer, owner)
        for definer in _CODERS
        if (owner := directory_function_owner(db, schema, definer.name)) is not None
    ]
    if not present:
        return
    role = VISIT_CODER_ROLE
    require_directory_role(db, role)
    db.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {role}"))
    for table, columns in _reads(definer for definer, _ in present).items():
        granted = _existing_columns(db, schema, table, columns)
        db.execute(text(f"GRANT SELECT ({', '.join(granted)}) ON {schema}.{table} TO {role}"))
    allowed = f"{_ARMED} AND {_GRANTED.format(schema=schema)}"
    db.execute(text(f"DROP POLICY IF EXISTS {VISIT_CODER_READ_POLICY} ON {schema}.appointments"))
    if directory_function_owner(db, schema, CALLER_BILLS_FUNCTION) is not None:
        bills = f"(SELECT {schema}.{CALLER_BILLS_FUNCTION}())"
        allowed = f"{_ARMED} AND ({_GRANTED.format(schema=schema)} OR {bills})"
        db.execute(
            text(
                f"CREATE POLICY {VISIT_CODER_READ_POLICY} ON {schema}.appointments FOR SELECT "
                f"TO {role} USING ({_ARMED} AND {bills})"
            )
        )
    for table, columns in _CODE_VISIT.writes:
        granted = _existing_columns(db, schema, table, columns)
        db.execute(text(f"GRANT UPDATE ({', '.join(granted)}) ON {schema}.{table} TO {role}"))
        db.execute(text(f"DROP POLICY IF EXISTS {VISIT_CODER_POLICY} ON {schema}.{table}"))
        db.execute(
            text(
                f"CREATE POLICY {VISIT_CODER_POLICY} ON {schema}.{table} FOR UPDATE "
                f"TO {role} USING ({allowed}) WITH CHECK ({allowed})"
            )
        )
    for definer, owner in present:
        _own(db, schema, definer, owner)
        db.execute(text(_execute_for_caller_sql(schema, definer)))


def _own(db: Session | Connection, schema: str, definer: _Definer, owner: str) -> None:
    """Pin the function's path, then hand it to its role if someone else owns it."""
    _pin_search_path(db, schema, owner, definer)
    if owner != definer.owner:
        # A new owner must be able to create in the schema; it needs that
        # only for this one statement, so it does not keep it.
        db.execute(text(f"GRANT CREATE ON SCHEMA {schema} TO {definer.owner}"))
        db.execute(text(f"ALTER FUNCTION {definer.regprocedure(schema)} OWNER TO {definer.owner}"))
        db.execute(text(f"REVOKE CREATE ON SCHEMA {schema} FROM {definer.owner}"))


def directory_access_sql(schema: str) -> str:
    """What gives a schema at head its directory access, apart from the policies.

    The schema usage, the column grants, each function's pinned search path and
    its owner: the same end state :func:`apply_practice_directory_access`
    leaves, written out as SQL. The tenant template carries this with the
    schema placeholder for ``schema``, so a new practice gets it when the
    template is applied. The policies are not here: the template
    captures those as it captures every other policy.

    Statement order matters. The path is pinned while the function still
    belongs to whoever created it, and the owner changes last; the role holds
    ``CREATE`` on the schema only for that one statement.
    """
    statements = [f"GRANT USAGE ON SCHEMA {schema} TO {DIRECTORY_ROLE};"]
    statements.extend(
        f"GRANT SELECT ({', '.join(columns)}) ON {schema}.{table} TO {DIRECTORY_ROLE};"
        for table, columns in (*_reads(_DEFINERS).items(), *POLICY_READS)
    )
    coder = VISIT_CODER_ROLE
    statements.append(f"GRANT USAGE ON SCHEMA {schema} TO {coder};")
    statements.extend(
        f"GRANT SELECT ({', '.join(columns)}) ON {schema}.{table} TO {coder};"
        for table, columns in _reads(_CODERS).items()
    )
    statements.extend(
        f"GRANT UPDATE ({', '.join(columns)}) ON {schema}.{table} TO {coder};"
        for table, columns in _CODE_VISIT.writes
    )
    for definer in (*_DEFINERS, *_CODERS):
        function = definer.regprocedure(schema)
        statements.extend(
            [
                f"ALTER FUNCTION {function} SET search_path = pg_catalog, {schema}, pg_temp;",
                f"GRANT CREATE ON SCHEMA {schema} TO {definer.owner};",
                f"ALTER FUNCTION {function} OWNER TO {definer.owner};",
                f"REVOKE CREATE ON SCHEMA {schema} FROM {definer.owner};",
            ]
        )
    statements.extend(
        _execute_for_caller_sql(schema, definer)
        for definer in (*_DEFINERS, *_CODERS)
        if definer.execute is not None
    )
    return "\n\n".join(statements) + "\n"


def _execute_for_caller_sql(schema: str, definer: _Definer) -> str:
    """EXECUTE on the function for the role running this (the migrating user), and no one else.

    That need not be the app's user: one that differs must inherit from it or
    be granted EXECUTE itself (docs/SELF_HOSTING_HIPAA_GUIDE.md).
    Only the function's owner can grant once it owns it, and the caller holds
    that role without inheriting it, so the grant is made as the owner.
    """
    function = definer.regprocedure(schema)
    also = "".join(
        f"    GRANT EXECUTE ON FUNCTION {function} TO {role};\n" for role in definer.execute or ()
    )
    return (
        "DO $$\nDECLARE caller text := current_user;\nBEGIN\n"
        f"    SET LOCAL ROLE {definer.owner};\n"
        f"    REVOKE ALL ON FUNCTION {function} FROM PUBLIC;\n"
        f"    EXECUTE 'GRANT EXECUTE ON FUNCTION {function} TO ' || quote_ident(caller);\n"
        f"{also}"
        # Back to the caller, not RESET: a caller already under SET ROLE keeps it.
        "    EXECUTE 'SET LOCAL ROLE ' || quote_ident(caller);\n"
        "END\n$$;"
    )


def _reads(definers: Iterable[_Definer]) -> dict[str, tuple[str, ...]]:
    """Every column the functions read, one entry per table, in first-read order."""
    reads: dict[str, dict[str, None]] = {}
    for definer in definers:
        for table, columns in definer.reads:
            reads.setdefault(table, {}).update(dict.fromkeys(columns))
    return {table: tuple(columns) for table, columns in reads.items()}


def _existing_columns(
    db: Session | Connection, schema: str, table: str, columns: tuple[str, ...]
) -> list[str]:
    """Those of *columns* the table has yet.

    This pass runs mid-chain, from the revision that adds each function, and
    a column the role reads may come from a later revision — ``starts_at``,
    which ``has_patient_access`` reads under the ``patients`` policy, is one.
    The pass at head grants it.
    """
    present = set(
        db.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = :schema AND table_name = :table"
            ),
            {"schema": schema, "table": table},
        ).scalars()
    )
    return [column for column in columns if column in present]


def _pin_search_path(db: Session | Connection, schema: str, owner: str, definer: _Definer) -> None:
    """Pin the function's search path to ``pg_catalog, <schema>, pg_temp``.

    The body is fully qualified, but the row policies it runs under are not
    all its own: ``patients`` also carries ``has_patient_access``, whose body
    names ``patient_clinicians`` unqualified. Inside the function that has to
    resolve to this practice's table, or planning the read fails. The
    template can only carry ``pg_catalog, pg_temp`` (its capture does not
    rewrite a schema name in a ``SET`` clause), so each schema gets its own
    path here. ``pg_catalog`` stays first, so nothing in the schema can stand
    in for a built-in.
    """
    wanted = f"search_path=pg_catalog, {schema}, pg_temp"
    current = db.execute(
        text("SELECT proconfig FROM pg_proc WHERE oid = to_regprocedure(:fn)"),
        {"fn": definer.regprocedure(schema)},
    ).scalar()
    if current == [wanted]:
        return
    statement = text(
        f"ALTER FUNCTION {definer.regprocedure(schema)} "
        f"SET search_path = pg_catalog, {schema}, pg_temp"
    )
    if owner != definer.owner:
        db.execute(statement)
        return
    with as_directory_owner(db, schema, definer.owner):
        db.execute(statement)
