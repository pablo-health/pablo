# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The practice-owner test every row policy and merge guard uses."""

from __future__ import annotations


def practice_owner_sql(qualified_table: str) -> str:
    """True when the armed user owns the practice whose schema holds *qualified_table*.

    ``platform.armed_user_owns_practice`` answers false rather than raising. The
    scalar subquery makes it one evaluation per statement, not one per row, and
    the regclass literal is what the tenant template rewrites per practice.
    """
    return f"(SELECT platform.armed_user_owns_practice('{qualified_table}'::regclass))"
