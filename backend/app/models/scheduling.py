# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Scheduling API request/response models (Pydantic)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, Field, field_validator, model_validator

# Runtime import: Pydantic resolves this annotation at runtime for validation,
# so it cannot live in a TYPE_CHECKING block.
from ..scheduling_engine.models.appointment import AppointmentStatus  # noqa: TC001
from ..scheduling_engine.models.availability import EnforcementLevel, RuleType  # noqa: TC001
from .availability_rule_params import TaggedAvailabilityRule
from .enums import SessionStatus  # noqa: TC001

# The patient-facing projection of an appointment lives with its sibling for
# ``patients`` and with the column decisions behind both — see
# ``app.models.patient_facing``.
from .patient_facing import PatientAppointmentResponse  # noqa: TC001
from .validators import (
    normalize_service_code,
    validate_visit_diagnosis_codes,
    validate_visit_modifiers,
)

# 11 office, 02 telehealth other than home, 10 telehealth in home. Closed —
# payers deny claims on a missing or unrecognized place-of-service code, so
# an unknown value is rejected here rather than reaching storage.
PlaceOfServiceCode = Literal["11", "02", "10"]

#: Place-of-service codes for a visit held by video or phone.
TELEHEALTH_PLACES: frozenset[str] = frozenset({"02", "10"})


def is_telehealth(
    *, provider: str | None, video_link: str | None, place_of_service: str | None
) -> bool:
    """Whether a visit is telehealth: a video service, a video link, or a telehealth place."""
    return bool(provider or video_link or place_of_service in TELEHEALTH_PLACES)


class VisitCodingFields(BaseModel):
    """Billing codes a clinician records on a visit.

    Shared between the two surfaces that write them — a standalone edit on
    the appointment (:class:`UpdateAppointmentRequest`) and note creation
    (``CreateStandaloneNoteRequest``) — so both validate identically and
    converge on the same stored fields. Every field is optional, and an unset
    field leaves the visit's code as it was.

    One code is ever filled in for the clinician: a booking that names an
    appointment type and says nothing about where the session happens takes
    the place of service that type was last booked with, the exact code
    (``app.scheduling_engine.services.type_place``). Nothing else infers or
    defaults a code, so an unset visit otherwise stays unset.
    """

    service_code: str | None = Field(default=None, max_length=10)
    modifiers: list[str] | None = None
    unit_count: int | None = Field(default=None, ge=1)
    place_of_service: PlaceOfServiceCode | None = None
    diagnosis_codes: list[str] | None = None

    @field_validator("modifiers")
    @classmethod
    def _validate_modifiers(cls, v: list[str] | None) -> list[str] | None:
        return validate_visit_modifiers(v)

    @field_validator("diagnosis_codes")
    @classmethod
    def _validate_diagnosis_codes(cls, v: list[str] | None) -> list[str] | None:
        return validate_visit_diagnosis_codes(v)


class StartSessionFromAppointmentRequest(BaseModel):
    """Optional body for starting a session from an appointment.

    The note_type picks the registry key used for note generation; if
    omitted the session falls back to the appointment default (SOAP).
    """

    note_type: str | None = None
    #: Whether the session will be recorded. A session started only to write
    #: its note by hand says ``False``, and so is not refused for a client who
    #: declined AI-assisted notes.
    recording: bool = True
    #: The clinician will ask the client about AI-assisted notes once
    #: recording starts, so the answer is on the recording. The only way to
    #: record a video session for a client with no answer on file.
    asking_consent_on_recording: bool = False


class CreateAppointmentRequest(BaseModel):
    """Request to create a single appointment."""

    patient_id: str
    title: str
    start_at: datetime
    end_at: datetime
    duration_minutes: int = Field(ge=1, le=480)
    #: Which appointment type this books. When given it is authoritative:
    #: ``session_type`` is taken from the type's name rather than the caller's,
    #: so the id and the label cannot disagree.
    appointment_type_id: str | None = None
    session_type: str = "individual"
    video_link: str | None = None
    video_platform: str | None = None
    #: Which video service should make the room — ``google_meet``, ``zoom``,
    #: ``doxy_me`` or ``manual``. Omit to use the clinician's own default.
    #: Ignored when ``video_link`` is set: a link the clinician typed is the
    #: room, whatever any preference says.
    provider: str | None = None
    #: Where the visit happens. 02 or 10 is a video visit and gets a room from
    #: the clinician's default service; anything else gets none unless a
    #: ``provider`` or ``video_link`` says otherwise.
    place_of_service: PlaceOfServiceCode | None = None
    notes: str | None = None
    note_type: str | None = None
    #: Values for the note type's declared inputs.
    note_inputs: dict[str, str] | None = None
    #: The clinician has been shown the conflicting availability rules and
    #: confirmed they want this booking anyway. Defaults to False, so a
    #: caller that says nothing gets exactly today's behaviour: a hard rule
    #: still refuses the booking.
    rule_override: bool = False


