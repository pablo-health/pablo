# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The charge preview with an id that is not a uuid, on the real route under RLS.

A malformed client id or ``appointment_id`` must read as an unknown one: the
same answer, never a 500 from Postgres's uuid cast. A client with no rate and
one with a rate, since a missing rate sends the visit id down one more read.
Junk and the ``urn:`` form reach the cast and fail it; braces and a moved
hyphen are forms Postgres takes, so for them this pins the answer only.

Run: ``make test-integration``.
"""

from __future__ import annotations

import os
import uuid
from typing import TYPE_CHECKING

import pytest

from tests_integration.api.test_patient_clinicians_routes import (  # noqa: F401 — fixtures
    _A,
    _CLINICIANS,
    _OWNER,
    team,
    tenant_schema,
    x,
)
from tests_integration.api.test_rate_visibility_routes import card_processing  # noqa: F401

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = [
    pytest.mark.skipif(
        not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
        reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
    ),
    pytest.mark.usefixtures("card_processing"),
]

_HEX = uuid.uuid4().hex
_MALFORMED = [
    "not-a-uuid",
    f"urn:uuid:{uuid.uuid4()}",
    f"{{{_HEX}}}",
    f"{_HEX[:4]}-{_HEX[4:12]}-{_HEX[12:16]}-{_HEX[16:20]}-{_HEX[20:]}",
]


@pytest.mark.parametrize("bad", _MALFORMED)
def test_a_malformed_client_id_is_not_found(
    api: TestClient, acting: dict[str, str], bad: str
) -> None:
    acting["id"] = _A
    unknown = api.get(f"/api/patients/{uuid.uuid4()}/charge-amount")
    response = api.get(f"/api/patients/{bad}/charge-amount")
    assert (response.status_code, unknown.status_code) == (404, 404), response.text


@pytest.mark.parametrize("rated", [False, True], ids=["no-rate", "rate"])
@pytest.mark.parametrize("bad", _MALFORMED)
def test_a_malformed_visit_id_answers_as_an_unknown_one(
    api: TestClient,
    acting: dict[str, str],
    request: pytest.FixtureRequest,
    bad: str,
    rated: bool,
) -> None:
    acting["id"] = _A
    client = request.getfixturevalue("team" if rated else "x")
    path = f"/api/patients/{client}/charge-amount"
    unknown = api.get(path, params={"appointment_id": str(uuid.uuid4())})
    response = api.get(path, params={"appointment_id": bad})
    assert response.status_code == 200, response.text
    assert response.json() == unknown.json()
