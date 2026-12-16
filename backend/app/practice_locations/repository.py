# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Office repository interface and in-memory implementation."""

from __future__ import annotations

import dataclasses
import uuid
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from ..utcnow import utc_now
from .model import ADDRESS_FIELDS, FIRST_OFFICE_NAME, LocationNameTakenError, PracticeLocation

if TYPE_CHECKING:
    from collections.abc import Mapping


class PracticeLocationRepository(ABC):
    """The practice's offices, ordered by position. Never deleted."""

    @abstractmethod
    def list(self, *, include_archived: bool = False) -> list[PracticeLocation]:
        """Offices by position; archived ones only when asked for."""

    @abstractmethod
    def get(self, location_id: str) -> PracticeLocation | None:
        """One office, archived or not."""

    @abstractmethod
    def save(self, location: PracticeLocation) -> PracticeLocation:
        """Insert or update an office.

        Raises:
            LocationNameTakenError: an active office already has the name.
        """

    @abstractmethod
    def billing_address(self) -> Mapping[str, str | None]:
        """The address columns of the practice's billing profile, empty if it has none."""

    def ensure_first_office(self) -> None:
        """Give a practice with no office at all its first, at the billing-profile address."""
        if self.list(include_archived=True):
            return
        now = utc_now()
        first = PracticeLocation(
            id=str(uuid.uuid4()),
            name=FIRST_OFFICE_NAME,
            position=1,
            created_at=now,
            updated_at=now,
        )
        address = self.billing_address()
        for name in ADDRESS_FIELDS:
            setattr(first, name, address.get(name))
        try:
            self.save(first)
        except LocationNameTakenError:
            return  # a concurrent first read wrote it


class InMemoryPracticeLocationRepository(PracticeLocationRepository):
    """In-memory implementation for tests; mirrors the active-name unique index."""

    def __init__(self, billing_address: Mapping[str, str | None] | None = None) -> None:
        self._rows: dict[str, PracticeLocation] = {}
        self.address: Mapping[str, str | None] = billing_address or {}

    def list(self, *, include_archived: bool = False) -> list[PracticeLocation]:
        rows = sorted(self._rows.values(), key=lambda row: row.position)
        return [dataclasses.replace(row) for row in rows if include_archived or row.active]

    def get(self, location_id: str) -> PracticeLocation | None:
        row = self._rows.get(location_id)
        return None if row is None else dataclasses.replace(row)

    def save(self, location: PracticeLocation) -> PracticeLocation:
        if location.active and any(
            other.active and other.id != location.id and other.name.lower() == location.name.lower()
            for other in self._rows.values()
        ):
            raise LocationNameTakenError(location.name)
        self._rows[location.id] = dataclasses.replace(location)
        return location

    def billing_address(self) -> Mapping[str, str | None]:
        return self.address
