# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The writes a client merge and its undo make, each recorded in ``client_merge_moves``.

Every write statement returns one ``jsonb`` per changed row (``pk``, and
``before``/``after`` where undo needs them), so a write run as a borrowed
clinician (:func:`as_clinician`) is recorded the same way as one run under the
move arm. Table and column names come from the merge registry and the
database catalog, never from a request.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from ..repositories.postgres.patient_clinicians import as_clinician

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from .merge_registry import ClientColumn


def jsonb(value: Any) -> str:
    """A Python value as a JSON string a ``CAST(:x AS jsonb)`` accepts."""
    return json.dumps(value, default=str)


class Ledger:
    """Writes for one merge, numbered in the order they ran."""

    def __init__(self, session: Session, merge_id: str, seq: int = 0) -> None:
        self.session = session
        self.merge_id = merge_id
        self.seq = seq
        self.counts: dict[str, int] = {}
        self._pks: dict[str, list[str]] = {}

    def pk(self, table: str) -> list[str]:
        """*table*'s primary key columns, from the catalog."""
        if table not in self._pks:
            self._pks[table] = list(
                self.session.execute(
                    text(
                        "SELECT a.attname FROM pg_index i JOIN pg_attribute a"
                        " ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)"
                        " WHERE i.indrelid = to_regclass(:t) AND i.indisprimary"
                        " ORDER BY array_position(i.indkey, a.attnum)"
                    ),
                    {"t": table},
                ).scalars()
            )
        return self._pks[table]

    def pk_json(self, table: str, alias: str = "t") -> str:
        return (
            "jsonb_build_object(" + ", ".join(f"'{c}', {alias}.{c}" for c in self.pk(table)) + ")"
        )

    def pk_match(self, table: str, param: str = "pk") -> str:
        """SQL true for the row of ``t`` whose key is the jsonb bound to *param*."""
        cols = self.pk(table)
        lhs = ", ".join(f"t.{c}" for c in cols)
        rhs = ", ".join(f"r.{c}" for c in cols)
        return (
            f"({lhs}) IN (SELECT {rhs} FROM jsonb_populate_recordset("  # noqa: S608
            f"NULL::{table}, CAST(:{param} AS jsonb)) r)"
        )

    def run(self, sql: str, params: dict[str, Any], *, as_user: str | None = None) -> list[Any]:
        """Run one write returning a jsonb per row, as *as_user* when given."""
        used = {k: v for k, v in params.items() if re.search(rf":{k}\b", sql)}
        statement = text(sql).bindparams(**used)
        if as_user is None:
            return [row[0] for row in self.session.execute(statement).all()]
        return [row[0] for row in as_clinician(self.session, as_user, statement)]

    def record(self, table: str, column: str, kind: str, changes: list[dict]) -> int:
        """Append *changes* to the ledger under the next sequence numbers."""
        if not changes:
            return 0
        self.session.execute(
            text(
                "INSERT INTO client_merge_moves"
                " (id, merge_id, seq, table_name, pk, column_name, kind, before, after)"
                " SELECT gen_random_uuid(), CAST(:m AS uuid), :base + x.o, :t, x.e->'pk', :c, :k,"
                " x.e->'before', x.e->'after'"
                " FROM jsonb_array_elements(CAST(:rows AS jsonb)) WITH ORDINALITY AS x(e, o)"
            ),
            {
                "m": self.merge_id,
                "base": self.seq,
                "t": table,
                "c": column,
                "k": kind,
                "rows": jsonb(changes),
            },
        )
        self.seq += len(changes)
        if kind == "moved":
            self.counts[table] = self.counts.get(table, 0) + len(changes)
        return len(changes)

    # --- the four kinds of write -------------------------------------------------

    def move(
        self,
        entry: ClientColumn,
        *,
        away: str,
        survivor: str,
        as_user: str | None = None,
    ) -> int:
        table, column = entry.table, entry.column
        changes = self.run(
            f"UPDATE {table} AS t SET {column} = {entry.client_id('s')}"  # noqa: S608
            f" WHERE t.{column} = {entry.client_id('a')}"
            f" RETURNING jsonb_build_object('pk', {self.pk_json(table)})",
            {"s": survivor, "a": away},
            as_user=as_user,
        )
        return self.record(table, column, "moved", changes)

    def update(  # noqa: PLR0913 — the update's coordinates
        self,
        table: str,
        column: str,
        sets: dict[str, str],
        where: str,
        params: dict[str, Any],
        as_user: str | None = None,
    ) -> int:
        """``SET`` each column of *sets* to its SQL expression on rows matching *where*."""
        assignments = ", ".join(f"{c} = {expr}" for c, expr in sets.items())
        old = ", ".join(f"'{c}', o.{c}" for c in sets)
        new = ", ".join(f"'{c}', t.{c}" for c in sets)
        keys = " AND ".join(f"o.{c} = t.{c}" for c in self.pk(table))
        changes = self.run(
            f"UPDATE {table} AS t SET {assignments} FROM {table} AS o"  # noqa: S608
            f" WHERE {keys} AND ({where}) RETURNING jsonb_build_object("
            f"'pk', {self.pk_json(table)}, 'before', jsonb_build_object({old}),"
            f" 'after', jsonb_build_object({new}))",
            params,
            as_user=as_user,
        )
        return self.record(table, column, "updated", changes)

    def delete(
        self,
        table: str,
        column: str,
        where: str,
        params: dict[str, Any],
        as_user: str | None = None,
    ) -> int:
        changes = self.run(
            f"DELETE FROM {table} AS t WHERE {where}"  # noqa: S608
            f" RETURNING jsonb_build_object('pk', {self.pk_json(table)}, 'before', to_jsonb(t))",
            params,
            as_user=as_user,
        )
        return self.record(table, column, "deleted", changes)

    def insert(
        self,
        table: str,
        column: str,
        row: dict[str, Any],
        as_user: str | None = None,
    ) -> int:
        """Insert *row* (a ``to_jsonb`` of the table) and record it for undo to delete."""
        changes = self.run(
            f"INSERT INTO {table} AS t SELECT * FROM jsonb_populate_record("  # noqa: S608
            f"NULL::{table}, CAST(:row AS jsonb))"
            f" RETURNING jsonb_build_object('pk', {self.pk_json(table)})",
            {"row": jsonb(row)},
            as_user=as_user,
        )
        return self.record(table, column, "inserted", changes)

    def insert_select(self, table: str, column: str, sql: str, params: dict[str, Any]) -> int:
        """``INSERT INTO table AS t <sql>``, recorded for undo to delete."""
        changes = self.run(
            f"INSERT INTO {table} AS t {sql}"
            f" RETURNING jsonb_build_object('pk', {self.pk_json(table)})",
            params,
        )
        return self.record(table, column, "inserted", changes)