class CreateRecurringAppointmentRequest(BaseModel):
    """Request to create a recurring appointment series."""

    patient_id: str
    title: str
    start_at: datetime
    end_at: datetime
    duration_minutes: int = Field(ge=1, le=480)
    session_type: str = "individual"
    video_link: str | None = None
    video_platform: str | None = None
    notes: str | None = None
    note_type: str | None = None
    frequency: str  # weekly | biweekly | monthly
    timezone: str  # IANA timezone e.g. "America/New_York"
    end_date: str | None = None  # YYYY-MM-DD
    count: int | None = Field(default=None, ge=1, le=104)
    #: The clinician has been shown the conflicting availability rules and
    #: confirmed they want this booking anyway. Defaults to False, so a
    #: caller that says nothing gets exactly today's behaviour: a hard rule
    #: still refuses the booking.
    rule_override: bool = False


class EditSeriesRequest(BaseModel):
    """Request to edit all future occurrences in a series."""

    title: str | None = None
    session_type: str | None = None
    video_link: str | None = None
    video_platform: str | None = None
    notes: str | None = None
    note_type: str | None = None


class UpdateAppointmentRequest(VisitCodingFields):
    """Request to update an appointment.

    Inherits the billing-code fields from :class:`VisitCodingFields` — this
    is the "standalone edit on the visit" surface for after-the-fact
    correction and for visits that never get a note.
    """

    title: str | None = None
    patient_id: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    duration_minutes: int | None = Field(default=None, ge=1, le=480)
    #: Re-type a booked appointment. Authoritative when given: ``session_type``
    #: follows the type's name so the two cannot drift apart.
    appointment_type_id: str | None = None
    session_type: str | None = None
    video_link: str | None = None
    video_platform: str | None = None
    #: Move the appointment to a different video service. Its old room is
    #: released and the new service makes one. Ignored when the appointment
    #: has a link the clinician pasted.
    provider: str | None = None
    notes: str | None = None
    note_type: str | None = None
    #: Values for the note type's declared inputs.
    note_inputs: dict[str, str] | None = None
    status: AppointmentStatus | None = None
    #: The clinician has been shown the conflicting availability rules and
    #: confirmed they want this booking anyway. Defaults to False, so a
    #: caller that says nothing gets exactly today's behaviour: a hard rule
    #: still refuses the booking.
    rule_override: bool = False


class AppointmentResponse(BaseModel):
    """API response for an appointment."""

    id: str
    user_id: str
    patient_id: str
    title: str
    # Display name of the patient, resolved server-side so clients can label
    # events without holding the full patient roster. None when the patient
    # could not be resolved (e.g. no live grant for the caller).
    patient_name: str | None = None
    start_at: datetime
    end_at: datetime
    duration_minutes: int
    status: str
    session_type: str
    #: When a pending appointment stops holding its slot. None for every
    #: other status.
    pending_expires_at: datetime | None = None
    #: A cancelled occurrence of a series that the series carries on past.
    skipped: bool = False
    video_link: str | None = None
    video_platform: str | None = None
    #: Which video service made the room, when one did.
    provider: str | None = None
    #: The vendor's handle for the meeting. Shown to the clinician's own app
    #: so a companion can pair a recording to the right appointment; it opens
    #: nothing on its own.
    meeting_external_id: str | None = None
    notes: str | None = None
    note_type: str = "soap"
    note_inputs: dict[str, str] | None = None
    recurrence_rule: str | None = None
    recurring_appointment_id: str | None = None
    recurrence_index: int | None = None
    is_exception: bool = False
    google_event_id: str | None = None
    google_sync_status: str | None = None
    ical_uid: str | None = None
    ical_source: str | None = None
    ical_sync_status: str | None = None
    ehr_appointment_url: str | None = None
    #: Set when the appointment follows an event on another calendar; its
    #: time comes from there, so it is not moved in Pablo.
    outside_source: str | None = None
    outside_event_id: str | None = None
    session_id: str | None = None
    #: Lifecycle of the linked session, so a client can tell "being recorded"
    #: from "ended, note in progress" without fetching each session. None when
    #: there is no session or the caller can't see it.
    session_status: SessionStatus | None = None
    service_code: str | None = None
    modifiers: list[str] | None = None
    unit_count: int | None = None
    place_of_service: str | None = None
    diagnosis_codes: list[str] | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    # Messages from soft-enforcement availability rules the booking violated.
    # Empty when nothing was violated, no rules are configured, or availability
    # rules didn't run at all (e.g. a series occurrence).
    warnings: list[str] = Field(default_factory=list)


