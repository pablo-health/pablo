# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Patient domain models."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .validators import validate_email, validate_iso_date, validate_phone, validate_status

AllergyStatus = Literal["not_recorded", "nkda", "recorded"]


class AllergyEntry(BaseModel):
    """One recorded allergy."""

    model_config = ConfigDict(str_strip_whitespace=True)

    substance: str = Field(min_length=1, max_length=120)
    reaction: str | None = Field(None, max_length=500)
    severity: Literal["mild", "moderate", "severe"] | None = None
    note: str | None = Field(None, max_length=2000)
    """What has been said about the allergy since, kept with it (a client
    reporting having taken the drug without a reaction, say). The entry
    itself is unchanged by it."""
    source_note_id: str | None = None
    """The note this entry, or its note, was accepted from."""


class UpdateAllergiesRequest(BaseModel):
    """Body for ``PUT /api/patients/{id}/allergies``: the whole allergy record.

    ``recorded`` needs at least one entry; ``nkda`` and ``not_recorded`` take
    none, so an empty list never stands in for "no known drug allergies".
    """

    status: AllergyStatus
    allergies: list[AllergyEntry] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def _entries_match_status(self) -> Self:
        if self.status == "recorded" and not self.allergies:
            raise ValueError("recorded allergies need at least one entry")
        if self.status != "recorded" and self.allergies:
            raise ValueError(f"{self.status} takes no allergy entries")
        return self


class CreatePatientRequest(BaseModel):
    """Request to create a new patient."""

    first_name: str = Field(max_length=255)
    last_name: str = Field(max_length=255)
    email: str | None = Field(None, max_length=255)
    phone: str | None = Field(None, max_length=50)
    status: str = Field("active")
    date_of_birth: str | None = None
    diagnosis: str | None = None
    rate_cents: int | None = Field(None, ge=0)
    sliding_scale_note: str | None = Field(None, max_length=2000)
    superbill_includes_diagnosis: bool | None = None
    pays_without_insurance: bool | None = None
    address_line1: str | None = Field(None, max_length=255)
    address_line2: str | None = Field(None, max_length=255)
    city: str | None = Field(None, max_length=100)
    state: str | None = Field(None, max_length=2)
    postal_code: str | None = Field(None, max_length=10)
    # X12 DMG03 administrative sex code set (M/F/U) — labeled "Sex on
    # insurance card" in the UI. Not a gender-identity field.
    sex: str | None = Field(None, pattern=r"^[MFU]$")
    #: The colleague who will hold the chart; only for someone who schedules for the practice.
    clinician_id: str | None = None

    @field_validator("email")
    @classmethod
    def validate_email_field(cls, v: str | None) -> str | None:
        """Validate email format."""
        return validate_email(v)

    @field_validator("phone")
    @classmethod
    def validate_phone_field(cls, v: str | None) -> str | None:
        """Validate phone format."""
        return validate_phone(v)

    @field_validator("status")
    @classmethod
    def validate_status_field(cls, v: str) -> str:
        """Validate status is one of allowed values."""
        return validate_status(v)

    @field_validator("date_of_birth")
    @classmethod
    def validate_dob(cls, v: str | None) -> str | None:
        """Validate date_of_birth is ISO format."""
        return validate_iso_date(v, "date_of_birth")


class UpdatePatientRequest(BaseModel):
    """Request to update a patient."""

    first_name: str | None = Field(None, min_length=1, max_length=255)
    last_name: str | None = Field(None, min_length=1, max_length=255)
    email: str | None = Field(None, max_length=255)
    phone: str | None = Field(None, max_length=50)
    status: str | None = None
    date_of_birth: str | None = None
    diagnosis: str | None = None
    rate_cents: int | None = Field(None, ge=0)
    sliding_scale_note: str | None = Field(None, max_length=2000)
    superbill_includes_diagnosis: bool | None = None
    pays_without_insurance: bool | None = None
    address_line1: str | None = Field(None, max_length=255)
    address_line2: str | None = Field(None, max_length=255)
    city: str | None = Field(None, max_length=100)
    state: str | None = Field(None, max_length=2)
    postal_code: str | None = Field(None, max_length=10)
    sex: str | None = Field(None, pattern=r"^[MFU]$")

    @field_validator("email")
    @classmethod
    def validate_email_field(cls, v: str | None) -> str | None:
        """Validate email format."""
        return validate_email(v)

    @field_validator("phone")
    @classmethod
    def validate_phone_field(cls, v: str | None) -> str | None:
        """Validate phone format."""
        return validate_phone(v)

    @field_validator("status")
    @classmethod
    def validate_status_field(cls, v: str | None) -> str | None:
        """Validate status is one of allowed values."""
        if v is None:
            return None
        return validate_status(v)

    @field_validator("date_of_birth")
    @classmethod
    def validate_dob(cls, v: str | None) -> str | None:
        """Validate date_of_birth is ISO format."""
        return validate_iso_date(v, "date_of_birth")


