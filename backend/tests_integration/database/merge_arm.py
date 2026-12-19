# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The client-merge move arm's policy names on a table, for tests that list a table's policies."""

from __future__ import annotations


def move_arm_policies(table: str) -> set[str]:
    """The arm's policies on *table*: read and update, and delete and insert where it needs them."""
    from app.db.rls_inference.client_merge import MOVE_ARM_POLICIES
    from app.patients.merge_registry import move_arms

    arm = move_arms().get(table)
    if arm is None:
        return set()
    return {MOVE_ARM_POLICIES[c] for c in ("read", "update", *sorted(arm.commands))}
