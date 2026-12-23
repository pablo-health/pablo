# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Every client-keyed column a merge moves, and the rule for rows that collide.

A column naming a client is either here or in :data:`STAYS`;
``test_client_merge_registry_complete`` holds every practice schema to that.
A deployment that adds client-keyed tables registers them at startup with
:func:`register_client_merge_table`, before the RLS reconcile runs.
"""

from __future__ import annotations

from enum import StrEnum
from typing import NamedTuple

from ..db.practice_directory_definitions import DIRECTORY_READ_TABLES
from ..db.rls_inference.client_merge import MoveArm


class MergeRule(StrEnum):
    """What to do with a row of the merged record when moving it would break a unique key."""

    #: No unique key involves the client: every row moves.
    MOVE = "move"
    #: patient_clinicians: one row per clinician, one live primary. The merged
    #: record's primary becomes co_treating; a clinician on both keeps the
    #: survivor's row and the other is deleted.
    GRANT = "grant"
    #: patient_coverage: one active coverage. The merged record's is set inactive
    #: unless the merge chose it, in which case the survivor's is.
    COVERAGE = "coverage"
    #: patient_intake_assignments: one open assignment per packet version. The one
    #: with a submission, else the later activity, stays open; the other is withdrawn.
    INTAKE = "intake"
    #: waitlist_entries: one open entry per clinician. The earliest stays open.
    WAITLIST = "waitlist"
    #: group_memberships: one live membership per group. The merged record's leaves.
    GROUP_MEMBERSHIP = "group_membership"
    #: patient_chart_history: one row per field. The kept value stays; the other
    #: is written as a revision and its row deleted.
    CHART_HISTORY = "chart_history"
    #: At most one row per client (saved card, portal protection, a group
    #: session's attendance). The kept row stays; the other is deleted.
    KEEP_ONE = "keep_one"


class ClientColumn(NamedTuple):
    table: str
    column: str
    rule: MergeRule = MergeRule.MOVE
    #: KEEP_ONE: the column naming what a client has one row of (a group session's attendance).
    key: str | None = None
    #: The column holds the client id as text, not uuid.
    text_id: bool = False

    def client_id(self, param: str) -> str:
        """The client id bound to *param*, in this column's type: the column is never cast."""
        return f"CAST(:{param} AS {'text' if self.text_id else 'uuid'})"


_RULES: dict[str, MergeRule] = {
    "patient_clinicians": MergeRule.GRANT,
    "patient_coverage": MergeRule.COVERAGE,
    "patient_intake_assignments": MergeRule.INTAKE,
    "waitlist_entries": MergeRule.WAITLIST,
    "group_memberships": MergeRule.GROUP_MEMBERSHIP,
    "patient_chart_history": MergeRule.CHART_HISTORY,
    "patient_payment_methods": MergeRule.KEEP_ONE,
    "portal_client_protection": MergeRule.KEEP_ONE,
    "group_attendance": MergeRule.KEEP_ONE,
}

#: Tables whose rows move by ``patient_id`` and nothing else.
_PATIENT_ID_TABLES: tuple[str, ...] = (
    "appointments",
    "chat_conversations",
    "claim_events",
    "claim_lines",
    "claim_reminders",
    "claims",
    "client_ai_consent_events",
    "client_email_consent_events",
    "companion_auth_challenges",
    "companion_sessions",
    "diagnostic_assessments",
    "eligibility_refresh_items",
    "external_calendar_events",
    "good_faith_estimates",
    "group_attendance",
    "group_memberships",
    "homework_assignments",
    "note_addenda",
    "note_chart_proposal_runs",
    "note_chart_proposals",
    "note_signatures",
    "notes",
    "outcome_measures",
    "patient_charges",
    "patient_chart_history",
    "patient_chart_history_revisions",
    "patient_clinicians",
    "patient_coverage",
    "patient_documents",
    "patient_intake_artifacts",
    "patient_intake_assignments",
    "patient_intake_responses",
    "patient_intake_review_events",
    "patient_intake_signatures",
    "patient_intake_submissions",
    "patient_medications",
    "patient_message_attachments",
    "patient_message_threads",
    "patient_messages",
    "patient_payment_methods",
    "patient_preferences",
    "patient_problems",
    "patient_source_mappings",
    "portal_client_protection",
    "portal_known_browsers",
    "portal_passkey_challenges",
    "portal_passkey_credentials",
    "portal_sign_in_approvals",
    "portal_step_up_texts",
    "prescribing_checklist_items",
    "prescribing_encounter_addenda",
    "prescribing_encounters",
    "prescriptions",
    "refill_requests",
    "remittance_holds",
    "session_dictations",
    "tasks",
    "therapy_sessions",
    "waitlist_entries",
)

