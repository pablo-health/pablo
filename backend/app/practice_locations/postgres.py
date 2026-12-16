# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""PostgreSQL office repository."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..db.models import PracticeBillingProfileRow
from ..db.practice_location_models import PracticeLocationRow
from .model import ADDRESS_FIELDS, LocationNameTakenError, PracticeLocation
from .repository import PracticeLocationRepository

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sqlalchemy.orm import Session

_ACTIVE_NAME_INDEX = "uq_practice_locations_active_name"
_FIELDS = (
    "name",
    *ADDRESS_FIELDS,
    "color",
    "icon",
    "position",
    "archived_at",
    "created_at",
    "updated_at",
)


@dataclass
class PostgresPracticeLocationRepository(PracticeLocationRepository):
    session: Session

    def list(self, *, include_archived: bool = False) -> list[PracticeLocation]:
        query = select(PracticeLocationRow).order_by(
            PracticeLocationRow.position, PracticeLocationRow.created_at
        )
        if not include_archived:
            query = query.where(PracticeLocationRow.archived_at.is_(None))
        return [_to_location(row) for row in self.session.execute(query).scalars()]

    def get(self, location_id: str) -> PracticeLocation | None:
        try:
            uuid.UUID(location_id)
        except ValueError:
            return None
        row = self.session.get(PracticeLocationRow, location_id)
        return None if row is None else _to_location(row)

    def save(self, location: PracticeLocation) -> PracticeLocation:
        # A savepoint, so a refused name undoes this write and nothing else the request staged.
        try:
            with self.session.begin_nested():
                row = self.session.get(PracticeLocationRow, location.id)
                if row is None:
                    row = PracticeLocationRow(id=location.id)
                    self.session.add(row)
                for name in _FIELDS:
                    setattr(row, name, getattr(location, name))
                self.session.flush()
        except IntegrityError as e:
            diag = getattr(e.orig, "diag", None)
            if getattr(diag, "constraint_name", None) != _ACTIVE_NAME_INDEX:
                raise
            raise LocationNameTakenError(location.name) from e
        return location

    def billing_address(self) -> Mapping[str, str | None]:
        columns = [getattr(PracticeBillingProfileRow, name) for name in ADDRESS_FIELDS]
        row = self.session.execute(select(*columns)).first()
        return {} if row is None else dict(zip(ADDRESS_FIELDS, row, strict=True))


def _to_location(row: PracticeLocationRow) -> PracticeLocation:
    return PracticeLocation(id=str(row.id), **{name: getattr(row, name) for name in _FIELDS})
