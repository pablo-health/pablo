# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A preference id that is not a uuid reads as an unknown preference.

The edit and retire routes look the preference up by the id in the path. Sent
to Postgres, a malformed one fails the uuid cast and the route answers 500;
it must answer as an unknown id does (404), without a query.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from app.repositories.postgres.patient_preference import PostgresPatientPreferenceRepository

_REAL = "3f2c1a9e-8b7d-4c6e-9a5f-1d2e3c4b5a69"


@pytest.mark.parametrize(
    "ids",
    [
        (_REAL, "not-a-uuid"),
        (_REAL, f"urn:uuid:{_REAL}"),
        (_REAL, _REAL.upper()),
        (_REAL, ""),
        ("not-a-uuid", _REAL),
    ],
)
def test_a_malformed_id_is_not_found_without_a_query(ids: tuple[str, str]) -> None:
    session = MagicMock()
    repo = PostgresPatientPreferenceRepository(session)

    assert repo.get(*ids) is None
    session.scalars.assert_not_called()


def test_a_canonical_id_is_looked_up() -> None:
    session = MagicMock()
    session.scalars.return_value.one_or_none.return_value = None
    repo = PostgresPatientPreferenceRepository(session)

    assert repo.get(_REAL, "9b8a7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d") is None
    session.scalars.assert_called_once()
