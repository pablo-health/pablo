# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""After a merge: the straggler pass, the owner's undo, closing undo, and the prune.

Undo replays the ledger backwards and never overwrites a change made since the
merge: a row moved on again, a value edited, a key taken by a new row are each
skipped and counted. Rows added to the survivor after the merge stay on it,
unless they hang off a row that goes back (a reply in a thread that came from
the merged record): those go back with it, and undo refuses when one is tied to
both records.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from ..db.practice_directory_definitions import DIRECTORY_READ_TABLES
from ..portal.clinicians import practice_clinicians
from .merge import (
    UNDO_DAYS,
    MergeChoices,
    MergeRefused,
    _Merger,
    _Pair,
    arm_merge,
    current_schema,
    lock_patient,
    revoke_portal,
    write_patient,
)
from .merge_ledger import Ledger, carrier, clinician_grants, jsonb
from .merge_registry import client_column, client_columns

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

#: Patients columns undo never puts back: bookkeeping, and the merge pointer it clears itself.
_NOT_RESTORED = frozenset({"id", "updated_at"})


@dataclass(frozen=True)
class UndoResult:
    merge_id: str
    #: Survivor fields edited since the merge, which keep the edit.
    kept_edits: list[str]
    #: table -> ledger rows skipped because the row changed since.
    skipped: dict[str, int]
    #: table -> rows added to the survivor since the merge, which stay on it.
    added_since: dict[str, int] = field(default_factory=dict)
    #: table -> rows added since that go back with the row they belong to.
    carried: dict[str, int] = field(default_factory=dict)


def load_merge(session: Session, merge_id: str, *, lock: bool) -> dict[str, Any]:
    suffix = " FOR UPDATE" if lock else ""
    row = session.execute(
        text(f"SELECT to_jsonb(c) FROM client_merges c WHERE c.id = CAST(:m AS uuid){suffix}"),  # noqa: S608
        {"m": merge_id},
    ).scalar_one_or_none()
    if row is None:
        raise MergeRefused("merge_not_found", "That merge was not found.")
    return dict(row)


def move_stragglers(session: Session, merge_id: str) -> int:
    """Move anything written onto the merged record while the merge held it. Caller commits."""
    merge = load_merge(session, merge_id, lock=True)
    if merge["state"] != "done":
        return 0
    seq = session.execute(
        text(
            "SELECT coalesce(max(seq), 0) FROM client_merge_moves WHERE merge_id = CAST(:m AS uuid)"
        ),
        {"m": merge_id},
    ).scalar_one()
    pair = _Pair(survivor=merge["survivor_before"], merged=merge["merged_before"])
    clinicians = practice_clinicians(session, current_schema(session))
    holder = carrier(clinician_grants(session, clinicians, (pair.s, pair.s)), pair.s)
    session.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    arm_merge(session, merge_id, moving=True)
    ledger = Ledger(session, merge_id, seq=seq)
    if holder is not None:
        _Merger(
            session, ledger, pair, str(merge["merged_by"]), MergeChoices(), clinicians
        ).move_all(holder)
    arm_merge(session, merge_id, moving=False)
    return sum(ledger.counts.values())


def refuse_undo(session: Session, merge: dict[str, Any], *, now: datetime) -> None:
    """Raise when this merge can no longer be undone. Run under the move arm (it reads claims)."""
    if merge["state"] != "done":
        raise MergeRefused("already_undone", "This merge was already undone.")
    merged_at = datetime.fromisoformat(str(merge["merged_at"]))
    if now > merged_at + timedelta(days=UNDO_DAYS):
        raise MergeRefused("undo_expired", f"A merge can be undone for {UNDO_DAYS} days.")
    if merge["undo_closed_at"] is not None:
        raise MergeRefused("undo_closed", "A claim was sent for this client since the merge.")
    ids = {"s": str(merge["survivor_id"]), "a": str(merge["merged_id"]), "m": str(merge["id"])}
    sent = session.execute(
        text(
            "SELECT 1 FROM claims c, client_merges m WHERE m.id = CAST(:m AS uuid)"
            " AND c.patient_id = CAST(:s AS uuid) AND c.submission_pending_at >= m.merged_at"
            " LIMIT 1"
        ),
        ids,
    ).first()
    if sent:
        raise MergeRefused("undo_closed", "A claim was sent for this client since the merge.")
    later = session.execute(
        text(
            "SELECT 1 FROM client_merges l, client_merges m WHERE m.id = CAST(:m AS uuid)"
            " AND l.state = 'done' AND l.merged_at > m.merged_at AND l.id <> m.id"
            " AND (l.survivor_id IN (CAST(:s AS uuid), CAST(:a AS uuid))"
            " OR l.merged_id IN (CAST(:s AS uuid), CAST(:a AS uuid))) LIMIT 1"
        ),
        ids,
    ).first()
    if later:
        raise MergeRefused("later_merge", "Undo the later merge of this client first.")


