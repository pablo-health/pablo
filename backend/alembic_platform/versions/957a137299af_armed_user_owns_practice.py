# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""platform.armed_user_owns_practice(regclass): the row policies' practice-owner test

True only when the armed user (``app.current_user_id``) is the recorded owner of
the practice whose schema holds the given table. False for an unarmed session,
an empty or malformed setting, a practice with no owner, a table or schema that
does not exist, and a schema the caller has no USAGE on. It never raises.

The test it replaces matched each practice's schema by name through
``to_regclass``, which raises "permission denied for schema" for a schema the
reader cannot use, and ran once for every practice. This one reads the table's
schema from the catalog, which needs no USAGE, and finds that one practice by
its unique schema name.

Its search_path is pinned to ``pg_catalog, pg_temp`` and it names its table in
full, so nothing on the caller's path can stand in for an object or an operator it
uses. A quoted body rather than a SQL-standard one: a standard body records a
dependency on ``practices.owner_user_id``, and an older tenant revision's
downgrade changes that column's type. SECURITY INVOKER: every role that evaluates
the policies already reads ``platform.practices``.

Downgrade drops it, so the tenant chain must be downgraded first.

Revision ID: 957a137299af
Revises: 91d86b57775e
Create Date: 2027-01-01
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]

revision: str = "957a137299af"
down_revision: str | Sequence[str] | None = "91d86b57775e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CREATE_SQL = """
CREATE OR REPLACE FUNCTION platform.armed_user_owns_practice(rel regclass)
RETURNS boolean
LANGUAGE sql STABLE PARALLEL SAFE
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT EXISTS (
        SELECT 1 FROM platform.practices p
        WHERE p.owner_user_id::text = nullif(current_setting('app.current_user_id', true), '')
          AND p.schema_name::text = (
              SELECT n.nspname::text
              FROM pg_catalog.pg_class c
              JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
              WHERE c.oid = rel
          )
    )
$$
"""


def upgrade() -> None:
    op.execute(CREATE_SQL)


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS platform.armed_user_owns_practice(regclass)")
