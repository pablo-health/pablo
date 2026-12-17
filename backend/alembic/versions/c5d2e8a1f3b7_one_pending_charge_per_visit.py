# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""At most one card charge in flight per visit

``POST /api/patients/{id}/charges`` refused a second session charge on a visit
only once the first had succeeded, and a copay not at all. A charge is written ``pending`` before the
processor is called, and a call that times out leaves it there while the money
may already have moved, so a retry or a second tab charged the card again.

The route now refuses while a pending session or copay charge sits on the
visit; this
index is what makes that true for two requests that both read before either
wrote. A ``failed`` row does not block, so a decline can still be retried, and
a charge with no visit is not constrained.

**Existing data.** A schema already holding two pending session or copay
charges on one visit cannot take the index. This revision lists them by visit and charge id
and refuses, rather than choosing a row to discard: which one collected is a
question for someone with the processor's dashboard open. Resolve them and
re-run.

Revision ID: c5d2e8a1f3b7
Revises: a4aa8864ef29
Create Date: 2026-12-17
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "c5d2e8a1f3b7"
down_revision: str | Sequence[str] | None = "a4aa8864ef29"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ux_patient_charges_one_pending_visit_charge"
_PREDICATE = "kind IN ('session', 'copay') AND status = 'pending' AND appointment_id IS NOT NULL"

_DUPLICATES = text(
    """
    SELECT appointment_id, array_agg(id ORDER BY created_at, id)
    FROM patient_charges
    WHERE kind IN ('session', 'copay') AND status = 'pending' AND appointment_id IS NOT NULL
    GROUP BY appointment_id
    HAVING count(*) > 1
    ORDER BY appointment_id
    """
)


def _refuse_if_already_duplicated() -> None:
    conn = op.get_bind()
    duplicates = conn.execute(_DUPLICATES).all()
    if not duplicates:
        return
    schema = conn.execute(text("SELECT current_schema()")).scalar()
    rows = sum(len(ids) for _visit, ids in duplicates)
    lines = [
        f"Cannot add {_INDEX} to {schema}.patient_charges: {len(duplicates)} visit(s) "
        f"hold {rows} pending card charges between them. Settle each against the "
        "processor and re-run. Nothing was deleted."
    ]
    lines.extend(f"  visit {visit}: {', '.join(ids)}" for visit, ids in duplicates)
    raise RuntimeError("\n".join(lines))


def upgrade() -> None:
    _refuse_if_already_duplicated()
    op.execute(
        f"CREATE UNIQUE INDEX IF NOT EXISTS {_INDEX} "
        f"ON patient_charges (appointment_id) WHERE {_PREDICATE};"
    )


def downgrade() -> None:
    op.execute(f"DROP INDEX IF EXISTS {_INDEX};")
