# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Request and response for when one service is offered."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..scheduling_engine.models.availability import EnforcementLevel
from ..scheduling_engine.services.service_when import Day, Range, ServiceWhen
from .availability_rule_params import DayOfWeek, TimeOfDay  # noqa: TC001 - pydantic reads them


class WhenRange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: TimeOfDay
    end: TimeOfDay
    only_this_service: bool = False
    enforcement: EnforcementLevel = EnforcementLevel.HARD

    @model_validator(mode="after")
    def _end_after_start(self) -> WhenRange:
        if self.end <= self.start:
            raise ValueError("end must be after start")
        return self


class WhenDay(BaseModel):
    """``any`` has no ranges and ``times`` at least one.

    A ``none`` day keeps the times its closed day hides.
    """

    model_config = ConfigDict(extra="forbid")

    day_of_week: DayOfWeek
    offered: Literal["any", "none", "times"]
    ranges: list[WhenRange] = Field(default_factory=list)

    @model_validator(mode="after")
    def _ranges_fit(self) -> WhenDay:
        if self.offered == "any" and self.ranges:
            raise ValueError("a day offered any time has no times of its own")
        if self.offered == "times" and not self.ranges:
            raise ValueError("a day offered at certain times needs at least one")
        return self


class SaveServiceWhenRequest(BaseModel):
    """All seven days, Monday first."""

    model_config = ConfigDict(extra="forbid")

    days: list[WhenDay]

    @model_validator(mode="after")
    def _a_whole_week(self) -> SaveServiceWhenRequest:
        if [day.day_of_week for day in self.days] != list(range(7)):
            raise ValueError("days are the seven weekdays, Monday first")
        return self

    def to_when(self) -> ServiceWhen:
        return ServiceWhen(
            tuple(
                Day(
                    day.day_of_week,
                    day.offered,
                    tuple(Range(**r.model_dump()) for r in day.ranges),
                )
                for day in self.days
            )
        )


class ServiceWhenResponse(BaseModel):
    days: list[WhenDay]
    #: Whether the practice has one clinician, so the page can say "you".
    one_clinician: bool
    warnings: list[str] = Field(default_factory=list)