class AppointmentListResponse(BaseModel):
    """Response for a list of appointments."""

    data: list[AppointmentResponse]
    total: int


# --- Availability rule models ---


#: Request to create an availability rule: the tagged union itself, so
#: FastAPI validates ``params`` against the rule type before anything is
#: stored and answers a malformed rule with a 422 naming the field. The
#: scoping fields ``appointment_type_id`` and ``allow_other_types`` ride on
#: the union's shared base, so every rule type accepts them.
CreateAvailabilityRuleRequest = TaggedAvailabilityRule


class UpdateAvailabilityRuleRequest(BaseModel):
    """Request to update an availability rule.

    Every field is optional, so this can't be the tagged union: PATCH may
    carry params without a rule type, and the surfaces that edit one row
    do. The route resolves the effective rule type from the stored rule
    and validates params through :func:`validate_rule_params` — the same
    union, reached the only other way it can be.

    Omitting a field leaves it alone, ``appointment_type_id`` included,
    which means this cannot widen a type-scoped rule back to practice-wide.
    Delete and recreate for that; a rule silently losing its scope is the
    failure mode worth designing out.
    """

    rule_type: RuleType | None = None
    enforcement: EnforcementLevel | None = None
    params: dict[str, Any] | None = None
    appointment_type_id: str | None = None
    allow_other_types: bool | None = None


class AvailabilityRuleResponse(BaseModel):
    """API response for an availability rule.

    ``warnings`` is what the practice should know about what it just wrote —
    an exclusive window that leaves other appointment types nowhere to go,
    say. Empty on reads and on any rule that takes nothing away.
    """

    id: str
    user_id: str
    rule_type: str
    enforcement: str
    params: dict[str, Any]
    appointment_type_id: str | None = None
    allow_other_types: bool = True
    warnings: list[str] = Field(default_factory=list)
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AvailabilityRuleListResponse(BaseModel):
    """Response for a list of availability rules."""

    data: list[AvailabilityRuleResponse]
    total: int


class ParseAvailabilityRulesRequest(BaseModel):
    """Request to parse a natural-language sentence into rule proposals."""

    text: str = Field(min_length=1, max_length=1000)


class ProposedAvailabilityRule(BaseModel):
    """A single rule proposal parsed from natural language, pending confirm.

    Never persisted directly -- the caller confirms (optionally editing
    it first) through the existing create-rule endpoint. The two scoping
    fields carry through to that call unchanged, so a proposal the parser
    bound to one appointment type is confirmed as that same rule.
    """

    rule_type: str
    enforcement: str
    params: dict[str, Any]
    human_summary: str
    #: The appointment type this proposal is scoped to, resolved by the
    #: parser against the practice's own types. None is practice-wide.
    appointment_type_id: str | None = None
    #: False on a type-scoped working-hours proposal whose sentence gave
    #: the window to that type alone.
    allow_other_types: bool = True


class ParseReadingResponse(BaseModel):
    """One meaning of an ambiguous sentence and the rules it would store."""

    label: str
    proposals: list[ProposedAvailabilityRule]


class ParseAvailabilityRulesResponse(BaseModel):
    """Response for a natural-language availability-rule parse.

    Semantic outcomes are always HTTP 200: ``proposals`` may be empty with
    a ``could_not_parse`` reason instead -- that's a product outcome, not a
    transport error. ``exclusive`` and ``existing_conflicting_rules``
    support "I ONLY meet on..." phrasing: when true, existing working-hours
    rules for days not covered by the proposals are surfaced here so the
    confirm UI can flag them, without the parser ever proposing to delete
    or modify them.
    """

    proposals: list[ProposedAvailabilityRule]
    could_not_parse: str | None = None
    refusal_reason: str | None = Field(
        default=None,
        description=(
            "Why a sentence was refused, when it was: 'ambiguous' (no "
            "boundary to write down), 'out_of_scope' (about who may book "
            "rather than when slots exist), or 'multi_intent' (an "
            "availability rule bundled with an unrelated request). Lets a "
            "caller say something specific instead of a generic failure."
        ),
    )
    exclusive: bool = False
    existing_conflicting_rules: list[AvailabilityRuleResponse] = Field(default_factory=list)
    unknown_appointment_type: str | None = Field(
        default=None,
        description=(
            "On an 'unknown_appointment_type' refusal, the kind of appointment "
            "the sentence named, so the caller can offer to create it and "
            "parse again."
        ),
    )
    readings: list[ParseReadingResponse] = Field(
        default_factory=list,
        description=(
            "On an 'ambiguous' refusal between two meanings, both meanings "
            "with the rules each would store, for the therapist to choose "
            "from. Empty otherwise; never present alongside proposals."
        ),
    )


