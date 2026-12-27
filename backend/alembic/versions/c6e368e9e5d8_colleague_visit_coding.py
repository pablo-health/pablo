# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""appointments: a colleague's signature or unlock writes the visit's codes

Adds ``practice_code_visit``, owned by ``pablo_visit_coder`` (made on the
platform chain by ``91d86b57775e``), which writes the visit's billing columns
for its own clinician or a colleague holding a live grant on the client
(``app.claims.visit_coding``). The role gets UPDATE on those columns only,
under a write policy admitting only a granted client, and SELECT on the
columns the function and the tables' own policies read. The directory role
gets nothing.

Then it codes what the writer missed until now, as ``f68be61ba242`` did: each
signed, reviewed, unclaimed visit still coded by its booking, and each
note-coded visit whose note is unlocked again is marked reopened. A second run
changes nothing. Downgrade drops the function, the policy and the role's grants
here; the platform revision's downgrade drops the role.

Revision ID: c6e368e9e5d8
Revises: e3a7c41b9d62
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
down_revision: str | Sequence[str] | None = "e3a7c41b9d62"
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
    from app.db.practice_directory import VISIT_CODER_POLICY, VISIT_CODER_ROLE  # noqa: PLC0415
    from app.db.practice_directory_functions import drop_code_visit_function  # noqa: PLC0415

    bind = op.get_bind()
    schema = _schema(bind)
    drop_code_visit_function(bind, schema)
    bind.execute(text(f"DROP POLICY IF EXISTS {VISIT_CODER_POLICY} ON {schema}.appointments"))
    if bind.execute(
        text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": VISIT_CODER_ROLE}
    ).first():
        # Revoking on the table revokes the column grants too.
        tables = f"{schema}.appointments, {schema}.patient_clinicians, {schema}.patients"
        bind.execute(text(f"REVOKE ALL ON {tables} FROM {VISIT_CODER_ROLE}"))
        bind.execute(text(f"REVOKE USAGE ON SCHEMA {schema} FROM {VISIT_CODER_ROLE}"))
