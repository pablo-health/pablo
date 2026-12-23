# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What a merge of two client records would do, read without changing anything.

The preview opens the merge as the merge itself would (so the same row policies
decide what it may read), counts and compares, then rolls the savepoint back.
Chart-history text and the saved card come back only for a record in
``readable``: merging a record is not a grant to read it.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from ..chart_history.fields import field_label, is_history_key
from ..db.practice_directory_definitions import DIRECTORY_READ_TABLES
from ..portal.clinicians import practice_clinicians
from .merge import (
    CHOOSABLE_FIELDS,
    MergeChoices,
    MergeRefused,
    _choose_survivor,
    _refuse_money,
    _refuse_records,
    arm_merge,
    current_schema,
    merged_fields,
    refuse_if_merged,
)
from .merge_ledger import Ledger, carrier, clinician_grants
from .merge_registry import MergeRule, client_columns

if TYPE_CHECKING:
    from collections.abc import Collection

    from sqlalchemy.orm import Session


def preview_merge(
    session: Session,
    *,
    caller_id: str,
    first_id: str,
    second_id: str,
    readable: Collection[str],
) -> dict[str, Any]:
    """Both records side by side, which one stays, what moves, and what needs a choice.

    *readable* is the records the caller holds a role on.
    """
    if first_id == second_id:
        raise MergeRefused("same_record", "Pick two different records to merge.")
    refuse_if_merged(session, (first_id, second_id))
    savepoint = session.begin_nested()
    try:
        clinicians = practice_clinicians(session, current_schema(session))
        grants = clinician_grants(session, clinicians, (first_id, second_id))
        ledger = Ledger(session, "")
        rows: dict[str, dict[str, Any]] = {}
        holders: dict[str, str] = {}
        for pid in (first_id, second_id):
            holder = carrier(grants, pid)
            if holder is None:
                raise MergeRefused(
                    "no_clinician", "A record with no clinician on it cannot be merged yet."
                )
            found = ledger.run(
                "SELECT to_jsonb(p) FROM patients p WHERE p.id = CAST(:p AS uuid)",
                {"p": pid},
                as_user=holder,
            )
            if not found:
                raise MergeRefused("client_not_found", "That client record was not found.")
            rows[pid], holders[pid] = found[0], holder
        pair = _choose_survivor(rows[first_id], rows[second_id])
        _refuse_records(pair)
        _, sources = merged_fields(pair, MergeChoices())
        merge_id = str(uuid.uuid4())
        session.execute(
            text(
                "INSERT INTO client_merges (id, survivor_id, merged_id, merged_by, merged_at,"
                " survivor_before, merged_before, state, moving) VALUES (CAST(:m AS uuid),"
                " CAST(:s AS uuid), CAST(:a AS uuid), CAST(:me AS uuid), now(), '{}', '{}',"
                " 'done', true)"
            ),
            {"m": merge_id, "s": pair.s, "a": pair.a, "me": caller_id},
        )
        arm_merge(session, merge_id, moving=True)
        _refuse_money(session, holders)
        return {
            "survivor_id": pair.s,
            "merged_id": pair.a,
            "survivor": _demographics(pair.survivor),
            "merged": _demographics(pair.merged),
            "default_sources": sources,
            "coverage": {pid: _coverage(ledger, pid, holders[pid]) for pid in (pair.s, pair.a)},
            "cards": {pid: _card(ledger, pid) for pid in (pair.s, pair.a) if pid in readable},
            "counts": _counts(ledger, pair.a, holders[pair.a]),
            "conflicts": _conflicts(ledger, pair.s, pair.a, holders, readable),
        }
    finally:
        savepoint.rollback()


def _demographics(row: dict[str, Any]) -> dict[str, Any]:
    return {name: row.get(name) for name in (*CHOOSABLE_FIELDS, "created_at", "deleted_at")}


def _coverage(ledger: Ledger, patient_id: str, holder: str) -> list[dict[str, Any]]:
    return ledger.run(
        "SELECT jsonb_build_object('id', c.id, 'payer_id', c.payer_id, 'member_id', c.member_id,"
        " 'plan_name', c.plan_name, 'active', c.active) FROM patient_coverage c"
        " WHERE c.patient_id = CAST(:p AS uuid) ORDER BY c.created_at",
        {"p": patient_id},
        as_user=holder,
    )


def _counts(ledger: Ledger, away: str, holder: str) -> dict[str, int]:
    """table -> rows on the merged record that will move."""
    counts: dict[str, int] = {}
    for entry in client_columns():
        if entry.rule is MergeRule.GRANT:
            continue
        as_user = holder if entry.table in DIRECTORY_READ_TABLES else None
        found = ledger.run(
            f"SELECT to_jsonb(count(*)) FROM {entry.table} t"  # noqa: S608
            f" WHERE t.{entry.column} = {entry.client_id('a')}",
            {"a": away},
            as_user=as_user,
        )
        if found and found[0]:
            counts[entry.table] = counts.get(entry.table, 0) + int(found[0])
    return counts


def _conflicts(
    ledger: Ledger,
    survivor: str,
    away: str,
    holders: dict[str, str],
    readable: Collection[str],
) -> dict[str, Any]:
    """The collisions a person may choose the winner of; a side's text only where readable."""
    params = {"s": survivor, "a": away}
    both = "t.patient_id IN (CAST(:s AS uuid), CAST(:a AS uuid))"
    card = ledger.run(
        f"SELECT to_jsonb(count(DISTINCT t.patient_id) = 2) FROM patient_payment_methods t"  # noqa: S608
        f" WHERE {both}",
        params,
    )
    active = [bool(_coverage_active(ledger, pid, holders[pid])) for pid in (survivor, away)]
    entries = ledger.run(
        "SELECT jsonb_build_object('key', t.field_key, 'side', CASE WHEN t.patient_id ="  # noqa: S608
        " CAST(:s AS uuid) THEN 'survivor' ELSE 'merged' END, 'text', t.text)"
        f" FROM patient_chart_history t WHERE {both} AND t.field_key IN (SELECT k.field_key"
        " FROM patient_chart_history k WHERE k.patient_id IN (CAST(:s AS uuid), CAST(:a AS uuid))"
        " GROUP BY k.field_key"
        " HAVING count(DISTINCT k.patient_id) = 2) ORDER BY t.field_key",
        params,
    )
    shared: dict[str, dict[str, Any]] = {}
    sides = {"survivor": survivor, "merged": away}
    for entry in entries:
        label = field_label(entry["key"]) if is_history_key(entry["key"]) else entry["key"]
        shared.setdefault(entry["key"], {"key": entry["key"], "label": label})
        if sides[entry["side"]] in readable:
            shared[entry["key"]][entry["side"]] = entry["text"]
    return {
        "card": bool(card and card[0]),
        "coverage": all(active),
        "chart_history": list(shared.values()),
    }


def _card(ledger: Ledger, patient_id: str) -> dict[str, Any] | None:
    """The saved card's brand and last four, the most recent where there are several."""
    found = ledger.run(
        "SELECT jsonb_build_object('brand', t.card_brand, 'last4', t.card_last4)"
        " FROM patient_payment_methods t WHERE t.patient_id = CAST(:p AS uuid)"
        " ORDER BY t.created_at DESC LIMIT 1",
        {"p": patient_id},
    )
    return found[0] if found else None


def _coverage_active(ledger: Ledger, patient_id: str, holder: str) -> list[dict]:
    return ledger.run(
        "SELECT to_jsonb(true) FROM patient_coverage c WHERE c.patient_id = CAST(:p AS uuid)"
        " AND c.active",
        {"p": patient_id},
        as_user=holder,
    )
