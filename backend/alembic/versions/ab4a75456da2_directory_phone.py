# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""practice_client_directory: the client's phone

Someone who schedules for the practice calls clients to book them, so the
directory returns the phone beside the email. The directory role already reads
``patients.phone`` for the claim source; the access pass grants it again here.

A function's result columns cannot change in place, so it is dropped and
created again, as its owner when that is the directory role. Idempotent.
Downgrade restores the body below.

Revision ID: ab4a75456da2
Revises: 1d885ce528ef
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

revision: str = "ab4a75456da2"
down_revision: str | Sequence[str] | None = "1d885ce528ef"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The body before this revision, kept here so the downgrade does not follow the app.
_PREVIOUS_SQL = """
    CREATE OR REPLACE FUNCTION __SCHEMA__.practice_client_directory()
    RETURNS TABLE (
        id uuid,
        first_name character varying,
        last_name character varying,
        date_of_birth date,
        email character varying,
        clinician_ids uuid[]
    )
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $$
        SELECT p.id, p.first_name, p.last_name, p.date_of_birth, p.email,
               coalesce(
                   array_agg(g.user_id ORDER BY g.user_id)
                       FILTER (WHERE g.user_id IS NOT NULL),
                   '{}'::uuid[]
               )
        FROM __SCHEMA__.patients p
        LEFT JOIN __SCHEMA__.patient_clinicians g
          ON g.patient_id = p.id
         AND (g.expires_at IS NULL OR g.expires_at > now())
        WHERE p.deleted_at IS NULL
          AND p.status <> 'pending'
          AND coalesce(current_setting('app.current_user_id', true), '') <> ''
        GROUP BY p.id
    $$
"""


def _schema(bind: Connection) -> str:
    """The schema this pass is migrating. A tenant revision always runs in one."""
    from app.db import _validate_schema_name  # noqa: PLC0415

    schema = bind.execute(text("SELECT current_schema()")).scalar()
    if not schema:
        msg = "directory_phone: no current schema to migrate"
        raise RuntimeError(msg)
    _validate_schema_name(schema)
    return str(schema)


def upgrade() -> None:
    # Imported here, not at module level: revision walkers import every
    # migration without env.py's sys.path setup (see e2b7c4f19d38).
    from app.db import DEFAULT_PRACTICE_SCHEMA  # noqa: PLC0415
    from app.db.practice_directory import (  # noqa: PLC0415
        apply_practice_directory_access,
        create_directory_function,
        drop_directory_function,
    )

    bind = op.get_bind()
    schema = _schema(bind)
    drop_directory_function(bind, schema)
    create_directory_function(bind, schema)
    if schema != DEFAULT_PRACTICE_SCHEMA:
        # The template schema carries no directory access and nothing reads it.
        apply_practice_directory_access(bind, schema)


def downgrade() -> None:
    from app.db import DEFAULT_PRACTICE_SCHEMA  # noqa: PLC0415
    from app.db.practice_directory import (  # noqa: PLC0415
        apply_practice_directory_access,
        drop_directory_function,
    )

    bind = op.get_bind()
    schema = _schema(bind)
    drop_directory_function(bind, schema)
    bind.execute(text(_PREVIOUS_SQL.replace("__SCHEMA__", schema)))
    if schema != DEFAULT_PRACTICE_SCHEMA:
        apply_practice_directory_access(bind, schema)
