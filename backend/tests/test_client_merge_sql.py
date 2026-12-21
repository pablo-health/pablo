# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The SQL a merge compares client ids with: a uuid column as it always was, a text one as text.

A uuid column is never cast, so its index is used; a column stored as text
meets the merge's ids cast to text, never the reverse.
"""

from __future__ import annotations

from typing import Any

from app.db.rls_inference.client_merge import MoveArm, move_arm_statements
from app.patients.merge_ledger import Ledger
from app.patients.merge_registry import ClientColumn, MergeRule, client_column

_ARMED = (
    "coalesce(current_setting('app.client_merge_id', true), '') <> '' AND EXISTS (SELECT 1"
    " FROM practice_x.client_merges m WHERE m.id::text = current_setting('app.client_merge_id',"
    " true) AND m.moving AND "
)


class _Captured(Ledger):
    def __init__(self) -> None:
        super().__init__(None, "m")  # type: ignore[arg-type]  # run() is replaced; no session is used
        self._pks["t1"] = ["id"]
        self.sql: list[str] = []

    def run(self, sql: str, params: dict[str, Any], *, as_user: str | None = None) -> list[Any]:
        self.sql.append(sql)
        return []


def _read_policy(arm: MoveArm) -> str:
    statements = move_arm_statements("practice_x", "t1", arm, frozenset({"client_merges"}))
    return next(s for s in statements if "FOR SELECT" in s)


def test_a_uuid_column_policy_is_unchanged() -> None:
    assert _read_policy(MoveArm(frozenset({"patient_id"}))) == (
        "CREATE POLICY rls_client_merge_move_read ON practice_x.t1 FOR SELECT USING ("
        + _ARMED
        + "(practice_x.t1.patient_id IN (m.survivor_id, m.merged_id))))"
    )


def test_a_text_column_policy_casts_the_merge_ids() -> None:
    arm = MoveArm(frozenset({"patient_id", "ref"}), text_columns=frozenset({"ref"}))
    assert _read_policy(arm) == (
        "CREATE POLICY rls_client_merge_move_read ON practice_x.t1 FOR SELECT USING ("
        + _ARMED
        + "(practice_x.t1.patient_id IN (m.survivor_id, m.merged_id)"
        " OR practice_x.t1.ref IN (m.survivor_id::text, m.merged_id::text))))"
    )


def test_a_uuid_column_move_is_unchanged() -> None:
    ledger = _Captured()
    ledger.move(ClientColumn("t1", "patient_id"), away="a", survivor="s")
    assert ledger.sql == [
        "UPDATE t1 AS t SET patient_id = CAST(:s AS uuid) WHERE t.patient_id = CAST(:a AS uuid)"
        " RETURNING jsonb_build_object('pk', jsonb_build_object('id', t.id))"
    ]


def test_a_text_column_move_compares_as_text() -> None:
    ledger = _Captured()
    ledger.move(ClientColumn("t1", "ref", text_id=True), away="a", survivor="s")
    assert ledger.sql == [
        "UPDATE t1 AS t SET ref = CAST(:s AS text) WHERE t.ref = CAST(:a AS text)"
        " RETURNING jsonb_build_object('pk', jsonb_build_object('id', t.id))"
    ]


def test_group_attendance_keeps_one_per_session_from_the_registry() -> None:
    entry = client_column("group_attendance", "patient_id")
    assert (entry.rule, entry.key, entry.text_id) == (
        MergeRule.KEEP_ONE,
        "group_session_id",
        False,
    )
