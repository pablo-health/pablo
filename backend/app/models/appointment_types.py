# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Appointment type API request/response models (Pydantic)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from ..scheduling_engine.models.appointment_type import (
    WhereOffered,  # noqa: TC001 — pydantic resolves it at runtime
)
from .validators import normalize_service_code

# Past these the booking-window arithmetic overflows a datetime or the column.
MAX_NOTICE_HOURS = 8760  # one year
MAX_HORIZON_DAYS = 730  # two years


class CreateAppointmentTypeRequest(BaseModel):
    """Request to create an appointment type.

    Every scheduling field has a default that reproduces a standard session,
    so a caller that only knows a name still gets a usable type.
    """

    name: str = Field(min_length=1, max_length=100)
    default_fee_cents: int | None = Field(None, ge=0)
    duration_minutes: int = Field(50, ge=5, le=480)
    #: The service code this type bills as. Defaults to None and is never
    #: derived from the duration — an unset code is the honest answer until
    #: the practice says otherwise.
    cpt: str | None = Field(None, max_length=10)
    audience: Literal["new", "existing", "both"] = "existing"
    #: None means "use the practice default"; 0 means "no notice needed".
    min_notice_hours: int | None = Field(None, ge=0, le=MAX_NOTICE_HOURS)
    earliest_offer_business_days: int = Field(0, ge=0)
    horizon: int = Field(10, gt=0, le=MAX_HORIZON_DAYS)
    horizon_unit: Literal["business", "days"] = "days"
    self_bookable: bool = False
    offerable: bool = True
    #: Where a session of this type may be held; the engine offers it only there.
    where_offered: WhereOffered = "either"

    @field_validator("cpt")
    @classmethod
    def _normalize_cpt(cls, v: str | None) -> str | None:
        return normalize_service_code(v)


class UpdateAppointmentTypeRequest(BaseModel):
    """Every field is optional and an omitted one is left alone; an explicit
    ``null`` ``min_notice_hours`` clears it back to the practice default."""

    name: str | None = Field(None, min_length=1, max_length=100)
    default_fee_cents: int | None = Field(None, ge=0)
    duration_minutes: int | None = Field(None, ge=5, le=480)
    #: An explicit null clears the code; an omitted field leaves it alone.
    #: Changing the duration never touches it.
    cpt: str | None = Field(None, max_length=10)
    audience: Literal["new", "existing", "both"] | None = None
    min_notice_hours: int | None = Field(None, ge=0, le=MAX_NOTICE_HOURS)
    earliest_offer_business_days: int | None = Field(None, ge=0)
    horizon: int | None = Field(None, gt=0, le=MAX_HORIZON_DAYS)
    horizon_unit: Literal["business", "days"] | None = None
    self_bookable: bool | None = None
    offerable: bool | None = None
    where_offered: WhereOffered | None = None

    @field_validator("cpt")
    @classmethod
    def _normalize_cpt(cls, v: str | None) -> str | None:
        return normalize_service_code(v)

    @field_validator("where_offered")
    @classmethod
    def _where_offered_not_null(cls, v: WhereOffered | None) -> WhereOffered:
        if v is None:
            raise ValueError("where_offered must be in_person, video or either")
        return v


class AppointmentTypeResponse(BaseModel):
    """API response for an appointment type."""

    id: str
    user_id: str
    name: str
    default_fee_cents: int | None = None
    duration_minutes: int = 50
    cpt: str | None = None
    audience: str = "existing"
    min_notice_hours: int | None = None
    earliest_offer_business_days: int = 0
    horizon: int = 10
    horizon_unit: str = "days"
    self_bookable: bool = False
    offerable: bool = True
    where_offered: WhereOffered = "either"
    #: Where this type was last booked, ``in_person`` or ``video``, read from
    #: the place of service it remembers; ``None`` if never. Read-only: it is
    #: learned from bookings, not set here.
    modality: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AppointmentTypeListResponse(BaseModel):
    """Response for a list of appointment types."""

    data: list[AppointmentTypeResponse]
    total: int
    #: True once a practice's pre-existing types have been joined by the
    #: seeded Consultation / Intake types rather than created alongside them.
    #: Drives the settings page's migration sentence, not anything enforced.
    migrated: bool = False