def added_since(session: Session, merge: dict[str, Any]) -> dict[str, int]:
    """Rows on the survivor created after the merge, by table. Run under the move arm."""
    found: dict[str, int] = {}
    skip = DIRECTORY_READ_TABLES | {"patient_clinicians"}
    columns: dict[str, list[str]] = {}
    for e in client_columns():
        if e.table not in skip:
            survivor = "m.survivor_id::text" if e.text_id else "m.survivor_id"
            columns.setdefault(e.table, []).append(f"t.{e.column} = {survivor}")
    tables = set(columns)
    has_created = set(
        session.execute(
            text(
                "SELECT table_name FROM information_schema.columns WHERE table_schema ="
                " current_schema() AND column_name = 'created_at' AND table_name = ANY(:t)"
            ),
            {"t": sorted(tables)},
        ).scalars()
    )
    for table in sorted(has_created):
        count = session.execute(
            text(
                f"SELECT count(*) FROM {table} t, client_merges m WHERE m.id = CAST(:m AS uuid)"  # noqa: S608
                f" AND ({' OR '.join(columns[table])}) AND t.created_at > m.merged_at"
            ),
            {"m": str(merge["id"])},
        ).scalar_one()
        if count:
            found[table] = int(count)
    return found


def undo_preview(
    session: Session, merge_id: str, *, caller_id: str, now: datetime | None = None
) -> UndoResult:
    """What an undo would do: the undo itself, rolled back."""
    savepoint = session.begin_nested()
    try:
        return undo_merge(session, merge_id=merge_id, caller_id=caller_id, now=now)
    finally:
        savepoint.rollback()


def _client_fks(session: Session) -> list[tuple[str, str, str]]:
    """(child, key column, parent) of each FK that pins a child to its parent's client."""
    rows = session.execute(
        text(
            "SELECT ch.relname, a.attname, pa.relname FROM pg_constraint k"
            " JOIN pg_class ch ON ch.oid = k.conrelid JOIN pg_class pa ON pa.oid = k.confrelid"
            " JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = k.conkey[1]"
            " JOIN pg_attribute c ON c.attrelid = k.conrelid AND c.attnum = k.conkey[2]"
            " WHERE k.contype = 'f' AND cardinality(k.conkey) = 2 AND c.attname = 'patient_id'"
            " AND ch.relnamespace = to_regnamespace(current_schema()) ORDER BY 1, 2"
        )
    ).all()
    return [(r[0], r[1], r[2]) for r in rows]


