# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""``lock_members`` takes each member's lock once, in key order."""

from __future__ import annotations

from typing import Any

from app.db.staff_guards import lock_members, member_lock_key


class _RecordingDb:
    def __init__(self) -> None:
        self.keys: list[str] = []

    def execute(self, _statement: Any, params: dict[str, str]) -> None:
        self.keys.append(params["key"])


def test_locks_each_member_once_in_key_order_whatever_the_input_order() -> None:
    members = ["c3", "a1", "b2", "a1"]
    db = _RecordingDb()

    lock_members(db, "practice_x", members)  # type: ignore[arg-type]

    expected = [member_lock_key("practice_x", m) for m in ("a1", "b2", "c3")]
    assert db.keys == expected
    reversed_db = _RecordingDb()
    lock_members(reversed_db, "practice_x", reversed(members))  # type: ignore[arg-type]
    assert reversed_db.keys == expected
