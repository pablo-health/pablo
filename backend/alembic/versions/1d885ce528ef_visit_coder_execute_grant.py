# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""practice_code_visit: EXECUTE for the application's role, not PUBLIC

The function was created with PostgreSQL's default ACL, so any role with
USAGE on a practice schema could call it. The access pass now revokes PUBLIC
and grants EXECUTE to the role it runs as, which owns the tables; this runs
that pass over each existing practice. Downgrade gives PUBLIC its EXECUTE back
and takes the role's grant away, the ACL the function had before.

Revision ID: 1d885ce528ef
Revises: c6e368e9e5d8
Create Date: 2026-12-30
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.engine import Connection

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]

revision: str = "1d885ce528ef"
down_revision: str | Sequence[str] | None = "c6e368e9e5d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _practice_schema(bind: Connection) -> str | None:
    """The practice schema this pass migrates, or ``None`` for the template schema."""
    from app.db import DEFAULT_PRACTICE_SCHEMA, _validate_schema_name  # noqa: PLC0415

    schema = bind.execute(text("SELECT current_schema()")).scalar()
    if not schema:
        msg = "visit_coder_execute_grant: no current schema to migrate"
        raise RuntimeError(msg)
    _validate_schema_name(schema)
    # The template schema carries no directory access and nothing calls it.
    return None if schema == DEFAULT_PRACTICE_SCHEMA else str(schema)


def upgrade() -> None:
    # Imported here, not at module level: revision walkers import every
    # migration without env.py's sys.path setup (see e2b7c4f19d38).
    from app.db.practice_directory import apply_practice_directory_access  # noqa: PLC0415

    bind = op.get_bind()
    if schema := _practice_schema(bind):
        apply_practice_directory_access(bind, schema)


def downgrade() -> None:
    from app.db.practice_directory import VISIT_CODER_ROLE  # noqa: PLC0415
    from app.db.practice_directory_definitions import CODE_VISIT_FUNCTION  # noqa: PLC0415
    from app.db.practice_directory_functions import directory_function_owner  # noqa: PLC0415

    bind = op.get_bind()
    schema = _practice_schema(bind)
    if schema is None:
        return
    if directory_function_owner(bind, schema, CODE_VISIT_FUNCTION) != VISIT_CODER_ROLE:
        return
    caller = bind.execute(text("SELECT quote_ident(current_user)")).scalar()
    function = f"{schema}.{CODE_VISIT_FUNCTION}"
    # Only the owner can change the ACL; the caller holds its role without inheriting it.
    bind.execute(text(f"SET LOCAL ROLE {VISIT_CODER_ROLE}"))
    bind.execute(text(f"GRANT EXECUTE ON FUNCTION {function} TO PUBLIC"))
    bind.execute(text(f"REVOKE EXECUTE ON FUNCTION {function} FROM {caller}"))
    bind.execute(text(f"SET LOCAL ROLE {caller}"))