def clinician_grants(
    session: Session, clinicians: list[str], patient_ids: tuple[str, str]
) -> dict[str, dict[str, dict]]:
    """clinician -> patient id -> their grant row on it, with ``live`` (in force now).

    Read as each clinician in turn: a grant is visible only to the clinician it names.
    """
    found: dict[str, dict[str, dict]] = {}
    statement = text(
        "SELECT to_jsonb(pc) || jsonb_build_object('live',"
        " (pc.starts_at IS NULL OR pc.starts_at <= now())"
        " AND (pc.expires_at IS NULL OR pc.expires_at > now()))"
        " FROM patient_clinicians pc WHERE pc.patient_id IN (CAST(:a AS uuid), CAST(:b AS uuid))"
        " AND pc.user_id::text = :u"
    )
    for clinician in clinicians:
        savepoint = session.begin_nested()
        try:
            session.execute(
                text("SELECT set_config('app.current_user_id', :u, true)"), {"u": clinician}
            )
            rows = session.execute(
                statement, {"a": patient_ids[0], "b": patient_ids[1], "u": clinician}
            ).scalars()
            mine = {str(row["patient_id"]): row for row in rows}
        finally:
            savepoint.rollback()
        if mine:
            found[clinician] = mine
    return found


def carrier(grants: dict[str, dict[str, dict]], *patient_ids: str) -> str | None:
    """A clinician whose grant is in force on every one of *patient_ids*, or ``None``."""
    for clinician, rows in sorted(grants.items()):
        if all(rows.get(pid, {}).get("live") for pid in patient_ids):
            return clinician
    return None
