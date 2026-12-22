# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Staff members and per-practice roles

``practice_staff`` marks a member as staff rather than a clinician (no row is
a clinician, so nothing is backfilled). ``practice_member_roles`` holds the
per-practice roles each member was granted. Both are registered
not-row-scoped, like ``practice_admins``; the directory role reads
``practice_member_roles(user_id, role)`` for the policies that will name it.

A trigger on every column that names a clinician refuses a staff member
(``app.db.staff_guards``), and ``practice_staff_guard``, owned by the
directory role, refuses to make staff of a member who holds a client or a
future visit.

Idempotent, like every revision in this chain: it is fanned out once per
practice schema.

Revision ID: 5a9ed2006896
Revises: b8d41e7c2a95
Create Date: 2026-12-22
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.engine import Connection

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]

revision: str = "5a9ed2006896"
down_revision: str | Sequence[str] | None = "b8d41e7c2a95"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _schema(bind: Connection) -> str:
    """The schema this pass is migrating. A tenant revision always runs in one."""
    from app.db import _validate_schema_name  # noqa: PLC0415

    schema = bind.execute(text("SELECT current_schema()")).scalar()
    if not schema:
        msg = "staff_members_and_practice_roles: no current schema to migrate"
        raise RuntimeError(msg)
    _validate_schema_name(schema)
    return str(schema)


def upgrade() -> None:
    # Imported here, not at module level: revision walkers import every
    # migration without env.py's sys.path setup (see e2b7c4f19d38).
    from app.db import DEFAULT_PRACTICE_SCHEMA  # noqa: PLC0415
    from app.db.practice_directory import apply_practice_directory_access  # noqa: PLC0415
    from app.db.practice_directory_functions import create_staff_guard_function  # noqa: PLC0415
    from app.db.staff_guards import guard_statements  # noqa: PLC0415

    bind = op.get_bind()
    schema = _schema(bind)
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS practice_staff (
            user_id UUID        PRIMARY KEY,
            made_by UUID        NOT NULL,
            made_at TIMESTAMPTZ NOT NULL
        );
        CREATE TABLE IF NOT EXISTS practice_member_roles (
            user_id    UUID        NOT NULL,
            role       TEXT        NOT NULL,
            granted_by UUID        NOT NULL,
            granted_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (user_id, role)
        );
        """
    )
    for statement in guard_statements(schema):
        bind.execute(text(statement))
    create_staff_guard_function(bind, schema)
    bind.execute(text(f"DROP TRIGGER IF EXISTS practice_staff_guard ON {schema}.practice_staff"))
    bind.execute(
        text(
            f"CREATE TRIGGER practice_staff_guard BEFORE INSERT OR UPDATE OF user_id "
            f"ON {schema}.practice_staff "
            f"FOR EACH ROW EXECUTE FUNCTION {schema}.practice_staff_guard()"
        )
    )
    if schema != DEFAULT_PRACTICE_SCHEMA:
        # The template schema carries no directory access and nothing reads it.
        apply_practice_directory_access(bind, schema)


def downgrade() -> None:
    from app.db.practice_directory_functions import drop_staff_guard_function  # noqa: PLC0415
    from app.db.staff_guards import drop_guard_statements  # noqa: PLC0415

    bind = op.get_bind()
    schema = _schema(bind)
    for statement in drop_guard_statements(schema):
        bind.execute(text(statement))
    bind.execute(text(f"DROP TRIGGER IF EXISTS practice_staff_guard ON {schema}.practice_staff"))
    drop_staff_guard_function(bind, schema)
    op.execute("DROP TABLE IF EXISTS practice_member_roles; DROP TABLE IF EXISTS practice_staff;")