def carry_added_since(session: Session, merge: dict[str, Any]) -> dict[str, int]:
    """Send rows added since after the row they belong to; refuse when one is tied to both.

    A child follows its parent back to the merged record, and a parent created
    since the merge follows its child. Run under the move arm, after the replay.
    """
    fks = _client_fks(session)
    created = set(
        session.execute(
            text(
                "SELECT table_name FROM information_schema.columns WHERE table_schema ="
                " current_schema() AND column_name = 'created_at' AND table_name = ANY(:t)"
            ),
            {"t": sorted({fk[2] for fk in fks})},
        ).scalars()
    )
    ids = {"s": str(merge["survivor_id"]), "a": str(merge["merged_id"]), "m": str(merge["id"])}
    carried: dict[str, int] = {}
    statements = []
    for child, key, parent in fks:
        statements.append(
            (
                child,
                (
                    f"UPDATE {child} t SET patient_id = CAST(:a AS uuid) FROM {parent} p"  # noqa: S608
                    f" WHERE p.id = t.{key} AND p.patient_id = CAST(:a AS uuid)"
                    " AND t.patient_id = CAST(:s AS uuid)"
                ),
            )
        )
        if parent in created:
            statements.append(
                (
                    parent,
                    (
                        f"UPDATE {parent} p SET patient_id = CAST(:a AS uuid)"  # noqa: S608
                        f" FROM {child} t, client_merges m WHERE m.id = CAST(:m AS uuid)"
                        f" AND t.{key} = p.id AND t.patient_id = CAST(:a AS uuid)"
                        " AND p.patient_id = CAST(:s AS uuid) AND p.created_at > m.merged_at"
                    ),
                )
            )
    while True:
        moved = 0
        for table, sql in statements:
            count = int(session.execute(text(sql), ids).rowcount or 0)  # type: ignore[attr-defined]  # an UPDATE's Result has one
            if count:
                carried[table] = carried.get(table, 0) + count
                moved += count
        if not moved:
            break
    tied = [
        child
        for child, key, parent in fks
        if session.execute(
            text(
                f"SELECT 1 FROM {child} t JOIN {parent} p ON p.id = t.{key}"  # noqa: S608
                " WHERE t.patient_id <> p.patient_id"
                " AND t.patient_id IN (CAST(:s AS uuid), CAST(:a AS uuid)) LIMIT 1"
            ),
            ids,
        ).first()
    ]
    if tied:
        raise MergeRefused(
            "tied_since",
            "Something added since the merge belongs to both records, so undo can't split them.",
            tuple(sorted(set(tied))),
        )
    return carried


class _Replay:
    """The ledger, backwards, each row written as whoever may write it."""

    def __init__(self, session: Session, merge: dict[str, Any], clinicians: list[str]) -> None:
        self.session = session
        self.merge = merge
        self.ids = (str(merge["survivor_id"]), str(merge["merged_id"]))
        self.clinicians = clinicians
        self.ledger = Ledger(session, str(merge["id"]))
        self.skipped: dict[str, int] = {}
        self.holder: str | None = None

    def writers(self, table: str, pk: dict[str, Any]) -> list[str | None]:
        if table == "patient_clinicians":
            return [str(pk["user_id"])]
        if table == "appointments":
            return list(self.clinicians)
        if table in DIRECTORY_READ_TABLES:
            return [self.holder]
        return [None]

    def apply(self, move: dict[str, Any]) -> None:
        table, column, kind = move["table_name"], move["column_name"], move["kind"]
        pk = move["pk"]
        params: dict[str, Any] = {"pk": [pk]}
        match = self.ledger.pk_match(table)
        if kind == "moved":
            entry = client_column(table, column)
            sql = (
                f"UPDATE {table} AS t SET {column} = {entry.client_id('a')} WHERE {match}"  # noqa: S608
                f" AND t.{column} = {entry.client_id('s')} RETURNING to_jsonb(true)"
            )
            params |= {"s": self.ids[0], "a": self.ids[1]}
        elif kind == "updated":
            cols = list(move["before"])
            sets = ", ".join(f"{c} = b.{c}" for c in cols)
            same = " AND ".join(f"t.{c} IS NOT DISTINCT FROM w.{c}" for c in cols)
            sql = (
                f"UPDATE {table} AS t SET {sets} FROM jsonb_populate_record(NULL::{table},"  # noqa: S608
                f" CAST(:b AS jsonb)) b, jsonb_populate_record(NULL::{table}, CAST(:w AS jsonb)) w"
                f" WHERE {match} AND {same} RETURNING to_jsonb(true)"
            )
            params |= {"b": move["before"], "w": move["after"]}
        elif kind == "deleted":
            sql = (
                f"INSERT INTO {table} SELECT * FROM jsonb_populate_record(NULL::{table},"  # noqa: S608
                " CAST(:b AS jsonb)) ON CONFLICT DO NOTHING RETURNING to_jsonb(true)"
            )
            params = {"b": move["before"]}
        else:
            sql = f"DELETE FROM {table} AS t WHERE {match} RETURNING to_jsonb(true)"  # noqa: S608
        params = {k: jsonb(v) if k in {"pk", "b", "w"} else v for k, v in params.items()}
        for writer in self.writers(table, pk):
            if self.ledger.run(sql, params, as_user=writer):
                return
        self.skipped[table] = self.skipped.get(table, 0) + 1


