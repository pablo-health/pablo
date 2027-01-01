# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""appointments: someone who bills sets a colleague's visit codes

Adds three functions (``app.db.practice_directory_billing``). The directory role owns
``practice_caller_bills()``, whether the armed caller is the practice's owner, an admin
or a member holding the biller role, and ``practice_visit_codes(uuid)``, one visit's
codes and whose it is. The visit coder owns ``practice_bill_visit_codes(...)``, which
sets the codes by hand for a caller who bills and refuses anyone else.

The access pass then gives the visit coder a read of every visit for a caller who bills,
and widens its write policy from a granted client to a granted client or a caller who
bills. ``practice_code_visit`` keeps its own test of who may write. No table grant
changes: every column read or written is granted already.

Downgrade drops both policies and the functions, then runs the pass again, which puts
the write policy back as it was.

Revision ID: 1cdd5616ef8e
Revises: f4da99702a7c
Create Date: 2027-01-01
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.engine import Connection

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]

revision: str = "1cdd5616ef8e"
down_revision: str | Sequence[str] | None = "f4da99702a7c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _schemas(bind: Connection) -> tuple[str, str | None]:
    """This pass's schema, and the same again unless it is the template schema."""
    from app.db import DEFAULT_PRACTICE_SCHEMA, _validate_schema_name  # noqa: PLC0415

    schema = bind.execute(text("SELECT current_schema()")).scalar()
    if not schema:
        msg = "biller_visit_codes: no current schema to migrate"
        raise RuntimeError(msg)
    _validate_schema_name(schema)
    # The template schema carries no directory access and nothing calls it.
    return str(schema), None if schema == DEFAULT_PRACTICE_SCHEMA else str(schema)


def upgrade() -> None:
    # Imported here, not at module level: revision walkers import every
    # migration without env.py's sys.path setup (see e2b7c4f19d38).
    from app.db.practice_directory import apply_practice_directory_access  # noqa: PLC0415
    from app.db.practice_directory_functions import (  # noqa: PLC0415
        create_billed_codes_functions,
    )

    bind = op.get_bind()
    schema, practice = _schemas(bind)
    create_billed_codes_functions(bind, schema)
    if practice:
        apply_practice_directory_access(bind, practice)


def downgrade() -> None:
    from app.db.practice_directory import apply_practice_directory_access  # noqa: PLC0415
    from app.db.practice_directory_definitions import (  # noqa: PLC0415
        VISIT_CODER_POLICY,
        VISIT_CODER_READ_POLICY,
    )
    from app.db.practice_directory_functions import drop_billed_codes_functions  # noqa: PLC0415

    bind = op.get_bind()
    schema, practice = _schemas(bind)
    # Both policies call the bills check, so they go before it does.
    for policy in (VISIT_CODER_READ_POLICY, VISIT_CODER_POLICY):
        bind.execute(text(f"DROP POLICY IF EXISTS {policy} ON {schema}.appointments"))
    drop_billed_codes_functions(bind, schema)
    if practice:
        apply_practice_directory_access(bind, practice)
