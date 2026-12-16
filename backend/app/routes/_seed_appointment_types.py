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


#: Names of the two seeded types every practice is supposed to have alongside
#: whatever it already had, per the scheduling settings brief. Kept separate
#: from ``SEED_APPOINTMENT_TYPES`` so a migrated practice can be
#: recognized without hardcoding "Session" a second time.
_ALWAYS_SEEDED_NAMES = ("Consultation", "Intake")


#: Every seed type's name, so "did this practice always have exactly the
#: seed set" can be answered without a second constant to keep in sync.
_SEED_NAMES = frozenset(seed["name"] for seed in SEED_APPOINTMENT_TYPES)


def ensure_default_appointment_types(
    type_repo: AppointmentTypeRepository, user_id: str
) -> tuple[list[AppointmentType], bool]:
    """Seed the practice's appointment types on first read, and report whether
    this was a join rather than a fresh creation.

    A practice with no types yet gets all three seed types — a brand-new
    practice starting from nothing. A practice that already had types (its
    own, hand-created ones) keeps them untouched and simply gains whichever
    of Consultation / Intake it is missing; that is the "migrated" case the
    settings page's card description names.

    Reading is not usually where writes happen, but the seed values are fixed
    and idempotent (checked by name). Names are unique per clinician, so when
    two first reads race, the slower one's seed insert is refused; it skips
    that seed and reads back the row the faster one wrote.
    """
    existing = type_repo.list_by_user(user_id)
    if not existing:
        now = utc_now()
        for seed in SEED_APPOINTMENT_TYPES:
            _create_seed(type_repo, user_id, now, seed)
        return type_repo.list_by_user(user_id), False

    existing_names = {t.name for t in existing}
    missing = [
        seed
        for seed in SEED_APPOINTMENT_TYPES
        if seed["name"] in _ALWAYS_SEEDED_NAMES and seed["name"] not in existing_names
    ]
    if not missing:
        migrated = any(name not in _SEED_NAMES for name in existing_names)
        return existing, migrated

    now = utc_now()
    for seed in missing:
        _create_seed(type_repo, user_id, now, seed)
    return type_repo.list_by_user(user_id), True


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
