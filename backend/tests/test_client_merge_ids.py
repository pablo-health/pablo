# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A merge route answers an id that is not a client id with a 404, the practice owner included.

The owner may merge any client without a role on it, so the role check alone
lets a malformed id through to the queries that cast it to uuid.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from app.api_errors import NotFoundError
from app.models import User
from app.repositories.postgres.patient import _is_uuid
from app.routes.client_merge import _require_merge

_REAL = "3f2c1a9e-8b7d-4c6e-9a5f-1d2e3c4b5a69"
_OWNER = User(id="owner-1", email="o@example.com", name="O", created_at=datetime.now(UTC))


@pytest.mark.parametrize("ids", [("not-a-uuid", _REAL), (_REAL, "not-a-uuid"), ("", _REAL)])
def test_an_owner_sending_a_malformed_id_gets_not_found(ids: tuple[str, str]) -> None:
    with (
        patch("app.permissions.clinician_roles.caller_is_owner_or_admin", return_value=True),
        patch("app.permissions.clinician_roles.roles_held", return_value={}),
        pytest.raises(NotFoundError),
    ):
        _require_merge(_OWNER, *ids)


def test_an_owner_with_two_client_ids_passes() -> None:
    with (
        patch("app.permissions.clinician_roles.caller_is_owner_or_admin", return_value=True),
        patch("app.permissions.clinician_roles.roles_held", return_value={}),
    ):
        _require_merge(_OWNER, _REAL, "9b8a7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d")


@pytest.mark.parametrize(
    "value",
    [
        f"urn:uuid:{_REAL}",
        "3f2c1a9e8b7d4c6e9a5f1d2e3c4b5a6-9",
        "{{3f2c1a9e8b7d4c6e9a5f1d2e3c4b5a69}}",
        "{" + _REAL + "}",
        _REAL.replace("-", ""),
        "not-a-uuid",
        "",
    ],
)
def test_only_the_canonical_form_reads_as_an_id(value: str) -> None:
    """``uuid.UUID`` accepts each of these; Postgres's uuid cast rejects the first three."""
    assert not _is_uuid(value)


@pytest.mark.parametrize("value", [_REAL, _REAL.upper()])
def test_a_canonical_id_reads_as_an_id(value: str) -> None:
    assert _is_uuid(value)
