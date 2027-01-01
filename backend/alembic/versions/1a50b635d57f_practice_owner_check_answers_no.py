# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The practice-owner test answers no instead of raising; practice_billing_client EXECUTE narrowed

Row policies, the audit owner read and the ``client_merges`` guard asked "is the
armed user this practice's owner?" by matching every practice's schema through
``to_regclass``. That raises "permission denied for schema" for a reader without
USAGE on another practice's schema, as soon as the table has a row. They now call
``platform.armed_user_owns_practice`` (platform revision ``957a137299af``), which
answers false instead. Who may read or write what is unchanged.

This revision moves the two pieces the template captures outside its row-level
security section, on every schema including the template: the audit owner read
and the merge guard. The policies in that section are set by the pass that runs
after every migrate. It also runs the directory access pass over each practice
schema, which now revokes PUBLIC EXECUTE on ``practice_billing_client`` and grants
it to the role running the pass, as ``1d885ce528ef`` did for
``practice_code_visit``.

Downgrade puts back the audit read's ``to_regclass`` test and PUBLIC's EXECUTE. The
merge guard keeps the new test, which answers as the old one did wherever the old
one did not raise, so the platform function stays until the guard is rebuilt.

Revision ID: 1a50b635d57f
Revises: d4e1b7a93c52
Create Date: 2027-01-01
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.engine import Connection

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]

revision: str = "1a50b635d57f"
down_revision: str | Sequence[str] | None = "d4e1b7a93c52"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY_NAME = "rls_audit_owner_client_read"
_ME = "current_setting('app.current_user_id', true)"


def owner_client_read_using(schema: str) -> str:
    """The audit owner read's USING clause for ``schema``, a validated current_schema()."""
    from app.db.rls_inference.practice_owner import practice_owner_sql  # noqa: PLC0415

    return (
        "patient_id IS NOT NULL "
        f"AND {schema}.has_patient_access(patient_id, {_ME}) "
        f"AND {practice_owner_sql(f'{schema}.audit_logs')}"
    )


def _schemas(bind: Connection) -> tuple[str, str | None]:
    """This pass's schema, and the same again unless it is the template schema."""
    from app.db import DEFAULT_PRACTICE_SCHEMA, _validate_schema_name  # noqa: PLC0415

    schema = bind.execute(text("SELECT current_schema()")).scalar()
    if not schema:
        msg = "practice_owner_check_answers_no: no current schema to migrate"
        raise RuntimeError(msg)
    _validate_schema_name(schema)
    # The template schema carries no directory access and nothing calls it.
    return str(schema), None if schema == DEFAULT_PRACTICE_SCHEMA else str(schema)


def upgrade() -> None:
    # Imported here, not at module level: revision walkers import every
    # migration without env.py's sys.path setup (see e2b7c4f19d38).
    from app.db.practice_directory import apply_practice_directory_access  # noqa: PLC0415
    from app.db.rls_inference.client_merge import merge_guard_statements  # noqa: PLC0415

    bind = op.get_bind()
    schema, practice = _schemas(bind)
    op.execute(f"DROP POLICY IF EXISTS {POLICY_NAME} ON {schema}.audit_logs")
    op.execute(
        f"CREATE POLICY {POLICY_NAME} ON {schema}.audit_logs "
        f"FOR SELECT USING ({owner_client_read_using(schema)})"
    )
    for statement in merge_guard_statements(schema):
        op.execute(statement)
    if practice:
        apply_practice_directory_access(bind, practice)


def downgrade() -> None:
    from app.db.practice_directory import DIRECTORY_ROLE  # noqa: PLC0415
    from app.db.practice_directory_definitions import BILLING_CLIENT_FUNCTION  # noqa: PLC0415
    from app.db.practice_directory_functions import directory_function_owner  # noqa: PLC0415

    bind = op.get_bind()
    schema, practice = _schemas(bind)
    op.execute(f"DROP POLICY IF EXISTS {POLICY_NAME} ON {schema}.audit_logs")
    op.execute(
        f"CREATE POLICY {POLICY_NAME} ON {schema}.audit_logs FOR SELECT USING ("  # noqa: S608
        f"patient_id IS NOT NULL AND {schema}.has_patient_access(patient_id, {_ME}) "
        f"AND EXISTS (SELECT 1 FROM platform.practices p WHERE p.owner_user_id::text = {_ME} "
        f"AND to_regclass(p.schema_name || '.audit_logs') = '{schema}.audit_logs'::regclass))"
    )
    if practice is None:
        return
    if directory_function_owner(bind, practice, BILLING_CLIENT_FUNCTION) != DIRECTORY_ROLE:
        return
    caller = bind.execute(text("SELECT quote_ident(current_user)")).scalar()
    function = f"{practice}.{BILLING_CLIENT_FUNCTION}(uuid)"
    # Only the owner can change the ACL; the caller holds its role without inheriting it.
    bind.execute(text(f"SET LOCAL ROLE {DIRECTORY_ROLE}"))
    bind.execute(text(f"GRANT EXECUTE ON FUNCTION {function} TO PUBLIC"))
    bind.execute(text(f"REVOKE EXECUTE ON FUNCTION {function} FROM {caller}"))
    bind.execute(text(f"SET LOCAL ROLE {caller}"))
