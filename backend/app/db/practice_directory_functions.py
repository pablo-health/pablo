# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from sqlalchemy import text

from .practice_directory_definitions import (
    _BILL_VISIT_CODES,
    _BILLING_CLIENT,
    _CALENDAR,
    _CALLER_BILLS,
    _CLAIM_SOURCE,
    _CODE_VISIT,
    _CODERS,
    _DEFINERS,
    _DIRECTORY,
    _ENROLLMENT,
    _OUTSIDE_APPOINTMENT,
    _SCHEMA,
    _STAFF_GUARD,
    _SUMMARY,
    _VISIT_CODES,
    DIRECTORY_FUNCTION,
    DIRECTORY_ROLE,
    DIRECTORY_ROLE_DOC,
    _Definer,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Connection
    from sqlalchemy.orm import Session


def create_directory_function_sql(schema: str) -> str:
    """The directory function, qualified to ``schema``.

    Every reference is schema-qualified and the search path is pinned, so
    nothing a caller puts on its own path can stand in for a table. It is
    created pinned to ``pg_catalog, pg_temp`` because that is what the
    template can carry: the capture rewrites ``practice.`` qualifiers for each
    new schema, and would not rewrite a schema name inside a ``SET
    search_path`` clause. :func:`apply_practice_directory_access` then pins
    each schema's own copy to ``pg_catalog, <schema>, pg_temp``.

    A session with no clinician armed gets nothing. That is the portal's
    patient principal and any unarmed job — the same principals the
    ``patients`` insert policy refuses.
    """
    return _DIRECTORY.sql.replace(_SCHEMA, schema)


def outside_appointment_function_sql(schema: str) -> str:
    """The outside-appointment lookup, qualified to ``schema``; see above."""
    return _OUTSIDE_APPOINTMENT.sql.replace(_SCHEMA, schema)


def directory_function_owner(
    db: Session | Connection, schema: str, function: str = DIRECTORY_FUNCTION
) -> str | None:
    """Who owns this schema's function, or ``None`` when it has none."""
    owner: str | None = db.execute(
        text("SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE oid = to_regprocedure(:fn)"),
        {"fn": _definer(function).regprocedure(schema)},
    ).scalar()
    return owner


def create_directory_function(db: Session | Connection, schema: str) -> None:
    """Create this schema's directory function, unless the directory role already owns it.

    A schema built from the template already has it, owned by the role, and
    a re-walk of the chain over such a schema must not try to replace a
    function the migrator no longer owns. A later revision that changes the
    body replaces it inside :func:`as_directory_owner` instead.
    """
    _create(db, schema, _DIRECTORY)


def create_outside_appointment_function(db: Session | Connection, schema: str) -> None:
    """Create this schema's outside-appointment lookup; the same rules as the directory's."""
    _create(db, schema, _OUTSIDE_APPOINTMENT)


def create_claim_source_function(db: Session | Connection, schema: str) -> None:
    """Create this schema's claim source; the same rules as the directory's.

    Its body is checked when called, not here: an earlier revision in a fresh
    walk creates it before the visit columns it reads exist.
    """
    checks = db.execute(text("SELECT current_setting('check_function_bodies')")).scalar()
    db.execute(text("SELECT set_config('check_function_bodies', 'off', true)"))
    try:
        _create(db, schema, _CLAIM_SOURCE)
    finally:
        db.execute(text("SELECT set_config('check_function_bodies', :v, true)"), {"v": checks})


def create_enrollment_function(db: Session | Connection, schema: str) -> None:
    """Create this schema's enrollment lookup; the same rules as the directory's."""
    _create(db, schema, _ENROLLMENT)


def create_billing_client_function(db: Session | Connection, schema: str) -> None:
    """Create this schema's billing read of one client; the same rules as the directory's."""
    _create(db, schema, _BILLING_CLIENT)


def create_practice_overview_functions(db: Session | Connection, schema: str) -> None:
    """Create this schema's practice calendar and clinician summary; the same rules."""
    _create(db, schema, _CALENDAR)
    _create(db, schema, _SUMMARY)


def create_staff_guard_function(db: Session | Connection, schema: str) -> None:
    """Create this schema's practice_staff guard; the same rules as the directory's."""
    _create(db, schema, _STAFF_GUARD)


def create_code_visit_function(db: Session | Connection, schema: str) -> None:
    """Create this schema's visit coder; the same rules as the directory's."""
    _create(db, schema, _CODE_VISIT)


#: Someone who bills setting a colleague's visit codes: the bills check first, the writer last.
_BILLED_CODES = (_CALLER_BILLS, _VISIT_CODES, _BILL_VISIT_CODES)


def create_billed_codes_functions(db: Session | Connection, schema: str) -> None:
    """Create this schema's bills check, biller read and biller writer; the same rules."""
    for definer in _BILLED_CODES:
        _create(db, schema, definer)


def _create(db: Session | Connection, schema: str, definer: _Definer) -> None:
    if directory_function_owner(db, schema, definer.name) == definer.owner:
        return
    # A revision mid-chain creates the head body, which may read a column a later
    # revision adds (as ``_existing_columns`` allows for grants): defer the check to the call.
    checks = db.execute(text("SELECT current_setting('check_function_bodies')")).scalar_one()
    db.execute(text("SELECT set_config('check_function_bodies', 'off', true)"))
    db.execute(text(definer.sql.replace(_SCHEMA, schema)))
    db.execute(text("SELECT set_config('check_function_bodies', :on, true)"), {"on": checks})


def drop_directory_function(db: Session | Connection, schema: str) -> None:
    """Drop this schema's directory function, as its owner when that is the role."""
    _drop(db, schema, _DIRECTORY)


def drop_outside_appointment_function(db: Session | Connection, schema: str) -> None:
    """Drop this schema's outside-appointment lookup, as its owner when that is the role."""
    _drop(db, schema, _OUTSIDE_APPOINTMENT)


def drop_claim_source_function(db: Session | Connection, schema: str) -> None:
    """Drop this schema's claim source, as its owner when that is the role."""
    _drop(db, schema, _CLAIM_SOURCE)


def drop_enrollment_function(db: Session | Connection, schema: str) -> None:
    """Drop this schema's enrollment lookup, as its owner when that is the role."""
    _drop(db, schema, _ENROLLMENT)


def drop_billing_client_function(db: Session | Connection, schema: str) -> None:
    """Drop this schema's billing read of one client, as its owner."""
    _drop(db, schema, _BILLING_CLIENT)


def drop_practice_overview_functions(db: Session | Connection, schema: str) -> None:
    """Drop this schema's practice calendar and clinician summary, as their owner."""
    _drop(db, schema, _CALENDAR)
    _drop(db, schema, _SUMMARY)


def drop_staff_guard_function(db: Session | Connection, schema: str) -> None:
    """Drop this schema's practice_staff guard, as its owner when that is the role."""
    _drop(db, schema, _STAFF_GUARD)


def drop_code_visit_function(db: Session | Connection, schema: str) -> None:
    """Drop this schema's visit coder, as its owner when that is the role."""
    _drop(db, schema, _CODE_VISIT)


def drop_billed_codes_functions(db: Session | Connection, schema: str) -> None:
    """Drop this schema's biller writer, biller read and bills check, each as its owner."""
    for definer in reversed(_BILLED_CODES):
        _drop(db, schema, definer)


def _drop(db: Session | Connection, schema: str, definer: _Definer) -> None:
    statement = text(f"DROP FUNCTION IF EXISTS {definer.regprocedure(schema)}")
    if directory_function_owner(db, schema, definer.name) != definer.owner:
        db.execute(statement)
        return
    with as_directory_owner(db, schema, definer.owner):
        db.execute(statement)


@contextmanager
def as_directory_owner(
    db: Session | Connection, schema: str, role: str = DIRECTORY_ROLE
) -> Iterator[None]:
    """Run statements as a definer role, for replacing or dropping its function.

    The role needs ``CREATE`` on the schema to replace a function there; it
    has it only while this block runs.
    """
    require_directory_role(db, role)
    db.execute(text(f"GRANT CREATE ON SCHEMA {schema} TO {role}"))
    # LOCAL: the role ends with the transaction, whatever the caller does next.
    db.execute(text(f"SET LOCAL ROLE {role}"))
    try:
        yield
    finally:
        db.execute(text("RESET ROLE"))
        db.execute(text(f"REVOKE CREATE ON SCHEMA {schema} FROM {role}"))


def require_directory_role(db: Session | Connection, role: str = DIRECTORY_ROLE) -> None:
    """Fail with the fix if a definer role is missing or cannot be assumed.

    Provisioning calls this before it applies the template's row-level
    security section, which names the roles: Postgres' own "role does not
    exist" would name neither the cause nor the remedy.
    """
    ready = db.execute(
        text("SELECT pg_has_role(current_user, :role, 'SET') FROM pg_roles WHERE rolname = :role"),
        {"role": role},
    ).scalar()
    if not ready:
        msg = (
            f"The database role {role} is missing, or the role Pablo connects "
            f"as cannot SET ROLE to it. Run the platform migrations, or create it by "
            f"hand: see {DIRECTORY_ROLE_DOC}."
        )
        raise RuntimeError(msg)


def _definer(function: str) -> _Definer:
    return next(d for d in (*_DEFINERS, *_CODERS) if d.name == function)