def undo_merge(
    session: Session, *, merge_id: str, caller_id: str, now: datetime | None = None
) -> UndoResult:
    """Put both records back as they were before the merge; the caller commits."""
    merge = load_merge(session, merge_id, lock=True)
    session.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    arm_merge(session, merge_id, moving=True)
    refuse_undo(session, merge, now=now or datetime.now(tz=UTC))
    clinicians = practice_clinicians(session, current_schema(session))
    replay = _Replay(session, merge, clinicians)
    moves = session.execute(
        text(
            "SELECT to_jsonb(x) FROM client_merge_moves x WHERE x.merge_id = CAST(:m AS uuid)"
            " ORDER BY (x.table_name = 'patient_clinicians' AND x.kind = 'deleted') DESC,"
            " x.seq DESC"
        ),
        {"m": merge_id},
    ).scalars()
    kept: list[str] = []
    for move in moves:
        # The merged record's grants come back first, so a clinician can hold both.
        regrant = move["table_name"] == "patient_clinicians" and move["kind"] == "deleted"
        if replay.holder is None and not regrant:
            replay.holder = _restore_patients(session, replay, merge, kept)
        replay.apply(move)
    if replay.holder is None:
        replay.holder = _restore_patients(session, replay, merge, kept)
    carried = carry_added_since(session, merge)
    session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    left = added_since(session, merge)
    revoke_portal(session, replay.ids)
    session.execute(
        text(
            "UPDATE client_merges SET state = 'undone', undone_at = now(),"
            " undone_by = CAST(:me AS uuid) WHERE id = CAST(:m AS uuid)"
        ),
        {"me": caller_id, "m": merge_id},
    )
    arm_merge(session, merge_id, moving=False)
    return UndoResult(merge_id, kept, replay.skipped, left, carried)


def _restore_patients(
    session: Session, replay: _Replay, merge: dict[str, Any], kept: list[str]
) -> str:
    """Put the merged record back whole, and the survivor's fields nobody has edited since."""
    survivor_id, merged_id = replay.ids
    holder = carrier(clinician_grants(session, replay.clinicians, replay.ids), *replay.ids)
    if holder is None:
        raise MergeRefused("no_clinician", "No clinician holds both records any more.")
    now_row = lock_patient(session, survivor_id, holder)
    before, after = merge["survivor_before"], merge["survivor_after"]
    restore: dict[str, Any] = {}
    for name, value in before.items():
        if name in _NOT_RESTORED or now_row.get(name) == value:
            continue
        if now_row.get(name) == after.get(name):
            restore[name] = value
        else:
            kept.append(name)
    away = {k: v for k, v in merge["merged_before"].items() if k not in _NOT_RESTORED}
    write_patient(replay.ledger, merged_id, away, holder)
    if restore:
        write_patient(replay.ledger, survivor_id, restore, holder)
    return holder


def prune_closed_moves(session: Session, *, now: datetime | None = None) -> int:
    """Delete the ledger rows of merges whose undo has closed; the merge rows stay."""
    cutoff = (now or datetime.now(tz=UTC)) - timedelta(days=UNDO_DAYS)
    result = session.execute(
        text(
            "DELETE FROM client_merge_moves x USING client_merges m WHERE m.id = x.merge_id"
            " AND (m.state = 'undone' OR m.undo_closed_at IS NOT NULL OR m.merged_at < :cutoff)"
        ),
        {"cutoff": cutoff},
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]  # Result of a DELETE has one
