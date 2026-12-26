# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What the tenant revisions write onto visits a signature or unlock should have coded.

Run only by revisions, on the schema being migrated, inside
:func:`past_row_policies`: they write rows of every clinician. Both writes are
idempotent, so a re-walk of the chain changes nothing.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from typing import TYPE_CHECKING

from sqlalchemy import text

from .reviewed_codes import signed_codes

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Connection

# Signed, reviewed, still coded by the booking, and never claimed: a void sits beside
# the claim it voids, so any claim line on the visit counts.
_UNCODED_SQL = """
    SELECT a.id, n.note_type, n.note_type_version, n.note_inputs,
           coalesce(n.content_edited, n.content) AS content, n.psychotherapy_window
    FROM appointments a
    JOIN notes n ON n.session_id = a.session_id AND n.patient_id = a.patient_id
    WHERE a.codes_source = 'booking'
      AND n.finalized_at IS NOT NULL
      AND n.deleted_at IS NULL
      AND n.note_inputs -> 'mdm_problems' IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM claim_lines l
          WHERE l.appointment_id = a.id
      )
"""
_CODE_SQL = """
    UPDATE appointments
    SET service_code = :em, add_on_code = :add_on, codes_source = 'note',
        note_em_code = :em, note_add_on_code = :add_on, billing_question = :question,
        billing_question_codes = CAST(:question_codes AS jsonb), codes_reopened = false,
        codes_changed_at = CASE
            WHEN service_code IS DISTINCT FROM :em OR add_on_code IS DISTINCT FROM :add_on
            THEN now() ELSE codes_changed_at END
    WHERE id = :id
"""
# Coded by a signature whose note is open again: only an unlock the writer missed leaves that.
_REOPEN_SQL = """
    UPDATE appointments a
    SET codes_reopened = true
    FROM notes n
    WHERE n.session_id = a.session_id AND n.patient_id = a.patient_id
      AND a.codes_source = 'note'
      AND NOT a.codes_reopened
      AND n.finalized_at IS NULL
      AND n.deleted_at IS NULL
"""
#: The tables the backfill reads or writes.
_BACKFILL_TABLES = ("appointments", "notes", "claim_lines")


@contextmanager
def past_row_policies(bind: Connection, schema: str) -> Iterator[None]:
    """Turn the backfill tables' row policies off for the block, as their owner, then back on."""
    flags = bind.execute(
        text(
            "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c "
            "WHERE c.relnamespace = CAST(:schema AS regnamespace) AND c.relname = ANY(:tables)"
        ),
        {"schema": schema, "tables": list(_BACKFILL_TABLES)},
    ).all()
    for table, _, _ in flags:
        bind.execute(text(f"ALTER TABLE {schema}.{table} NO FORCE ROW LEVEL SECURITY"))
        bind.execute(text(f"ALTER TABLE {schema}.{table} DISABLE ROW LEVEL SECURITY"))
    try:
        yield
    finally:
        for table, enabled, forced in flags:
            if enabled:
                bind.execute(text(f"ALTER TABLE {schema}.{table} ENABLE ROW LEVEL SECURITY"))
            if forced:
                bind.execute(text(f"ALTER TABLE {schema}.{table} FORCE ROW LEVEL SECURITY"))


def code_signed_visits(bind: Connection) -> int:
    """Code every uncoded, unclaimed visit whose signed note gives codes; how many it coded."""
    coded = 0
    for row in bind.execute(text(_UNCODED_SQL)).mappings().all():
        codes = signed_codes(
            row["note_type"],
            row["note_type_version"],
            row["note_inputs"],
            row["content"],
            row["psychotherapy_window"],
        )
        if codes is None:
            continue
        question_codes = list(codes.question_codes) if codes.question_codes else None
        coded += bind.execute(
            text(_CODE_SQL),
            {
                "id": row["id"],
                "em": codes.em_code,
                "add_on": codes.add_on,
                "question": codes.question,
                "question_codes": json.dumps(question_codes) if question_codes else None,
            },
        ).rowcount
    return coded


def reopen_unlocked_visits(bind: Connection) -> int:
    """Mark reopened every note-coded visit whose note is unlocked; how many it marked."""
    return bind.execute(text(_REOPEN_SQL)).rowcount