class CheckConflictsRequest(BaseModel):
    """Request to check scheduling conflicts."""

    start_at: datetime
    end_at: datetime


class ConflictResponse(BaseModel):
    """A single conflict in the response."""

    rule_type: str
    enforcement: str
    message: str


class CheckConflictsResponse(BaseModel):
    """Response for conflict checking."""

    conflicts: list[ConflictResponse]
    has_hard_conflicts: bool
    # False when the practice has no availability rules at all — booking stays
    # permissive either way, but this distinguishes "nothing to check against"
    # from "checked and clear".
    configured: bool


class TimeSlotResponse(BaseModel):
    """A single available time slot."""

    start: str
    end: str


class FreeSlotsResponse(BaseModel):
    """Response for free slot computation."""

    date: str
    duration_minutes: int
    slots: list[TimeSlotResponse]
    total: int
    # False when the practice has no availability rules at all — an empty
    # slots list otherwise reads identically whether nothing is set up or
    # the day is simply full. False here means "point the caller at
    # availability settings", not "fully booked".
    configured: bool


class FloatingBlockResponse(BaseModel):
    """Where one floating block sits on a date.

    ``state`` is floating (settled into the earliest free stretch), pinned
    (set to a start for this date), skipped (nothing protected this date)
    or unplaced (no free stretch of its length is left). ``start`` and
    ``end`` are UTC instants, absent when skipped or unplaced.
    """

    rule_id: str
    label: str
    date: date
    state: Literal["floating", "pinned", "skipped", "unplaced"]
    duration_minutes: int
    window_start: str
    window_end: str
    start: datetime | None = None
    end: datetime | None = None


class FloatingBlocksResponse(BaseModel):
    date: date
    blocks: list[FloatingBlockResponse]


class FloatingBlockExceptionRequest(BaseModel):
    """Pin a floating block to a start for one date, or skip it that date."""

    start: Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")] | None = None
    skip: Literal[True] | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.start is None) == (self.skip is None):
            raise ValueError("send either start or skip")
        return self


# --- Appointment type models ---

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

    @field_validator("cpt")
    @classmethod
    def _normalize_cpt(cls, v: str | None) -> str | None:
        return normalize_service_code(v)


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


# --- Scheduling policy models ---


class SchedulingPolicyResponse(BaseModel):
    """The practice's scheduling policy.

    Always complete: an unconfigured practice gets the defaults rather than
    nulls, so a client never has to know which fields have been saved.
    """

    min_notice_hours: int
    max_horizon_days: int
    cancel_cutoff_hours: int
    reschedule_cutoff_hours: int
    pending_hold_hours: int
    self_book_existing: bool
    self_book_new: bool
    self_book_mode: str
    new_patient_flow: str
    intake_forms_due_hours: int


class UpdateSchedulingPolicyRequest(BaseModel):
    """Partial update. An omitted field keeps its current value."""

    min_notice_hours: int | None = Field(None, ge=0, le=MAX_NOTICE_HOURS)
    max_horizon_days: int | None = Field(None, gt=0, le=MAX_HORIZON_DAYS)
    cancel_cutoff_hours: int | None = Field(None, ge=0)
    reschedule_cutoff_hours: int | None = Field(None, ge=0)
    pending_hold_hours: int | None = Field(None, gt=0)
    self_book_existing: bool | None = None
    #: Separate from ``self_book_existing`` on purpose: letting a stranger put
    #: a first appointment on the calendar is a different decision from
    #: letting a known patient rebook.
    self_book_new: bool | None = None
    self_book_mode: Literal["request", "auto"] | None = None
    new_patient_flow: Literal["consult", "intake"] | None = None
    intake_forms_due_hours: int | None = Field(None, ge=0)


# --- Google Calendar models ---


class GoogleCalendarAuthResponse(BaseModel):
    """Response containing the Google OAuth authorization URL."""

    auth_url: str


