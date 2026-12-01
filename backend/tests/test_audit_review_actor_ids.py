# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The audit review's lookups accept any actor id the audit log recorded.

``audit_logs.user_id`` keeps the actor identifier as recorded, so it can
hold a value that is not a uuid (a legacy auth-provider id, a system
actor). The review passes every actor id it finds into lookups whose
``user_id`` column is a uuid. Postgres rejects such a value with a
``DataError``, which failed the whole practice's review. An actor whose id
is not a uuid can hold no grant and no appointment, so each lookup answers
"none" for it without querying. A ``MagicMock`` session stands in for a
live database, as in ``test_patient_repository``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

from app.repositories.postgres.appointment import PostgresAppointmentRepository
from app.repositories.postgres.patient import PostgresPatientRepository

LEGACY_ACTOR = "kX3legacyProviderUid0000000"


def test_get_last_name_with_non_uuid_user_returns_none_without_querying() -> None:
    session = MagicMock()
    repo = PostgresPatientRepository(session)

    result = repo.get_last_name(str(uuid.uuid4()), LEGACY_ACTOR)

    assert result is None
    session.scalar.assert_not_called()


def test_get_last_name_with_uuid_ids_queries() -> None:
    session = MagicMock()
    session.scalar.return_value = "Smith"
    repo = PostgresPatientRepository(session)

    result = repo.get_last_name(str(uuid.uuid4()), str(uuid.uuid4()))

    assert result == "Smith"
    session.scalar.assert_called_once()


def test_live_grant_pairs_with_only_non_uuid_actors_skips_the_query() -> None:
    session = MagicMock()
    repo = PostgresPatientRepository(session)

    result = repo.live_grant_pairs({(LEGACY_ACTOR, str(uuid.uuid4()))})

    assert result == set()
    session.execute.assert_not_called()


def test_live_grant_pairs_drops_non_uuid_actors_from_the_query() -> None:
    session = MagicMock()
    session.execute.return_value.all.return_value = []
    repo = PostgresPatientRepository(session)
    patient_id = str(uuid.uuid4())

    result = repo.live_grant_pairs({(LEGACY_ACTOR, patient_id), (str(uuid.uuid4()), patient_id)})

    assert result == set()
    session.execute.assert_called_once()
    compiled = session.execute.call_args.args[0].compile()
    assert not any(LEGACY_ACTOR in str(v) for v in compiled.params.values())


def test_count_by_range_with_non_uuid_user_is_zero_without_querying() -> None:
    session = MagicMock()
    repo = PostgresAppointmentRepository(session)
    now = datetime.now(UTC)

    result = repo.count_by_range(LEGACY_ACTOR, now - timedelta(days=30), now)

    assert result == 0
    session.scalar.assert_not_called()


def test_count_by_range_with_uuid_user_queries() -> None:
    session = MagicMock()
    session.scalar.return_value = 3
    repo = PostgresAppointmentRepository(session)
    now = datetime.now(UTC)

    result = repo.count_by_range(str(uuid.uuid4()), now - timedelta(days=30), now)

    assert result == 3
    session.scalar.assert_called_once()
