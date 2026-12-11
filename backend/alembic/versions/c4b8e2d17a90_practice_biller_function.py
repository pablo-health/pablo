# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""is_practice_biller: whether a user may bill for the practice, in SQL

The practice owner (``platform.practices.owner_user_id`` for the practice whose
schema holds this function) or a practice admin: the same test
``billing_access.can_bill`` makes, and the one ``rls_group_session_access``
already makes on ``group_sessions``. The ``rls_practice_billing`` policies on
``claims``, ``claim_lines`` and ``claim_events`` call it; they come from the
template pass after the chain.

A ``RETURN`` body is bound to this schema's tables when it is created, so it
answers the same whatever the caller's search_path.

Revision ID: c4b8e2d17a90
Revises: a9d4e7c2f163
Create Date: 2026-12-11
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "c4b8e2d17a90"
down_revision: str | Sequence[str] | None = "a9d4e7c2f163"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _current_schema() -> str:
    return op.get_bind().execute(text("SELECT current_schema()")).scalar_one()


def upgrade() -> None:
    schema = _current_schema()
    op.execute(
        f"CREATE OR REPLACE FUNCTION {schema}.is_practice_biller("  # noqa: S608
        "p_user_id character varying) RETURNS boolean LANGUAGE sql STABLE "
        f"RETURN EXISTS (SELECT 1 FROM {schema}.practice_admins pa "
        "WHERE pa.user_id::text = p_user_id) "
        "OR EXISTS (SELECT 1 FROM platform.practices p "
        "WHERE p.owner_user_id::text = p_user_id "
        "AND to_regclass(p.schema_name || '.practice_admins') = "
        f"'{schema}.practice_admins'::regclass)"
    )


def downgrade() -> None:
    schema = _current_schema()
    for table in ("claims", "claim_lines", "claim_events"):
        op.execute(f"DROP POLICY IF EXISTS rls_practice_billing ON {schema}.{table}")
    op.execute(f"DROP FUNCTION IF EXISTS {schema}.is_practice_biller(character varying)")
