# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Request and response models for the practice's services, as its owner or an admin sees them."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from ..scheduling_engine.models.appointment_type import (
    WhereOffered,  # noqa: TC001 — pydantic resolves it at runtime
)
from .appointment_types import CreateAppointmentTypeRequest, UpdateAppointmentTypeRequest
from .availability_week import WeekClinician  # noqa: TC001 — pydantic resolves it at runtime
from .service_when import WhenDay  # noqa: TC001 — pydantic resolves it at runtime

#: What a removal does to the clinicians' upcoming appointments of the service.
Upcoming = Literal["keep"]


class PracticeService(BaseModel):
    """One service: every clinician's type of that name and length.

    A shared field is ``None`` when the copies disagree, and is then named in
    ``varies``; ``when`` is likewise ``None`` with ``when_varies`` true.
    """

    name: str
    duration_minutes: int
    offered_by: list[str]
    #: Each offering clinician's own type id.
    type_ids: dict[str, str]
    default_fee_cents: int | None = None
    cpt: str | None = None
    audience: str | None = None
    min_notice_hours: int | None = None
    earliest_offer_business_days: int | None = None
    horizon: int | None = None
    horizon_unit: str | None = None
    self_bookable: bool | None = None
    offerable: bool | None = None
    where_offered: WhereOffered | None = None
    varies: list[str] = Field(default_factory=list)
    when: list[WhenDay] | None = None
    when_varies: bool = False


class PracticeServicesResponse(BaseModel):
    #: The caller first, then by name.
    clinicians: list[WeekClinician]
    data: list[PracticeService]


class CreatePracticeServiceRequest(CreateAppointmentTypeRequest):
    user_ids: list[str] = Field(min_length=1)


class UpdatePracticeServiceRequest(UpdateAppointmentTypeRequest):
    #: Required to give every copy one fee or code when the copies' fees or codes differ.
    confirm: bool = False


class SetServiceCliniciansRequest(BaseModel):
    user_ids: list[str] = Field(min_length=1)
    #: Required when a clinician taken off has upcoming appointments of the service.
    upcoming: Upcoming | None = None
