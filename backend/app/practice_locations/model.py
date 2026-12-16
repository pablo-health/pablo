# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""An office of the practice, and the fixed colours and icons an office may carry."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from datetime import datetime

#: The name a practice's first office gets when nobody has named one.
FIRST_OFFICE_NAME = "Office"

OfficeColor = Literal[
    "#0d9488", "#2563eb", "#7c3aed", "#db2777", "#dc2626", "#d97706", "#16a34a", "#475569"
]
OfficeIcon = Literal[
    "building", "building-2", "house", "hospital", "landmark", "store", "trees", "map-pin"
]


#: The address columns, shared with the practice's billing profile.
ADDRESS_FIELDS = ("address_line1", "address_line2", "city", "state", "postal_code")


class LocationNameTakenError(Exception):
    """Another office that is not archived already has this name, in any letter case."""


@dataclass
class PracticeLocation:
    """One office. Video is built in and never an office."""

    id: str
    name: str
    position: int
    created_at: datetime
    updated_at: datetime
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    color: str | None = None
    icon: str | None = None
    archived_at: datetime | None = None

    @property
    def active(self) -> bool:
        return self.archived_at is None
