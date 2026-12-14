# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The practice calendar and a per-clinician summary, for the owner and admins

Adds ``practice_calendar(start, end)`` and
``practice_clinician_summary(start, end, stale_before)``, owned by the
practice directory role (``app.db.practice_directory``). The access pass
grants the role the columns they read and adds its read policy to the tables
it did not read before: notes, therapy_sessions, claims, claim_lines and
patient_charges.

Additive only, and idempotent. Downgrade drops both functions as their owner,
takes back the role's grants on every table they read and its policy on the
five new ones, then re-runs the access pass, which grants again only what the
remaining functions read.

Revision ID: eefb3853e0bb
Revises: a9d4e7c2f163
Create Date: 2026-12-14
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.engine import Connection

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]

revision: str = "eefb3853e0bb"
down_revision: str | Sequence[str] | None = "a9d4e7c2f163"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The tables only these two functions read, and those they share with the others.
_NEW_TABLES = ("notes", "therapy_sessions", "claims", "claim_lines", "patient_charges")
_SHARED_TABLES = ("appointments", "patients", "patient_clinicians")


def _schema(bind: Connection) -> str:
    """The schema this pass is migrating. A tenant revision always runs in one."""
    from app.db import _validate_schema_name  # noqa: PLC0415

    schema = bind.execute(text("SELECT current_schema()")).scalar()
    if not schema:
        msg = "practice_calendar_and_summary: no current schema to migrate"
        raise RuntimeError(msg)
    _validate_schema_name(schema)
    return str(schema)


def upgrade() -> None:
    # Imported here, not at module level: revision walkers import every
    # migration without env.py's sys.path setup (see e2b7c4f19d38).
    from app.db import DEFAULT_PRACTICE_SCHEMA  # noqa: PLC0415
    from app.db.practice_directory import (  # noqa: PLC0415
        apply_practice_directory_access,
        create_practice_overview_functions,
    )

    bind = op.get_bind()
    schema = _schema(bind)
    create_practice_overview_functions(bind, schema)
    if schema != DEFAULT_PRACTICE_SCHEMA:
        # The template schema carries no policies and nothing reads it.
        apply_practice_directory_access(bind, schema)


def downgrade() -> None:
    from app.db import DEFAULT_PRACTICE_SCHEMA  # noqa: PLC0415
    from app.db.practice_directory import (  # noqa: PLC0415
        DIRECTORY_POLICY,
        DIRECTORY_ROLE,
        apply_practice_directory_access,
        drop_practice_overview_functions,
    )

    bind = op.get_bind()
    schema = _schema(bind)
    drop_practice_overview_functions(bind, schema)
    if schema == DEFAULT_PRACTICE_SCHEMA:
        return
    for table in _NEW_TABLES:
        bind.execute(text(f"DROP POLICY IF EXISTS {DIRECTORY_POLICY} ON {schema}.{table}"))
    # Revoking the table takes its column grants with it; the pass re-grants the rest.
    for table in (*_NEW_TABLES, *_SHARED_TABLES):
        bind.execute(text(f"REVOKE SELECT ON {schema}.{table} FROM {DIRECTORY_ROLE}"))  # noqa: S608
    apply_practice_directory_access(bind, schema)