class PatientResponse(BaseModel):
    """Patient response model for API endpoints.

    ``deleted_at`` (and ``archived``) are populated only for archived rows:
    the archived listing and a search with ``include_archived``.
    On normal CRUD reads they stay ``None`` because the repository
    filters out soft-deleted rows (THERAPY-nyb).
    """

    id: str
    first_name: str
    last_name: str
    email: str | None = None
    phone: str | None = None
    status: str
    date_of_birth: str | None = None
    diagnosis: str | None = Field(
        default=None, description="The active problems as one line, derived from the problem list"
    )
    allergy_status: AllergyStatus = "not_recorded"
    allergies: list[AllergyEntry] = Field(default_factory=list)
    rate_cents: int | None = None
    sliding_scale_note: str | None = None
    superbill_includes_diagnosis: bool = False
    pays_without_insurance: bool | None = None
    # Set on the single-client read only: whether GET .../coverage would find a plan.
    has_active_coverage: bool | None = None
    session_count: int
    last_session_date: datetime | None = None
    next_session_date: datetime | None = None
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None
    archived: bool = Field(default=False, description="The patient is archived (soft-deleted)")
    # Chart closure (THERAPY-hek). NULL = chart open. Orthogonal to
    # soft-delete: closed charts still appear in list/get responses.
    chart_closed_at: datetime | None = None
    chart_closure_reason: str | None = None
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    sex: str | None = None
    preferred_name: str | None = None
    pronouns: str | None = None
    emergency_contact: str | None = None
    needs_name: bool = Field(
        default=False, description="The chart has no first or no last name yet"
    )
    abilities: list[str] | None = Field(
        default=None, description="What the caller's role lets them do on this client (detail read)"
    )

    @classmethod
    def from_patient(
        cls,
        patient: Patient,
        *,
        deleted_at: datetime | None = None,
    ) -> PatientResponse:
        """Create response from Patient dataclass.

        Pass ``deleted_at`` for archived rows surfaced through
        ``include_deleted=recent``; on the live CRUD path leave it ``None``.
        """
        return cls(
            id=patient.id,
            first_name=patient.first_name,
            last_name=patient.last_name,
            email=patient.email,
            phone=patient.phone,
            status=patient.status,
            date_of_birth=patient.date_of_birth,
            diagnosis=patient.diagnosis,
            allergy_status=cast("AllergyStatus", patient.allergy_status),
            allergies=[AllergyEntry.model_validate(a) for a in patient.allergies],
            rate_cents=patient.rate_cents,
            sliding_scale_note=patient.sliding_scale_note,
            superbill_includes_diagnosis=patient.superbill_includes_diagnosis,
            pays_without_insurance=patient.pays_without_insurance,
            session_count=patient.session_count,
            last_session_date=patient.last_session_date,
            next_session_date=patient.next_session_date,
            created_at=patient.created_at,
            updated_at=patient.updated_at,
            deleted_at=deleted_at,
            archived=deleted_at is not None,
            chart_closed_at=patient.chart_closed_at,
            chart_closure_reason=patient.chart_closure_reason,
            address_line1=patient.address_line1,
            address_line2=patient.address_line2,
            city=patient.city,
            state=patient.state,
            postal_code=patient.postal_code,
            sex=patient.sex,
            preferred_name=patient.preferred_name,
            pronouns=patient.pronouns,
            emergency_contact=patient.emergency_contact,
            needs_name=patient.needs_name,
        )


class PatientListResponse(BaseModel):
    """Response model for list patients endpoint."""

    data: list[PatientResponse]
    total: int
    page: int
    page_size: int


class DeletePatientResponse(BaseModel):
    """Response model for delete patient endpoint."""

    message: str


class DeletePatientRequest(BaseModel):
    """Request body for DELETE /api/patients/{id} (THERAPY-9ig).

    The user must affirmatively attest to having met state-law /
    professional retention obligations before destructive delete
    proceeds. ``acknowledged_retention_obligation`` must be ``True``;
    any other value (including missing) yields a 400.
    """

    acknowledged_retention_obligation: bool = Field(
        ...,
        description=(
            "Set to true to confirm you have met your professional "
            "retention obligations for this patient's record."
        ),
    )


