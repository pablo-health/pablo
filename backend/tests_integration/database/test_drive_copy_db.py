# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The practice's Drive row on real Postgres: one per practice, even under a race.

Run: ``make test-integration``.
"""

from __future__ import annotations

import os
import uuid
from typing import TYPE_CHECKING, Any

import pytest
from app.db.drive_copy_models import PracticeDriveCopyRow
from app.drive_copy.store import AlreadyConnectedError, DriveCopyStore
from app.utcnow import utc_now

from tests_integration.database.test_coverage_import_db import (  # noqa: F401 — fixtures, used by name
    _CLINICIAN_A,
    as_clinician,
    tenant,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)


def _row(email: str) -> PracticeDriveCopyRow:
    return PracticeDriveCopyRow(
        id=str(uuid.uuid4()),
        connected_by_user_id=_CLINICIAN_A,
        account_email=email,
        hosted_domain="clinic.example",
        refresh_token="ciphertext",  # noqa: S106 — a placeholder, not a token
        folder_id="folder-1",
        attestation_version="v1",
        attested_at=utc_now(),
    )


def test_a_row_round_trips_with_its_defaults(as_clinician: Any) -> None:  # noqa: F811
    session: Session = as_clinician(_CLINICIAN_A)
    DriveCopyStore(session).add(_row("office@clinic.example"))
    session.commit()

    fresh: Session = as_clinician(_CLINICIAN_A)
    row = DriveCopyStore(fresh).get()
    assert row is not None
    assert row.account_email == "office@clinic.example"
    assert row.enabled is True
    assert row.consecutive_failures == 0
    assert row.kept_file_ids == []

    DriveCopyStore(fresh).delete()
    fresh.commit()
    assert DriveCopyStore(as_clinician(_CLINICIAN_A)).get() is None


def test_a_second_row_is_refused_and_the_first_kept(as_clinician: Any) -> None:  # noqa: F811
    first: Session = as_clinician(_CLINICIAN_A)
    DriveCopyStore(first).add(_row("first@clinic.example"))
    first.commit()

    # A second session, as a second administrator's request would be.
    second: Session = as_clinician(_CLINICIAN_A)
    with pytest.raises(AlreadyConnectedError):
        DriveCopyStore(second).add(_row("second@clinic.example"))
    # The savepoint kept the request's transaction usable.
    row = DriveCopyStore(second).get()
    assert row is not None
    assert row.account_email == "first@clinic.example"