class GoogleCalendarStatusResponse(BaseModel):
    """Response for Google Calendar connection status."""

    connected: bool
    follow_calendar_id: str | None = Field(
        default=None,
        description=(
            "The calendar whose sessions are brought in and followed, or none. "
            "``primary`` is the main calendar before a read has resolved its id"
        ),
    )
    import_granted: bool = Field(
        default=False,
        description="Whether the connection can read events, which following needs",
    )
    calendar_id: str | None = None
    calendar_name: str | None = Field(
        default=None,
        description=(
            "A name to show instead of the id, when the id is not worth "
            "showing. Set for a Pablo-made calendar, whose id is an opaque "
            "hash; absent for the therapist's own calendar, whose id is "
            "their email address and reads better than any label"
        ),
    )
    last_synced_at: datetime | None = None
    write_target: str | None = None
    busy: bool | None = Field(
        default=None,
        description=(
            "Whether the connection holds the free/busy grant. With "
            "write_target, what Google has granted — so the setup screen can "
            "tell a change that needs Google again from one that does not"
        ),
    )
    event_titling: str | None = Field(
        default=None,
        description=(
            "How sessions will actually read — the stored choice, unless it "
            "is being held back for want of a fresh confirmation"
        ),
    )
    titling_needs_attestation: bool = Field(
        default=False,
        description=(
            "The connection holds a full-name preference attested for a "
            "different Google account, so names are not being written until "
            "it is confirmed again for this one"
        ),
    )
    titling_attestation_statement: str | None = Field(
        default=None,
        description=(
            "The exact wording a therapist confirms to choose full names. "
            "Shown beside the confirmation and recorded with it, so the "
            "screen and the audit record cannot disagree"
        ),
    )
    read_error: str | None = Field(
        default=None,
        description=(
            "What kind of failure the last read of the calendar ended in "
            "(access_revoked, calendar_not_found, read_failed), while reads "
            "keep failing; none once a read works. A kind, never the message"
        ),
    )
    reads_paused: bool = Field(
        default=False,
        description=(
            "Scheduled reads have stopped after repeated failures. A read on "
            "request, or connecting again, starts them"
        ),
    )


class SetEventTitlingRequest(BaseModel):
    """How the therapist wants their sessions to read on the calendar."""

    style: str = Field(description="generic, initials, or full")
    attested: bool = Field(
        default=False,
        description=(
            "Set when choosing 'full': the therapist confirming the connected "
            "account is covered by an agreement their own practice holds. "
            "Required for that choice and recorded as evidence."
        ),
    )


class SetEventTitlingResponse(BaseModel):
    """The stored choice, and what changing it did to events already pushed."""

    style: str
    events_retitled: int = Field(
        default=0,
        description="Future events rewritten because the choice narrowed what they say",
    )
    events_not_retitled: int = Field(
        default=0,
        description="Future events the calendar would not update — retrying is safe",
    )


class GoogleChangeResolutionRequest(BaseModel):
    """How the therapist settles a Google Calendar change Pablo did not follow."""

    resolution: Literal["keep_pablo", "accept_google"] = Field(
        description=(
            "keep_pablo: keep the session as Pablo has it (undoing a cancellation "
            "and putting the event back in Google). accept_google: go with what "
            "Google Calendar says."
        )
    )


class HeldRemovalsResponse(BaseModel):
    """Upcoming sessions deleted from Google Calendar in bulk and held for review."""

    count: int


class GoogleCalendarConsentOption(BaseModel):
    """One choice a therapist can make about what Pablo may do.

    ``promise`` is generated from the provider's own declaration of how the
    underlying grant is limited, so a choice whose grant reaches further
    than the feature cannot be described as though it doesn't.
    """

    id: str
    promise: str


class GoogleCalendarConsentOptionsResponse(BaseModel):
    """The choices offered on connect, and the promise each one carries."""

    write_targets: list[GoogleCalendarConsentOption]
    busy: GoogleCalendarConsentOption
    default_write_target: str
    busy_default: bool


# --- Calendar practice-import models ---


class ImportPatientChoice(BaseModel):
    """An existing patient a series may belong to."""

    patient_id: str
    display_name: str
    date_of_birth: date | None = None


class SeriesMatchResponse(BaseModel):
    """Which existing patient a proposed series is, as far as Pablo can tell.

    ``patient`` is set only when the match is certain on more than a name.
    Otherwise ``possible`` lists the patients it could be, for the therapist
    to choose between — with ``suggested_patient_id`` preselected when a name
    alone pointed at one of them. Both empty means nobody matched and the
    series is a new client.

    ``seen_by`` is set instead when the series is certainly a client of the
    practice whom the caller does not see: it names the clinicians who do,
    and the series can be neither imported nor made a new client. Only
    charts the caller sees are ever listed in ``patient`` or ``possible``.
    """

    patient: ImportPatientChoice | None = None
    possible: list[ImportPatientChoice] = Field(default_factory=list)
    suggested_patient_id: str | None = Field(
        default=None,
        description="One of ``possible`` to preselect: it matched on name alone",
    )
    seen_by: list[str] | None = Field(
        default=None,
        description=(
            "Set when this is a client of the practice the caller does not see: the "
            "clinicians who do. Empty when nobody holds a grant"
        ),
    )