class CloseChartRequest(BaseModel):
    """Request body for POST /api/patients/{id}/close-chart (THERAPY-hek).

    Closure reason is free-form and optional. It is stored on the
    patient row but is **not** copied into audit logs (free-text could
    be PHI-adjacent).
    """

    closure_reason: str | None = Field(None, max_length=2000)


@dataclass
class Patient:
    """
    Patient data model.

    Represents a therapy client/patient. Access (read/write) is
    governed by :class:`PatientClinicianRow` grants in the DB rather
    than a ``user_id`` column on the patient itself — see migration
    ``9dea1edf7fe0``. The "primary clinician" concept is now an
    ``role='primary'`` row in ``patient_clinicians``, not a field
    here.

    Search fields (first_name_lower, last_name_lower) are auto-generated.
    """

    id: str
    first_name: str
    last_name: str
    created_at: datetime
    updated_at: datetime
    first_name_lower: str = ""
    last_name_lower: str = ""
    session_count: int = 0
    email: str | None = None
    phone: str | None = None
    status: str = "active"
    date_of_birth: str | None = None
    #: Derived from the problem list; see ``PatientRow.diagnosis``.
    diagnosis: str | None = None
    allergy_status: str = "not_recorded"
    allergies: list[dict[str, str]] = field(default_factory=list)
    last_session_date: datetime | None = None
    next_session_date: datetime | None = None
    chart_closed_at: datetime | None = None
    chart_closure_reason: str | None = None
    rate_cents: int | None = None
    sliding_scale_note: str | None = None
    superbill_includes_diagnosis: bool = False
    pays_without_insurance: bool | None = None
    origin: str | None = None
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    sex: str | None = None
    #: What the person is called, when it is not their first name; see
    #: ``PatientRow.preferred_name``.
    preferred_name: str | None = None
    #: The pronouns the person uses, in their own words.
    pronouns: str | None = None
    #: Who to call in an emergency, as written; ``None`` when none is recorded.
    emergency_contact: str | None = None

    def __post_init__(self) -> None:
        """Auto-generate search fields if not provided."""
        if not self.first_name_lower and self.first_name:
            self.first_name_lower = self.first_name.lower()
        if not self.last_name_lower and self.last_name:
            self.last_name_lower = self.last_name.lower()

    @property
    def display_name(self) -> str:
        """Return display name as 'First Last'."""
        return f"{self.first_name} {self.last_name}"

    @property
    def needs_name(self) -> bool:
        """The chart has no first or no last name yet.

        A client added from a calendar event with no name typed is charted
        under the event's wording with no last name; this is what shows it
        still needs one. Adding the name in the chart clears it.
        """
        return not self.first_name.strip() or not self.last_name.strip()

    @property
    def formal_name(self) -> str:
        """Return formal name as 'Last, First' (clinical standard)."""
        return f"{self.last_name}, {self.first_name}"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Patient:
        """Create Patient from dictionary."""
        first = data["first_name"]
        last = data["last_name"]
        return cls(
            id=data["id"],
            first_name=first,
            last_name=last,
            created_at=data["created_at"],
            updated_at=data["updated_at"],
            first_name_lower=data.get("first_name_lower", first.lower()),
            last_name_lower=data.get("last_name_lower", last.lower()),
            session_count=data.get("session_count", 0),
            email=data.get("email"),
            phone=data.get("phone"),
            status=data.get("status", "active"),
            date_of_birth=data.get("date_of_birth"),
            diagnosis=data.get("diagnosis"),
            allergy_status=data.get("allergy_status", "not_recorded"),
            allergies=list(data.get("allergies") or []),
            last_session_date=data.get("last_session_date"),
            next_session_date=data.get("next_session_date"),
            chart_closed_at=data.get("chart_closed_at"),
            chart_closure_reason=data.get("chart_closure_reason"),
            rate_cents=data.get("rate_cents"),
            sliding_scale_note=data.get("sliding_scale_note"),
            superbill_includes_diagnosis=bool(data.get("superbill_includes_diagnosis", False)),
            pays_without_insurance=data.get("pays_without_insurance"),
            address_line1=data.get("address_line1"),
            address_line2=data.get("address_line2"),
            city=data.get("city"),
            state=data.get("state"),
            postal_code=data.get("postal_code"),
            sex=data.get("sex"),
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert Patient to dictionary."""
        return asdict(self)
