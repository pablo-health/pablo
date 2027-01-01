# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The practice's seeded appointment types, written on first read."""

from __future__ import annotations

import contextlib
import uuid
from typing import TYPE_CHECKING

from ..scheduling_engine.exceptions import AppointmentTypeNameTakenError
from ..scheduling_engine.models.appointment_type import (
    SEED_APPOINTMENT_TYPES,
    AppointmentType,
    SeedAppointmentType,
)
from ..utcnow import utc_now

if TYPE_CHECKING:
    from datetime import datetime

    from ..scheduling_engine.repositories.appointment_type import AppointmentTypeRepository


#: The seeded types the settings page names when a practice also has its own.
_ALWAYS_SEEDED_NAMES = ("Consultation", "Intake")


#: Every seed type's name, so "did this practice always have exactly the
#: seed set" can be answered without a second constant to keep in sync.
_SEED_NAMES = frozenset(seed["name"] for seed in SEED_APPOINTMENT_TYPES)


def ensure_default_appointment_types(
    type_repo: AppointmentTypeRepository, user_id: str
) -> tuple[list[AppointmentType], bool]:
    """Seed a clinician's appointment types on their first read; report whether
    their list is their own types plus Consultation and Intake.

    Only an empty list is seeded. A missing seed type in a list that has
    others was deleted, by the clinician or by an admin taking them off it,
    and putting it back would undo that.

    Names are unique per clinician, so when two first reads race, the slower
    one's seed insert is refused; it skips that seed and reads back the row
    the faster one wrote.
    """
    existing = type_repo.list_by_user(user_id)
    if existing:
        names = {t.name for t in existing}
        migrated = any(n not in _SEED_NAMES for n in names) and names.issuperset(
            _ALWAYS_SEEDED_NAMES
        )
        return existing, migrated
    now = utc_now()
    for seed in SEED_APPOINTMENT_TYPES:
        _create_seed(type_repo, user_id, now, seed)
    return type_repo.list_by_user(user_id), False


def _create_seed(
    type_repo: AppointmentTypeRepository,
    user_id: str,
    now: datetime,
    seed: SeedAppointmentType,
) -> None:
    """Write one seed type, leaving it be if a concurrent read already did."""
    with contextlib.suppress(AppointmentTypeNameTakenError):
        type_repo.create(
            AppointmentType(
                id=str(uuid.uuid4()), user_id=user_id, created_at=now, updated_at=now, **seed
            )
        )