class SuggestedNameResponse(BaseModel):
    """A new client's name to fill in, as far as an event title plainly says.

    A part the title doesn't give whole is empty: "Jane S." gives a first name
    and no last name.
    """

    first_name: str
    last_name: str


#: The most a new client's first or last name may run to: the chart column.
NEW_CLIENT_NAME_MAX = 255


class ProposedSeriesResponse(BaseModel):
    """One candidate client series a scan found.

    ``summary`` is the calendar's own wording, carried here so a person can
    read it and decide. It is never stored, logged, or sent anywhere else.
    """

    candidate_key: str
    summary: str
    source_identifier: str = Field(
        description="How a confirmed series is remembered. Hand it back on confirm"
    )
    match: SeriesMatchResponse
    suggested_name: SuggestedNameResponse | None = Field(
        default=None,
        description=(
            "A first and last name to fill in if this becomes a new client. Set only "
            "when the summary plainly gives a whole name part; a part it does not is empty"
        ),
    )
    weekday: int = Field(description="Monday is 0, matching Python's weekday()")
    local_start_time: str = Field(description="HH:MM in the calendar's timezone")
    duration_minutes: int
    cadence: str = Field(description="weekly or biweekly")
    occurrences_in_window: int
    occurrences_ahead: int = Field(description="Occurrences still to come — the importable ones")
    first_future_start: datetime | None
    last_seen: datetime
    recurrence_rule: str
    status: str = Field(description="active, or looks_finished for a series that appears over")
    confidence: float = Field(description="Structural score. Orders the list; hides nothing")
    preselected: bool


class ImportProposalResponse(BaseModel):
    """What a scan of the calendar suggests the practice looks like.

    Returned and then forgotten. Nothing here is written down until a
    person confirms a subset of it.
    """

    series: list[ProposedSeriesResponse]
    left_alone: int = Field(description="Events that matched nothing — a count, never their titles")
    events_read: int
    partial: bool = Field(
        description="True when a cap was hit and this describes part of the calendar"
    )
    lookback_days: int
    horizon_days: int
    timezone: str


class ImportConsentRequiredResponse(BaseModel):
    """Reading event content was never granted, so nothing was read.

    Carries the URL that asks for it — an incremental grant on top of what
    the connection already holds.
    """

    needs_consent: bool = True
    capability: str = "import"
    auth_url: str


#: A provider's series id can run to 1024 characters; this leaves room for
#: its prefix. The column is unbounded text; this only bounds a request.
MAX_SOURCE_IDENTIFIER = 2048


class ConfirmImportSeries(BaseModel):
    """One series a therapist chose to import.

    The proposal is not stored, so a confirmation carries what it needs.
    Everything here is checked before anything is written.
    """

    candidate_key: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=255)
    patient_id: str | None = Field(
        default=None, description="An existing patient this series belongs to; none creates one"
    )
    new_client_first_name: str | None = Field(
        default=None,
        max_length=NEW_CLIENT_NAME_MAX,
        description="A new client's first name, as typed. Ignored with patient_id",
    )
    new_client_last_name: str | None = Field(
        default=None,
        max_length=NEW_CLIENT_NAME_MAX,
        description="A new client's last name, as typed. Ignored with patient_id",
    )
    source_identifier: str | None = Field(
        default=None,
        max_length=MAX_SOURCE_IDENTIFIER,
        description="The scan's source_identifier for this series",
    )
    start_at: datetime = Field(description="First occurrence to create — must be in the future")
    duration_minutes: int = Field(ge=5, le=480)
    cadence: str = Field(description="weekly, biweekly, or monthly")
    occurrences: int = Field(ge=1, le=104)
    timezone: str = Field(default="UTC", max_length=64)


class ConfirmImportRequest(BaseModel):
    """The subset of a proposal to turn into patients and appointments.

    ``not_clients`` carries the ``source_identifier`` of each series marked
    as not a client, to be remembered so it is not proposed again.
    """

    series: list[ConfirmImportSeries] = Field(default_factory=list, max_length=200)
    not_clients: list[Annotated[str, Field(min_length=1, max_length=MAX_SOURCE_IDENTIFIER)]] = (
        Field(default_factory=list, max_length=200)
    )

    @model_validator(mode="after")
    def _something_to_confirm(self) -> Self:
        if not self.series and not self.not_clients:
            msg = "Confirm at least one series"
            raise ValueError(msg)
        return self


class ConfirmedSeriesResponse(BaseModel):
    """What one confirmed series became."""

    candidate_key: str
    patient_id: str
    appointments_created: int


