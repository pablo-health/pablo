# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""clinician_calendar_visibility, and the covering link on appointments

``clinician_calendar_visibility`` holds how much of colleagues' calendars each
clinician sees; no row is ``availability``, so nothing is backfilled. It is
registered not-row-scoped, like ``practice_admins``.

The guard trigger keeps a covering clinician's write to a colleague's visit to
setting ``session_id`` on an unlinked one (``app.db.rls_inference.covering_link``).
Its policy is planner-owned and lands with the reconcile pass after migrate.

Idempotent, like every revision in this chain: it is fanned out once per
practice schema.

Revision ID: deae51a943e3
Revises: f68be61ba242
Create Date: 2026-12-25
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.engine import Connection

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]

revision: str = "deae51a943e3"
down_revision: str | Sequence[str] | None = "f68be61ba242"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _schema(bind: Connection) -> str:
    """The schema this pass is migrating. A tenant revision always runs in one."""
    from app.db import _validate_schema_name  # noqa: PLC0415

    schema = bind.execute(text("SELECT current_schema()")).scalar()
    if not schema:
        msg = "clinician_calendar_visibility: no current schema to migrate"
        raise RuntimeError(msg)
    _validate_schema_name(schema)
    return str(schema)


def upgrade() -> None:
    # Imported here, not at module level: revision walkers import every
    # migration without env.py's sys.path setup (see e2b7c4f19d38).
    from app.db.rls_inference.covering_link import guard_statements  # noqa: PLC0415

    bind = op.get_bind()
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS clinician_calendar_visibility (
            user_id    UUID        PRIMARY KEY,
            level      TEXT        NOT NULL,
            granted_by UUID        NOT NULL,
            granted_at TIMESTAMPTZ NOT NULL,
            CONSTRAINT ck_clinician_calendar_visibility_level
                CHECK (level IN ('off', 'availability', 'full'))
        );
        """
    )
    for statement in guard_statements(_schema(bind)):
        bind.execute(text(statement))


def downgrade() -> None:
    from app.db.rls_inference.covering_link import POLICY, drop_guard_statements  # noqa: PLC0415

    bind = op.get_bind()
    schema = _schema(bind)
    bind.execute(text(f"DROP POLICY IF EXISTS {POLICY} ON {schema}.appointments"))
    for statement in drop_guard_statements(schema):
        bind.execute(text(statement))
    op.execute("DROP TABLE IF EXISTS clinician_calendar_visibility")
