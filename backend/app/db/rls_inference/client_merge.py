# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Row policies for merging two client records: the ledger's, and the move arm.

The move arm lets a merge update rows other clinicians own, which their own
policies refuse. It is armed by ``app.client_merge_id`` naming a
``client_merges`` row the caller can see with ``moving`` true, and ``moving``
is set and cleared inside the transaction that moves the rows, so no other
transaction ever sees it armed. Armed, it reaches only rows of that merge's two
clients, and a write must leave the row on one of them. Unset, it matches
nothing. Who may write ``client_merges`` is the gate, so its policies are here
too. ``schema_name`` is validated and table names are fixed; no caller input
reaches these strings.
"""

from __future__ import annotations

from typing import NamedTuple

MERGES = "client_merges"
MOVES = "client_merge_moves"


class MoveArm(NamedTuple):
    """What the move arm needs of one table: its client columns, and any delete or insert."""

    columns: frozenset[str]
    commands: frozenset[str] = frozenset()
    #: Client columns stored as text: the merge's ids are cast to meet them.
    text_columns: frozenset[str] = frozenset()


#: Every policy name this module creates, so a table that leaves the registry sheds them.
MOVE_ARM_POLICIES: dict[str, str] = {
    "read": "rls_client_merge_move_read",
    "update": "rls_client_merge_move_update",
    "delete": "rls_client_merge_move_delete",
    "insert": "rls_client_merge_move_insert",
}
_LEDGER_POLICIES = (
    "rls_client_merge_read",
    "rls_client_merge_insert",
    "rls_client_merge_update",
    "rls_client_merge_close",
    "rls_client_merge_moves_read",
    "rls_client_merge_moves_insert",
    "rls_client_merge_moves_delete",
)

_ME = "current_setting('app.current_user_id', true)"
#: ``coalesce`` so an unset setting short-circuits before the subquery runs.
_ARMED = "coalesce(current_setting('app.client_merge_id', true), '') <> ''"


def _owner_or_admin(schema_name: str) -> str:
    """The caller owns the practice this schema belongs to, or is one of its admins."""
    merges = f"{schema_name}.{MERGES}"
    return (
        f"(EXISTS (SELECT 1 FROM {schema_name}.practice_admins pa "  # noqa: S608
        f"WHERE pa.user_id::text = {_ME}) "
        f"OR EXISTS (SELECT 1 FROM platform.practices p WHERE p.owner_user_id::text = {_ME} "
        f"AND to_regclass(p.schema_name || '.{MERGES}') = '{merges}'::regclass))"
    )


def _primary_on(schema_name: str, column: str) -> str:
    """The caller holds the live primary grant on the client *column* names."""
    return (
        f"EXISTS (SELECT 1 FROM {schema_name}.patient_clinicians pc "  # noqa: S608
        f"WHERE pc.patient_id = {column} AND pc.user_id::text = {_ME} "
        f"AND pc.role = 'primary' AND pc.expires_at IS NULL "
        f"AND (pc.starts_at IS NULL OR pc.starts_at <= now()))"
    )


def ledger_policy_statements(schema_name: str, table_name: str) -> list[str]:
    """The policies of ``client_merges`` or ``client_merge_moves``.

    A merge is made by the owner, an admin, or a clinician primary on both
    records, in their own name. Its row is read by them and by anyone with
    access to the record that stayed, who may also close its undo when a claim
    goes out. Nobody deletes it; the moves under it are
    written only while it is moving and deleted only by the owner or an admin
    (the prune job arms the owner).
    """
    qualified = f"{schema_name}.{table_name}"
    statements = [f"DROP POLICY IF EXISTS {name} ON {qualified}" for name in _LEDGER_POLICIES]
    owner_or_admin = _owner_or_admin(schema_name)
    if table_name == MERGES:
        mine = f"merged_by::text = {_ME}"
        survivor_access = f"{schema_name}.has_patient_access(survivor_id, {_ME})"
        primary_on_both = (
            f"{_primary_on(schema_name, f'{qualified}.survivor_id')} "
            f"AND {_primary_on(schema_name, f'{qualified}.merged_id')}"
        )
        statements += [
            f"CREATE POLICY rls_client_merge_read ON {qualified} FOR SELECT "
            f"USING ({owner_or_admin} OR {mine} OR {survivor_access})",
            f"CREATE POLICY rls_client_merge_insert ON {qualified} FOR INSERT "
            f"WITH CHECK ({mine} AND ({owner_or_admin} OR ({primary_on_both})))",
            f"CREATE POLICY rls_client_merge_update ON {qualified} FOR UPDATE "
            f"USING ({owner_or_admin} OR {mine}) WITH CHECK ({owner_or_admin} OR {mine})",
            # Whoever sends a claim for the client closes undo, and can do nothing else here.
            f"CREATE POLICY rls_client_merge_close ON {qualified} FOR UPDATE "
            f"USING (state = 'done' AND undo_closed_at IS NULL AND {survivor_access}) "
            f"WITH CHECK (state = 'done' AND undo_closed_reason = 'claim_submitted' "
            f"AND undo_closed_at IS NOT NULL AND {survivor_access})",
        ]
        return statements
    parent = f"SELECT 1 FROM {schema_name}.{MERGES} m WHERE m.id = {qualified}.merge_id"  # noqa: S608
    statements += [
        f"CREATE POLICY rls_client_merge_moves_read ON {qualified} FOR SELECT "
        f"USING (EXISTS ({parent}))",
        f"CREATE POLICY rls_client_merge_moves_insert ON {qualified} FOR INSERT "
        f"WITH CHECK (EXISTS ({parent} AND m.moving))",
        f"CREATE POLICY rls_client_merge_moves_delete ON {qualified} FOR DELETE "
        f"USING ({owner_or_admin})",
    ]
    return statements


#: Set when the merge is made and never changed: which records it joined, and how.
_FIXED = (
    "id",
    "survivor_id",
    "merged_id",
    "merged_by",
    "merged_at",
    "survivor_before",
    "merged_before",
    "field_sources",
)


def _raise(message: str) -> str:
    return f"RAISE EXCEPTION USING MESSAGE = '{message}', ERRCODE = 'check_violation';"


def merge_guard_statements(schema_name: str) -> list[str]:
    """The ``BEFORE UPDATE`` trigger that keeps a ``client_merges`` row honest.

    The update policies say who may touch the row; this says what may change.
    The arm reads ``survivor_id`` and ``merged_id``, so they never change, and
    ``moving`` turns on only for a merge still done, and only for the owner, an
    admin, or the clinician who merged while still primary on the record that stayed.
    """
    qualified = f"{schema_name}.{MERGES}"
    old = ", ".join(f"OLD.{c}" for c in _FIXED)
    new = ", ".join(f"NEW.{c}" for c in _FIXED)
    # After the merge only the survivor has grants, so the merger must still be primary there.
    # Undone, the merged record is a live chart again and may have changed hands.
    may_move = (
        f"OLD.state = 'done' AND ({_owner_or_admin(schema_name)} OR (NEW.merged_by::text = {_ME} "
        f"AND {_primary_on(schema_name, 'NEW.survivor_id')}))"
    )
    body = f"""
        BEGIN
            IF ({new}) IS DISTINCT FROM ({old}) THEN
                {_raise("client_merges: which records a merge joined never changes")}
            END IF;
            IF NOT OLD.moving AND (NEW.survivor_after IS DISTINCT FROM OLD.survivor_after
                OR (NEW.state, NEW.undone_at, NEW.undone_by)
                    IS DISTINCT FROM (OLD.state, OLD.undone_at, OLD.undone_by)) THEN
                {_raise("client_merges: only a moving merge records its result or its undo")}
            END IF;
            IF OLD.state = 'undone' AND NEW.state <> 'undone' THEN
                {_raise("client_merges: an undone merge stays undone")}
            END IF;
            IF OLD.undo_closed_at IS NOT NULL AND (NEW.undo_closed_at, NEW.undo_closed_reason)
                IS DISTINCT FROM (OLD.undo_closed_at, OLD.undo_closed_reason) THEN
                {_raise("client_merges: a closed undo stays closed")}
            END IF;
            IF NEW.moving AND NOT OLD.moving AND NOT coalesce({may_move}, false) THEN
                {_raise("client_merges: only the owner, an admin or its primary merger moves rows")}
            END IF;
            RETURN NEW;
        END;
    """
    return [
        f"CREATE OR REPLACE FUNCTION {schema_name}.client_merges_guard() RETURNS trigger "
        f"LANGUAGE plpgsql AS $guard${body}$guard$",
        f"DROP TRIGGER IF EXISTS client_merges_guard ON {qualified}",
        f"CREATE TRIGGER client_merges_guard BEFORE UPDATE ON {qualified} "
        f"FOR EACH ROW EXECUTE FUNCTION {schema_name}.client_merges_guard()",
    ]


def move_arm_statements(
    schema_name: str,
    table_name: str,
    arm: MoveArm | None,
    schema_tables: frozenset[str],
) -> list[str]:
    """The move arm on one client-keyed table; only the drops when it has none.

    A row is reachable when any of
    them names one of the merge's two clients; a write must leave every one of
    them empty or naming one of the two. Nothing is created until the schema
    has ``client_merges``: older revisions run the planner mid-chain.
    """
    qualified = f"{schema_name}.{table_name}"
    statements = [
        f"DROP POLICY IF EXISTS {name} ON {qualified}" for name in MOVE_ARM_POLICIES.values()
    ]
    if arm is None or MERGES not in schema_tables:
        return statements
    cols = sorted(arm.columns)
    merge = (
        f"SELECT 1 FROM {schema_name}.{MERGES} m "  # noqa: S608
        f"WHERE m.id::text = current_setting('app.client_merge_id', true) AND m.moving"
    )
    ids = {
        c: "(m.survivor_id::text, m.merged_id::text)"
        if c in arm.text_columns
        else "(m.survivor_id, m.merged_id)"
        for c in cols
    }
    reach = " OR ".join(f"{qualified}.{c} IN {ids[c]}" for c in cols)
    stays = " AND ".join(f"({qualified}.{c} IS NULL OR {qualified}.{c} IN {ids[c]})" for c in cols)
    using = f"{_ARMED} AND EXISTS ({merge} AND ({reach}))"
    check = f"{_ARMED} AND EXISTS ({merge} AND {stays})"
    names = MOVE_ARM_POLICIES
    statements += [
        f"CREATE POLICY {names['read']} ON {qualified} FOR SELECT USING ({using})",
        f"CREATE POLICY {names['update']} ON {qualified} FOR UPDATE "
        f"USING ({using}) WITH CHECK ({check})",
    ]
    if "delete" in arm.commands:
        statements.append(
            f"CREATE POLICY {names['delete']} ON {qualified} FOR DELETE USING ({using})"
        )
    if "insert" in arm.commands:
        statements.append(
            f"CREATE POLICY {names['insert']} ON {qualified} FOR INSERT WITH CHECK ({check})"
        )
    return statements