_KEYS: dict[str, str] = {"group_attendance": "group_session_id"}

_REGISTRY: dict[tuple[str, str], ClientColumn] = {
    (table, "patient_id"): ClientColumn(
        table, "patient_id", _RULES.get(table, MergeRule.MOVE), _KEYS.get(table)
    )
    for table in _PATIENT_ID_TABLES
}
_REGISTRY["patient_documents", "uploaded_by_patient_id"] = ClientColumn(
    "patient_documents", "uploaded_by_patient_id"
)

#: (table, column) -> why it does not move.
STAYS: dict[tuple[str, str], str] = {
    ("audit_logs", "patient_id"): "append-only; the survivor's activity reads both ids",
    ("patients", "id"): "the record itself; the merged one is archived with a pointer",
    ("patients", "merged_into_id"): "the pointer the merge writes",
    ("client_merges", "survivor_id"): "the merge ledger names both records",
    ("client_merges", "merged_id"): "the merge ledger names both records",
}

#: Tables whose rule deletes a row on merge and puts it back on undo.
_DELETES = {MergeRule.CHART_HISTORY, MergeRule.KEEP_ONE}


def register_client_merge_table(
    table: str,
    column: str,
    rule: MergeRule = MergeRule.MOVE,
    *,
    key: str | None = None,
    text_id: bool = False,
) -> None:
    """Have a merge move *table*'s rows by *column*. Call at startup, before the RLS reconcile.

    *text_id* says the column stores the client id as text; *key* gives KEEP_ONE
    one row per client and key instead of one per client.
    """
    _REGISTRY[table, column] = ClientColumn(table, column, rule, key, text_id)


def client_columns() -> list[ClientColumn]:
    """Every registered client column, in a stable order."""
    return sorted(_REGISTRY.values())


def client_column(table: str, column: str) -> ClientColumn:
    """The registration of *table*.*column*; a uuid column if it is no longer registered."""
    return _REGISTRY.get((table, column), ClientColumn(table, column))


def move_arms() -> dict[str, MoveArm]:
    """Each table the merge writes under the RLS move arm -> its client columns and commands.

    Two kinds of table take no arm, and the merge writes them as a clinician
    who holds a grant instead: grants themselves (``as_clinician``; an arm there
    would loop back through ``client_merges``' own policies), and the tables the
    practice directory role reads, which has no grant on ``client_merges``.
    """
    columns: dict[str, set[str]] = {}
    text_columns: dict[str, set[str]] = {}
    commands: dict[str, set[str]] = {}
    for entry in _REGISTRY.values():
        if entry.rule is MergeRule.GRANT or entry.table in DIRECTORY_READ_TABLES:
            continue
        columns.setdefault(entry.table, set()).add(entry.column)
        if entry.text_id:
            text_columns.setdefault(entry.table, set()).add(entry.column)
        if entry.rule in _DELETES:
            commands.setdefault(entry.table, set()).update({"delete", "insert"})
    # A chart-history field that loses is kept as a revision row, which undo deletes.
    commands.setdefault("patient_chart_history_revisions", set()).update({"delete", "insert"})
    return {
        table: MoveArm(
            frozenset(cols),
            frozenset(commands.get(table, ())),
            frozenset(text_columns.get(table, ())),
        )
        for table, cols in columns.items()
    }