class ConfirmImportResponse(BaseModel):
    """What the confirmation created, and what it could not."""

    confirmed: list[ConfirmedSeriesResponse]
    patients_created: int
    appointments_created: int
    skipped: list[str] = Field(
        default_factory=list,
        description=(
            "Candidate keys whose recurring series could not be created — a "
            "collision with something already booked. Keys only, never titles."
        ),
    )
    already_scheduled: list[str] = Field(
        default_factory=list,
        description=(
            "Candidate keys the patient already had booked in the same slot, so "
            "nothing was added for them. Keys only, never titles."
        ),
    )


class BusyWindowResponse(BaseModel):
    """One stretch of time the calendar shows as busy.

    Times only — the BUSY grant is structurally incapable of carrying a
    title, attendee, or any other content.
    """

    start: datetime
    end: datetime


class BusyWindowsResponse(BaseModel):
    """Busy windows over a requested range."""

    windows: list[BusyWindowResponse]


class BusyWindowsNotGrantedResponse(BaseModel):
    """BUSY was never granted for this connection — declined at connect, or
    the connection predates the choice. Unlike IMPORT, BUSY is never asked
    for incrementally, so there is no consent URL to hand back; the caller
    falls back to whatever it can build without this endpoint.
    """

    granted: bool = False


# --- iCal sync models ---


class ConfigureICalRequest(BaseModel):
    """Request to configure an iCal feed URL."""

    ehr_system: str
    feed_url: str = Field(min_length=1, max_length=500)


class UnmatchedEvent(BaseModel):
    """An iCal event that couldn't be matched to a patient."""

    ical_uid: str
    client_identifier: str
    start_at: datetime
    ehr_appointment_url: str = ""


class ICalSyncResponse(BaseModel):
    """Response from an iCal sync operation."""

    created: int
    updated: int
    deleted: int
    unchanged: int
    unmatched_events: list[UnmatchedEvent]
    errors: list[str] = Field(default_factory=list)


class ICalConnectionStatus(BaseModel):
    """Status of a single iCal feed connection."""

    ehr_system: str
    connected: bool
    last_synced_at: datetime | None = None
    last_sync_error: str | None = None
    title_style: str | None = Field(
        default=None,
        description=(
            "How the feed names clients, as of its last read: initials, names or "
            "codes. Initials never identify one client, so every session is asked about"
        ),
    )


class ICalStatusResponse(BaseModel):
    """Response for all iCal connections."""

    connections: list[ICalConnectionStatus]


class ResolveClientRequest(BaseModel):
    """Request to manually map a client identifier to a patient."""

    ehr_system: str
    client_identifier: str
    patient_id: str


class ICalConfigureResponse(BaseModel):
    """Response from configuring an iCal feed."""

    message: str
    event_count: int
    ehr_system: str


class ImportClientsResponse(BaseModel):
    """Response from importing clients via CSV/zip."""

    imported: int
    updated: int
    skipped: int
    mappings_created: int
    errors: list[str] = Field(default_factory=list)


class PatientAppointmentListResponse(BaseModel):
    """The patient's own appointments, soonest first."""

    data: list[PatientAppointmentResponse]
    total: int


class PatientSlotResponse(BaseModel):
    """One bookable opening, as an unauthenticated-adjacent caller may see it.

    **Times only, and that is the entire security property.** Free slots are
    computed from the WHOLE diary — a slot is free precisely because no other
    patient holds it — so the computation necessarily reads every appointment
    in the practice. What comes back must carry nothing about the appointments
    that shaped it: no patient names, no ids, no status, not even a count of
    what was excluded. Two instants and a duration.

    That is why this is a model with three fields rather than a projection of
    :class:`~app.scheduling_engine.models.conflict.TimeSlot`. ``TimeSlot`` grew
    an ``over_cap`` flag once already; a model that inherits or spreads would
    have started returning it, and "how full is my therapist's day" is not the
    patient's to read.
    """

    start_at: datetime
    end_at: datetime
    duration_minutes: int


class PatientSlotListResponse(BaseModel):
    """The openings a patient could book on one date.

    ``configured`` is deliberately absent. The engine distinguishes "this
    clinician has no availability rules at all" from "the rules leave nothing
    open today", and that difference is operational — it tells a clinician to
    go set their hours. To a patient both mean "nothing to book", and saying
    which would leak whether the practice has finished setting itself up.
    """

    data: list[PatientSlotResponse]
    total: int


class PatientBookableTypeResponse(BaseModel):
    """A kind of appointment this practice lets its patients book for themselves.

    Name and length, because those are the two things a patient chooses
    between. Deliberately NOT a projection of
    :class:`~app.scheduling_engine.models.appointment_type.AppointmentType`:
    that carries ``default_fee_cents``, ``cpt`` and the per-type offer windows,
    none of which a patient picking a time is being asked to reason about, and
    the fee in particular is resolved per patient elsewhere.

    The two window fields are the effective ones a booking of this type
    answers to: the stricter of the type's and the practice's.
    """

    name: str
    duration_minutes: int
    min_notice_hours: int
    max_horizon_days: int


