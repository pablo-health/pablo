# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""No portal passkey column holds a secret or a contact detail.

Every column of the six tables, and the two added to the sign-in tables, is
listed here with what it holds. A new column fails until it is listed, and no
kind on the list is a token, an assertion, an email, a phone number or a code.
"""

from __future__ import annotations

import pytest
from app.db.models import Base
from sqlalchemy import CheckConstraint, LargeBinary, String

# kind: "hash" (SHA-256 hex), "public_key", "id", "enum" (held to a CHECK list),
# "label" (browser family), "rp" (portal host), "time", "count", "flag", "json".
_COLUMNS: dict[str, dict[str, str]] = {
    "portal_passkey_credentials": {
        "credential_id": "id",
        "patient_id": "id",
        "user_handle": "id",
        "rp_id": "rp",
        "public_key": "public_key",
        "sign_count": "count",
        "transports": "json",
        "aaguid": "id",
        "backup_eligible": "flag",
        "backup_state": "flag",
        "enrolled_via": "enum",
        "created_at": "time",
        "last_used_at": "time",
        "revoked_at": "time",
        "revoked_by": "enum",
    },
    "portal_passkey_challenges": {
        "challenge_hash": "hash",
        "ceremony": "enum",
        "patient_id": "id",
        "expires_at": "time",
        "consumed_at": "time",
    },
    "portal_known_browsers": {
        "browser_key": "id",
        "patient_id": "id",
        "token_hash": "hash",
        "browser_family": "label",
        "added_via": "enum",
        "created_at": "time",
        "last_seen_at": "time",
        "revoked_at": "time",
        "revoked_by": "enum",
    },
    "portal_sign_in_approvals": {
        "approval_id": "id",
        "patient_id": "id",
        "credential_id": "id",
        "browser_family": "label",
        "status": "enum",
        "completed_via": "enum",
        "created_at": "time",
        "expires_at": "time",
    },
    "portal_client_protection": {
        "patient_id": "id",
        "protected": "flag",
        "set_by": "id",
        "set_at": "time",
    },
    "portal_step_up_texts": {
        "text_id": "id",
        "patient_id": "id",
        "purpose": "enum",
        "sent_at": "time",
    },
}
_ADDED = {("companion_sessions", "minted_via"), ("companion_auth_challenges", "code_source")}

_FORBIDDEN = ("email", "phone", "assertion", "otp", "message", "secret", "password")


def _checked_columns(table_name: str) -> set[str]:
    table = Base.metadata.tables[table_name]
    return {
        column.name
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
        for column in table.columns
        if str(constraint.sqltext).startswith(f"{column.name} IN (")
    }


@pytest.mark.parametrize("table_name", sorted(_COLUMNS))
def test_every_column_is_listed_with_what_it_holds(table_name: str) -> None:
    assert set(Base.metadata.tables[table_name].columns.keys()) == set(_COLUMNS[table_name])


@pytest.mark.parametrize(("table_name", "column_name"), sorted(_ADDED))
def test_the_two_added_columns_are_enums(table_name: str, column_name: str) -> None:
    assert column_name in _checked_columns(table_name)


@pytest.mark.parametrize("table_name", sorted(_COLUMNS))
def test_no_column_holds_a_secret_or_a_contact_detail(table_name: str) -> None:
    table = Base.metadata.tables[table_name]
    checked = _checked_columns(table_name)
    for name, kind in _COLUMNS[table_name].items():
        assert not any(word in name for word in _FORBIDDEN), name
        if "token" in name or "challenge" in name:
            assert kind == "hash", name
        if kind == "hash":
            assert name.endswith("_hash")
            column_type = table.columns[name].type
            assert isinstance(column_type, String)
            assert column_type.length == 64, f"{name} should fit a SHA-256 hex digest only"
        if kind == "enum":
            assert name in checked, f"{name} has no CHECK holding it to a list"
        if isinstance(table.columns[name].type, LargeBinary):
            assert kind == "public_key", name
