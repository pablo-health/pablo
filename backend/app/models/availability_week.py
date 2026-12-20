# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Request and response for a clinician's whole week of hours."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictBool, model_validator

from ..scheduling_engine.models.availability import EnforcementLevel
from .availability_rule_params import (  # noqa: TC001 - pydantic reads them at runtime
    CalendarDate,
    DayOfWeek,
    LocationId,
    TimeOfDay,
)

Repeats = Literal["every_week", "two_weeks"]


class WeekBlock(BaseModel):
    """Hours on one weekday in one place. An office block with no office is the first one."""

    model_config = ConfigDict(extra="forbid")

    day_of_week: DayOfWeek
    start: TimeOfDay
    end: TimeOfDay
    place: Literal["office", "video"]
    location_id: LocationId | None = None
    video_from_office: StrictBool | None = None
    week: Literal["a", "b"] | None = None
    enforcement: EnforcementLevel = EnforcementLevel.HARD

    @model_validator(mode="after")
    def _a_real_block(self) -> WeekBlock:
        if self.end <= self.start:
            raise ValueError("end must be after start")
        if self.place == "video" and (
            self.location_id is not None or self.video_from_office is not None
        ):
            raise ValueError("a video block names no office and no video_from_office")
        return self


class WeekBand(BaseModel):
    """A flexible break, shown on the week and changed elsewhere."""

    rule_id: str
    label: str
    duration_minutes: int
    window_start: str
    window_end: str
    days_of_week: list[int]


class SaveWeekRequest(BaseModel):
    """The whole week; on a two-week pattern, both weeks in full."""

    model_config = ConfigDict(extra="forbid")

    repeats: Repeats
    week_a_start: CalendarDate | None = None
    blocks: list[WeekBlock]

    @model_validator(mode="after")
    def _weeks_agree(self) -> SaveWeekRequest:
        if self.repeats == "every_week":
            if any(block.week is not None for block in self.blocks):
                raise ValueError("a week that repeats every week has no Week A or Week B")
        else:
            if self.week_a_start is None:
                raise ValueError("a two-week pattern needs the date Week A starts")
            if any(block.week is None for block in self.blocks):
                raise ValueError("on a two-week pattern every block is in Week A or Week B")
        return self


class WeekResponse(BaseModel):
    user_id: str
    name: str
    timezone: str
    can_edit: bool
    repeats: Repeats
    week_a_start: str | None
    blocks: list[WeekBlock]
    bands: list[WeekBand]


class WeekClinician(BaseModel):
    user_id: str
    name: str


class WeekClinicians(BaseModel):
    data: list[WeekClinician]
