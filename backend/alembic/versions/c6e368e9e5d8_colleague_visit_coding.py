# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""appointments: a colleague's signature or unlock writes the visit's codes

Adds ``practice_code_visit``, owned by the directory role, which writes the
visit's billing columns for its own clinician or a colleague holding a live
grant on the client (``app.claims.visit_coding``). The role gets UPDATE on
those columns only, under a write policy admitting only a granted client.

Then it codes what the writer missed until now, as ``f68be61ba242`` did: each
signed, reviewed, unclaimed visit still coded by its booking, and each
note-coded visit whose note is unlocked again is marked reopened. A second run
changes nothing. Downgrade drops the function, the policy and the grants.

Revision ID: c6e368e9e5d8
Revises: b7e2c5a9d314
Create Date: 2026-12-26
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from alembic import op
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.engine import Connection

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]

revision: str = "c6e368e9e5d8"
down_revision: str | Sequence[str] | None = "b7e2c5a9d314"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")


def _schema(bind: Connection) -> str:
    """The schema this pass is migrating. A tenant revision always runs in one."""
    from app.db import _validate_schema_name  # noqa: PLC0415

    schema = bind.execute(text("SELECT current_schema()")).scalar()
    if not schema:
        msg = "colleague_visit_coding: no current schema to migrate"
        raise RuntimeError(msg)
    _validate_schema_name(schema)
    return str(schema)


def upgrade() -> None:
    # Imported here, not at module level: revision walkers import every
    # migration without env.py's sys.path setup (see e2b7c4f19d38).
    from app.claims.visit_code_backfill import (  # noqa: PLC0415
        code_signed_visits,
        past_row_policies,
        reopen_unlocked_visits,
    )
    from app.db import DEFAULT_PRACTICE_SCHEMA  # noqa: PLC0415
    from app.db.practice_directory import apply_practice_directory_access  # noqa: PLC0415
    from app.db.practice_directory_functions import create_code_visit_function  # noqa: PLC0415

    bind = op.get_bind()
    schema = _schema(bind)
    create_code_visit_function(bind, schema)
    if schema != DEFAULT_PRACTICE_SCHEMA:
        # The template schema carries no directory access and nothing reads it.
        apply_practice_directory_access(bind, schema)
    with past_row_policies(bind, schema):
        coded = code_signed_visits(bind)
        reopened = reopen_unlocked_visits(bind)
    logger.info("colleague_visit_coding: coded %d visits, reopened %d", coded, reopened)


def downgrade() -> None:
    from app.db.practice_directory import (  # noqa: PLC0415
        DIRECTORY_ROLE,
        DIRECTORY_WRITE_POLICY,
    )
    from app.db.practice_directory_functions import drop_code_visit_function  # noqa: PLC0415

    bind = op.get_bind()
    schema = _schema(bind)
    drop_code_visit_function(bind, schema)
    bind.execute(text(f"DROP POLICY IF EXISTS {DIRECTORY_WRITE_POLICY} ON {schema}.appointments"))
    if bind.execute(
        text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": DIRECTORY_ROLE}
    ).first():
        bind.execute(text(f"REVOKE UPDATE ON {schema}.appointments FROM {DIRECTORY_ROLE}"))
        # No other directory function reads it.
        revoke = f"REVOKE SELECT (session_id) ON {schema}.appointments FROM {DIRECTORY_ROLE}"  # noqa: S608 — validated
        bind.execute(text(revoke))
