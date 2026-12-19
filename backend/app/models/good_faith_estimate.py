# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Request and response shapes for Good Faith Estimates."""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from ..claims.good_faith_estimate import EstimateLine, over_by_300

if TYPE_CHECKING:
    from ..db.good_faith_estimate_models import GoodFaithEstimateRow


class EstimateLineModel(BaseModel):
    description: str = Field(min_length=1, max_length=300)
    service_code: str | None = Field(None, max_length=20)
    unit_cents: int | None = Field(None, ge=0)
    quantity: int = Field(1, ge=1, le=400)
    total_cents: int | None = None

    def to_line(self) -> EstimateLine:
        return EstimateLine(
            description=self.description,
            service_code=self.service_code,
            unit_cents=self.unit_cents,
            quantity=self.quantity,
        )


class GoodFaithEstimateResponse(BaseModel):
    id: str
    patient_id: str
    status: str
    trigger: str
    delivered_via: str | None
    due_by: date | None
    overdue: bool = False
    period_start: date
    period_end: date
    line_items: list[EstimateLineModel]
    diagnosis_codes: list[str]
    total_cents: int | None
    issued_at: datetime | None
    supersedes_id: str | None
    created_at: datetime
    reissue_reason: str | None = None
    acknowledged_at: datetime | None = None
    #: On an issued estimate read by the clinician: charges posted inside its period.
    billed_cents: int | None = None
    over_by_300: bool = False
    #: On the practice's drafts list only, so a dashboard can name the client.
    patient_name: str | None = None

    @classmethod
    def from_row(
        cls, row: GoodFaithEstimateRow, today: date | None = None, billed: int | None = None
    ) -> GoodFaithEstimateResponse:
        return cls(
            id=row.id,
            patient_id=row.patient_id,
            status=row.status,
            trigger=row.trigger,
            delivered_via=row.delivered_via,
            due_by=row.due_by,
            overdue=bool(
                today is not None
                and row.status == "draft"
                and row.due_by is not None
                and row.due_by < today
            ),
            period_start=row.period_start,
            period_end=row.period_end,
            line_items=[EstimateLineModel.model_validate(item) for item in row.line_items],
            diagnosis_codes=list(row.diagnosis_codes),
            total_cents=row.total_cents,
            issued_at=row.issued_at,
            supersedes_id=row.supersedes_id,
            created_at=row.created_at,
            reissue_reason=row.reissue_reason,
            acknowledged_at=row.acknowledged_at,
            billed_cents=billed,
            over_by_300=billed is not None and over_by_300(billed, row.total_cents),
        )


class GoodFaithEstimateListResponse(BaseModel):
    data: list[GoodFaithEstimateResponse]


class CreateGoodFaithEstimateRequest(BaseModel):
    """A clinician's draft. ``requested`` marks a client's request (due in 3 business days).

    With no lines, the draft is filled from the client's next booking.
    """

    requested: bool = False
    period_start: date | None = None
    period_end: date | None = None
    line_items: list[EstimateLineModel] | None = Field(None, max_length=20)


class UpdateGoodFaithEstimateRequest(BaseModel):
    period_start: date | None = None
    period_end: date | None = None
    line_items: list[EstimateLineModel] | None = Field(None, min_length=1, max_length=20)
    diagnosis_codes: list[str] | None = Field(None, max_length=12)


class EstimateIncompleteResponse(BaseModel):
    message: str
    missing: list[str]


class PacketEstimateResponse(BaseModel):
    """The estimate page in the intake packet: what the client reads, and the digest they sign."""

    item_id: str
    client_name: str
    client_date_of_birth: date | None
    period_start: date
    period_end: date
    line_items: list[EstimateLineModel]
    total_cents: int
    provider: dict[str, str | None]
    content_digest: str


class SignPacketEstimateRequest(BaseModel):
    """``content_digest`` is the one the page was shown with; a changed estimate is refused."""

    model_config = ConfigDict(extra="forbid")

    signer_role: str = Field("patient", max_length=16)
    typed_name: str = Field(max_length=160)
    affirm: bool = False
    content_digest: str = Field(min_length=64, max_length=64)


class PacketEstimateSignedResponse(BaseModel):
    signature_id: str
    estimate: GoodFaithEstimateResponse
