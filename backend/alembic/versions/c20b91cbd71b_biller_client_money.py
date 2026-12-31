# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Billers on a client's money

Adds ``practice_billing_client(patient_id)``, owned by the practice
directory role (``app.db.practice_directory``): one live client's name and
own rate, so whoever bills for the practice can bill them without the chart.
The role reads ``patients.rate_cents`` again for it.

The ``rls_practice_billing`` arm on ``patient_charges``, ``patient_coverage``,
``patient_payment_methods`` and ``eligibility_refresh_items`` comes from the
reconcile pass that follows every revision, as the claim tables' did.

Idempotent. Downgrade drops the function, the four arms and the column grant.

Revision ID: c20b91cbd71b
Revises: 5d2b8e7a41c3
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

revision: str = "c20b91cbd71b"
down_revision: str | Sequence[str] | None = "5d2b8e7a41c3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MONEY_TABLES = (
    "patient_charges",
    "patient_coverage",
    "patient_payment_methods",
    "eligibility_refresh_items",
)


def _schema(bind: Connection) -> str:
    """The schema this pass is migrating. A tenant revision always runs in one."""
    from app.db import _validate_schema_name  # noqa: PLC0415

    schema = bind.execute(text("SELECT current_schema()")).scalar()
    if not schema:
        msg = "biller_client_money: no current schema to migrate"
        raise RuntimeError(msg)
    _validate_schema_name(schema)
    return str(schema)


def upgrade() -> None:
    # Imported here, not at module level: revision walkers import every
    # migration without env.py's sys.path setup (see e2b7c4f19d38).
    from app.db import DEFAULT_PRACTICE_SCHEMA  # noqa: PLC0415
    from app.db.practice_directory import (  # noqa: PLC0415
        apply_practice_directory_access,
        create_billing_client_function,
    )

    bind = op.get_bind()
    schema = _schema(bind)
    create_billing_client_function(bind, schema)
    if schema != DEFAULT_PRACTICE_SCHEMA:
        # The template schema carries no policies and nothing reads it.
        apply_practice_directory_access(bind, schema)


def downgrade() -> None:
    from app.db.practice_directory import (  # noqa: PLC0415
        DIRECTORY_ROLE,
        drop_billing_client_function,
    )

    bind = op.get_bind()
    schema = _schema(bind)
    drop_billing_client_function(bind, schema)
    for name in _MONEY_TABLES:
        bind.execute(text(f"DROP POLICY IF EXISTS rls_practice_billing ON {schema}.{name}"))
    role = bind.execute(
        text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": DIRECTORY_ROLE}
    ).scalar()
    if role:
        op.execute(f"REVOKE SELECT (rate_cents) ON patients FROM {DIRECTORY_ROLE}")  # noqa: S608 — constants
