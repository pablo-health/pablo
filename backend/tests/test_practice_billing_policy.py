# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which practice-wide arm each policy carries: billers reach claims, never clinical text.

The behaviour is proven against Postgres in
``tests_integration/database/test_claims_billing_rls.py`` and
``test_group_sessions_rls.py``; this pins the planner, so an edit that swaps
the helpers fails here before it reaches a template.
"""

from __future__ import annotations

import pytest
from app.db import _plan_row_scoped_table
from app.db.rls_inference.table import (
    PRACTICE_BILLING_TABLES,
    practice_admin_sql,
    practice_biller_sql,
)

_SCHEMA = "practice_x"
_ROLES = f"{_SCHEMA}.practice_member_roles"


def _policy(table: str, columns: set[str], name: str) -> str:
    plan = _plan_row_scoped_table(_SCHEMA, table, columns)
    [statement] = [s for s in plan.statements if s.startswith(f"CREATE POLICY {name} ")]
    return statement


@pytest.mark.parametrize("table", sorted(PRACTICE_BILLING_TABLES))
def test_the_claim_tables_admit_whoever_may_bill(table: str) -> None:
    statement = _policy(table, {"id", "patient_id"}, "rls_practice_billing")

    biller = practice_biller_sql(_SCHEMA, table)
    assert f"USING ({biller}) WITH CHECK ({biller})" in statement
    assert f"FROM {_ROLES} r" in statement
    assert "r.role = 'biller'" in statement


def test_the_group_session_summary_admits_owner_and_admins_never_a_role() -> None:
    statement = _policy("group_sessions", {"id", "group_id"}, "rls_group_session_access")

    assert f"(({practice_admin_sql(_SCHEMA, 'group_sessions')}) AND NOT EXISTS" in statement
    assert _ROLES not in statement


def test_the_biller_arm_is_the_admin_arm_and_the_role() -> None:
    admin = practice_admin_sql(_SCHEMA, "claims")
    biller = practice_biller_sql(_SCHEMA, "claims")

    assert biller.startswith(f"{admin} OR EXISTS (SELECT 1 FROM {_ROLES} r ")  # noqa: S608
    assert _ROLES not in admin