class PatientBookingOptionsResponse(BaseModel):
    """What this practice lets a patient do with their own appointments.

    Answered whether or not self-booking is on, which is the entire reason it
    is a route rather than an inference from the first 403. A portal that
    discovers the answer by trying has to draw a booking control first and take
    it away afterwards; one that asks can say what is true the first time it
    renders.

    ``self_booking`` false is a complete answer, not an error: the practice
    takes its bookings another way, and ``practice_phone`` is how. The windows
    are still reported in that state because they describe what the practice
    asks of a patient either way.

    Nothing here is about the caller. Two patients of the same practice get the
    same document, which is why it carries no appointment, no id and no count.
    """

    #: Whether an existing patient of this practice may book online. Keyed on
    #: ``self_book_existing``: everyone who can call this is already a patient
    #: here, so ``self_book_new`` — a stranger booking a first visit through a
    #: public link — is a different question and not this one.
    self_booking: bool
    #: The types a patient may choose between, empty when none is opted in. An
    #: empty list with ``self_booking`` true is a real state: the practice
    #: turned the switch on and has not marked a type bookable, so there is
    #: nothing to offer and the portal must say so rather than offer a picker.
    session_types: list[PatientBookableTypeResponse]
    min_notice_hours: int
    max_horizon_days: int
    cancel_cutoff_hours: int
    reschedule_cutoff_hours: int
    #: The IANA zone the practice keeps its diary in, e.g. ``America/New_York``.
    #:
    #: Reported so a patient reads an appointment in the time their practice
    #: means, not the time their own device happens to be set to. Those are the
    #: same thing until somebody travels, and then they are an hour or five
    #: apart with nothing on screen to say which is meant. The engine already
    #: computes free slots in this frame, so rendering in any other one shows a
    #: time the booking was not made for.
    practice_timezone: str
    #: How long before the start a join link is offered, in minutes.
    #:
    #: Reported here rather than decided in the portal so one rule governs
    #: every surface. A patient looking at their phone and a clinician looking
    #: at their diary must agree about whether an appointment can be joined
    #: yet; two clients each holding their own constant is how they stop
    #: agreeing the first time somebody changes one.
    join_window_before_minutes: int
    #: The practice's own phone number, or ``None`` when it has not given one.
    #: The number a practice publishes for its patients to ring, from the same
    #: directory row the portal's header name comes from — never a clinician's
    #: personal line and never the billing inbox, which exists for payers.
    practice_phone: str | None = None


class PatientBookingRequest(BaseModel):
    """What a patient may say when booking.

    Notice what is NOT here: no ``patient_id`` — that comes from the
    authenticated principal, so there is no id to smuggle — and no
    ``user_id``, ``status``, ``notes`` or coding fields. A patient chooses a
    time and a kind of appointment. Everything else about the row is decided
    by the server.
    """

    start_at: datetime
    session_type: str
    duration_minutes: int | None = Field(
        default=None,
        ge=5,
        le=240,
        description=(
            "Omit to use the practice's default for this appointment type. A "
            "value here is a request, not a promise: it still has to land in a "
            "free slot."
        ),
    )


#: Shared by both change verbs, because the promise is identical.
_ACKNOWLEDGE_DESCRIPTION = (
    "Set true to confirm the patient was told this change falls inside the "
    "practice's notice period and may incur its policy. REQUIRED for a late "
    "change: without it the request is refused with LATE_CHANGE_NOT_"
    "ACKNOWLEDGED, and the refusal is what the client shows them. Ignored "
    "when the change is not late."
)


class PatientCancelRequest(BaseModel):
    """What a patient may say when cancelling. Only an acknowledgement.

    A body at all, on a route that otherwise needs none, so that a late
    cancellation can be confirmed rather than merely reported afterwards.
    """

    acknowledge_late_change: bool = Field(default=False, description=_ACKNOWLEDGE_DESCRIPTION)


class PatientRescheduleRequest(BaseModel):
    """A patient moving one of their own appointments to a different time.

    Only the time. The appointment being moved is named in the path, the
    patient comes from the principal, and the kind of appointment is whatever
    it already was — a reschedule that could also change the session type
    would be a booking wearing a different verb, and would let a patient
    convert a short check-in into a long slot the practice never opened.

    ``duration_minutes`` is absent for the same reason: the length travels with
    the existing appointment, so there is nothing to negotiate here.
    """

    start_at: datetime
    acknowledge_late_change: bool = Field(default=False, description=_ACKNOWLEDGE_DESCRIPTION)
