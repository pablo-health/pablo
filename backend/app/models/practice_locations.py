# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Office API request/response models (Pydantic)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, model_validator

# Runtime import: Pydantic reads these Literals to validate.
from ..practice_locations.model import OfficeColor, OfficeIcon  # noqa: TC001

OfficeName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class _OfficeFields(BaseModel):
    address_line1: str | None = Field(None, max_length=255)
    address_line2: str | None = Field(None, max_length=255)
    city: str | None = Field(None, max_length=100)
    state: str | None = Field(None, max_length=2)
    postal_code: str | None = Field(None, max_length=10)
    color: OfficeColor | None = None
    icon: OfficeIcon | None = None


class CreateLocationRequest(_OfficeFields):
    name: OfficeName


class UpdateLocationRequest(_OfficeFields):
    """Partial: an omitted field keeps its value, an explicit null clears it."""

    name: OfficeName | None = None

    @model_validator(mode="after")
    def _name_is_never_cleared(self) -> UpdateLocationRequest:
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("an office always has a name")
        return self


class LocationResponse(_OfficeFields):
    id: str
    name: str
    position: int
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class LocationListResponse(BaseModel):
    data: list[LocationResponse]
    total: int
    #: True only when two or more offices are not archived: below that the
    #: only choice a block or a client has is in office or video.
    choose_office: bool
