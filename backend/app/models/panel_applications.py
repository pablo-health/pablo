# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Request and response shapes for her panel applications."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from pydantic import AwareDatetime, BaseModel, Field, field_validator

from ..db.platform_models import PANEL_APPLICATION_STATUSES

if TYPE_CHECKING:
    from ..credentialing.panels import PanelApplication


class PanelApplicationResponse(BaseModel):
    """One application to join a payer's panel, as she needs to read it."""

    id: str
    #: ``None`` when the payer has since been removed from her practice.
    payer_name: str | None
    status: str
    #: ``"therapist"`` when the next move is hers. The screen leads on this.
    action_owner: str
    #: ``"clinician"`` for a row she filed and may change; ``"operator"``
    #: for one filed for her, which is read-only to her.
    filed_by: str
    #: Whether this row counts toward ``needs_you``, so the screen groups by
    #: the same rule the count uses.
    needs_you: bool
    #: What it is waiting for, in her words. Written for her when the owner is
    #: hers, so it is shown verbatim rather than mapped through a status label.
    awaiting: str | None = None
    due_at: datetime | None = None
    reference: str | None = None
    submitted_at: datetime | None = None
    effective_at: datetime | None = None
    notes: str | None = None
    #: Days since it went in, or ``None`` if it has not been submitted yet.
    #: This is the answer to the question she actually has, which is whether
    #: the silence means something is wrong — "in review" alone does not say.
    days_since_submitted: int | None = None

    @classmethod
    def of(cls, application: PanelApplication, now: datetime) -> PanelApplicationResponse:
        row = application.row
        return cls(
            id=row.id,
            payer_name=application.payer_name,
            status=row.status,
            action_owner=row.action_owner,
            filed_by=row.filed_by,
            needs_you=application.needs_her(now),
            awaiting=row.awaiting,
            due_at=row.due_at,
            reference=row.reference,
            submitted_at=row.submitted_at,
            effective_at=row.effective_at,
            notes=row.notes,
            days_since_submitted=application.days_since_submitted(now),
        )


class PanelApplicationsResponse(BaseModel):
    """Every application, with the one number the screen leads on.

    ``needs_you`` is reported rather than left to the caller to count, so the
    screen and any reminder built on this cannot disagree about whether she
    owes anything. Zero is a meaningful answer and the screen says so out
    loud: a clinician who owes nothing should be told that, not shown an empty
    table and left to infer it.
    """

    data: list[PanelApplicationResponse]
    needs_you: int


class PanelApplicationUpdate(BaseModel):
    """What she may change on an application she filed.

    ``extra="forbid"`` so a request naming ``filed_by``, ``action_owner`` or
    ``awaiting`` is refused rather than quietly dropped.
    """

    model_config = {"extra": "forbid"}

    status: str | None = None
    reference: str | None = Field(default=None, max_length=80)
    submitted_at: AwareDatetime | None = None
    effective_at: AwareDatetime | None = None
    due_at: AwareDatetime | None = None
    notes: str | None = Field(default=None, max_length=4000)

    @field_validator("status")
    @classmethod
    def _known_status(cls, value: str | None) -> str | None:
        if value is not None and value not in PANEL_APPLICATION_STATUSES:
            raise ValueError(f"Unknown status {value!r}")
        return value


class PanelApplicationCreate(PanelApplicationUpdate):
    """An application she filed herself, against one of her practice's payers."""

    payer_id: uuid.UUID
    status: str = "submitted"
