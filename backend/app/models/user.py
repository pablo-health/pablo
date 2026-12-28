# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""User domain models."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..people_term import PeopleTerm  # noqa: TC001 — Pydantic needs this at runtime
from .inbox import EarlierMessagesOnReply  # noqa: TC001 — Pydantic needs this at runtime
from .validators import validate_phone, validate_zoom_room_url

ProviderType = Literal["therapist", "prescriber", "both"]
OnboardingState = Literal["in_progress", "later", "completed"]
#: Where a practice said its records are coming from, asked once at
#: onboarding. ``none`` is an answer ("nothing to import"), distinct from
#: not having been asked, which is ``import_prompted_at`` being unset.
ImportSource = Literal["simplepractice", "other", "none"]
ThemeName = Literal["warm-paper", "dark", "high-contrast", "boring-ehr"]
CalendarDensity = Literal["gentle", "balanced", "compact"]

#: SUPERSEDED by :data:`BillingSetupState`. Retained so preferences saved
#: before the change still load, and so a returning clinician resumes where she
#: left off rather than at an empty checklist.
#:
#: It asked one question and got two answers back: "platform_to_own" and
#: "wants_panels" describe where she is AND where she wants to go, which is why
#: a therapist on a platform who also takes cash clients could not describe
#: herself at all.
BillingSetupRoute = Literal[
    "private_pay",
    "already_paneled",
    "wants_panels",
    "platform_to_own",
]

#: What is true of how she is paid today. Several hold at once — a therapist on
#: a platform who also sees a few clients privately is the ordinary case, not an
#: edge one.
#:
#: Purely descriptive. Nothing here says what she WANTS, which is asked once,
#: separately, and answered by ``billing_setup_wants_credentialing``. Each entry
#: only ever ADDS to what setup covers; none of them removes a step or sends her
#: down a different path, which is what makes an under-answered checklist safe.
BillingSetupState = Literal[
    "self_pay",
    "platform",
    "own_insurance",
]

#: How a superseded single answer reads as a description of today. Only the
#: present-tense half survives: "wants_panels" said she is paid privately and
#: hopes to panel, and the hope is now a separate question rather than an
#: inference we make on her behalf.
_ROUTE_AS_STATE: dict[str, list[str]] = {
    "private_pay": ["self_pay"],
    "already_paneled": ["own_insurance"],
    "wants_panels": ["self_pay"],
    "platform_to_own": ["platform"],
}

#: Which superseded answers carried an explicit wish to be credentialed. Read
#: once, to seed the new question for a clinician who already answered the old
#: one — never to re-derive it afterwards.
_ROUTE_WANTED_CREDENTIALING = frozenset({"wants_panels", "platform_to_own"})

# Max length of a single credential title (matches clinician_profiles.title).
MAX_CREDENTIAL_TITLE_LEN = 50


class UpdateUserRequest(BaseModel):
    """Request to update user profile."""

    name: str | None = Field(None, min_length=1, max_length=255)
    legal_name: str | None = Field(None, min_length=1, max_length=255)
    title: str | None = Field(None, max_length=50)
    credentials: str | None = Field(None, max_length=100)
    # Structured credential titles (multi-select picker + free-text). When
    # present, the server derives the ``credentials`` display string from it.
    credential_titles: list[str] | None = Field(None, max_length=20)
    provider_type: ProviderType | None = None
    onboarding_state: OnboardingState | None = None
    phone: str | None = Field(None, max_length=50)
    profile_basics_completed: bool | None = None
    #: The onboarding answer to "are you importing from another records
    #: system?". Setting it also stamps ``import_prompted_at``; ``import_prompted``
    #: alone records a Skip.
    import_source: ImportSource | None = None
    import_prompted: bool | None = None

    @field_validator("phone")
    @classmethod
    def _validate_phone(cls, v: str | None) -> str | None:
        """Normalize/validate an optional phone number (None when blank)."""
        return validate_phone(v)

    @field_validator("credential_titles")
    @classmethod
    def _clean_credential_titles(cls, v: list[str] | None) -> list[str] | None:
        """Strip each title, drop blanks, and bound length. Order and any
        board-certification suffix are preserved verbatim (``PMHNP`` and
        ``PMHNP-BC`` are distinct values)."""
        if v is None:
            return None
        cleaned: list[str] = []
        for raw in v:
            title = raw.strip()
            if not title:
                continue
            if len(title) > MAX_CREDENTIAL_TITLE_LEN:
                raise ValueError(
                    f"each credential title must be {MAX_CREDENTIAL_TITLE_LEN} characters or fewer"
                )
            cleaned.append(title)
        return cleaned


#: For a clinician who hasn't chosen: whether a session whose title is the full
#: name of exactly one of their clients books on its own (True), or is asked
#: about with that client already filled in (False).
BOOK_SESSIONS_NAMED_IN_TITLE_BY_DEFAULT = True


class UserPreferences(BaseModel):
    """User preferences for the companion app."""

    #: The video service a session uses when the appointment does not say.
    #: None until the clinician has one: connecting Google Calendar makes it
    #: Google Meet (app.services.video_default). A stored "zoom" is never
    #: changed for them.
    default_video_platform: str | None = None
    #: The clinician's own permanent video room, for a service that gives them
    #: one rather than a meeting per appointment (doxy.me). Pasted once, in
    #: settings. None until they do, which is why doxy.me is not offered to a
    #: clinician who has not: a room nobody named is not a room.
    telehealth_room_url: str | None = None
    #: The clinician's own Zoom meeting room, pasted once, for a deployment
    #: with no Zoom app to make a meeting per appointment. Used for every
    #: video appointment on Zoom; None until they paste one, which is why Zoom
    #: is not offered to them until then.
    zoom_room_url: str | None = None

    @field_validator("zoom_room_url")
    @classmethod
    def _zoom_room_on_zoom(cls, value: str | None) -> str | None:
        """Only an https address on zoom.us, whichever route saves it."""
        return validate_zoom_room_url(value)

    #: Where the clinician's last booking from the appointment form happened,
    #: as its exact place-of-service code (11 office, 02 or 10 telehealth).
    #: The form starts a new appointment there when its type has nothing to
    #: say. Kept here rather than in the browser so it follows the clinician
    #: to another device. None until the first booking that says.
    last_place_of_service: Literal["11", "02", "10"] | None = None
    default_session_type: str = "individual"
    default_duration_minutes: int = Field(default=50, ge=1, le=480)
    auto_transcribe: bool = True
    quality_preset: str = "balanced"
    therapist_display_name: str | None = None
    calendar_default_view: str = "timeGridWeek"
    timezone: str = Field(
        default="America/New_York",
        description="IANA timezone. Auto-detected from browser on first save.",
    )
    theme: ThemeName = "warm-paper"
    calendar_density: CalendarDensity = "balanced"
    # Set once the therapist has walked (or waved away) the first-visit
    # calendar setup wizard, so the Calendar page stops opening on it.
    # Settings keeps its own way back into the wizard regardless.
    calendar_setup_complete: bool = False
    # The same, for billing setup. Set when she finishes the wizard AND when
    # she chooses to finish later, because a first-visit surface she cannot
    # leave is a trap rather than a wizard — she gets a card on the billing
    # page instead, and can return whenever.
    billing_setup_complete: bool = False
    # SUPERSEDED by ``billing_setup_state``. Still written by nothing and read
    # only to seed the checklist for a clinician who answered the old question;
    # kept on the model so her saved blob still validates.
    billing_setup_route: BillingSetupRoute | None = None
    # Everything true of how she is paid today, not one of them. ``None`` means
    # she has not answered; an empty list means she answered "not seeing clients
    # yet", which is a real answer and must not read as unanswered.
    billing_setup_state: list[BillingSetupState] | None = None
    # Whether she asked for help getting in-network under her own contracts.
    # Deliberately its own field rather than a value inside the list above: it
    # is about what she WANTS and changes on its own schedule, and folding a
    # wish into a description of today is exactly what made the old single
    # answer unable to describe a platform clinician.
    billing_setup_wants_credentialing: bool = False
    # Whether she wants clients to be able to pay by card. A want, like the
    # field above, and stored the same way for the same reason.
    #
    # NULLABLE, unlike its neighbour, and the difference carries meaning: None
    # is "has not said", and the wizard defaults it ON for a practice whose
    # clients already pay it directly. A plain ``False`` default would be
    # indistinguishable from her having declined, so unticking the box would
    # not survive — the default would switch it back on the next time she
    # opened the wizard, and the step she just declined would reappear.
    billing_setup_wants_card_payments: bool | None = None
    # Where she had got to, as the step's ID rather than its position. An index
    # would quietly point at the wrong screen the first time a step is inserted
    # ahead of it; an id either resolves or falls back to the start of her
    # branch. Free text on purpose, so adding a step is not a schema change.
    billing_setup_step: str | None = None
    # What replying to a client does to their earlier messages still waiting
    # in the Inbox: ask each time, mark them handled too, or leave them open.
    # See ``app.inbox.replies``.
    inbox_reply_earlier_messages: EarlierMessagesOnReply = "ask"
    # Whether the app says "clients" or "patients" to this clinician. None is
    # "not chosen": the clinician's details, then the practice default, decide.
    # See ``app.people_term``.
    people_term: PeopleTerm | None = None
    # Whether a session another calendar puts on the diary books on its own
    # when its title is the full name of exactly one of this clinician's
    # clients. None is "not chosen": BOOK_SESSIONS_NAMED_IN_TITLE_BY_DEFAULT
    # decides. Answers already given still book either way. See
    # ``app.services.outside_sessions``.
    book_sessions_named_in_title: bool | None = None

    def books_sessions_named_in_title(self) -> bool:
        """Whether a title naming exactly one client books, as chosen or by default."""
        if self.book_sessions_named_in_title is None:
            return BOOK_SESSIONS_NAMED_IN_TITLE_BY_DEFAULT
        return self.book_sessions_named_in_title

    def accepts_insurance(self) -> bool:
        """False only when the answer is self-pay alone; unanswered keeps insurance."""
        return self.billing_setup_state != ["self_pay"]

    @model_validator(mode="after")
    def _seed_state_from_superseded_route(self) -> UserPreferences:
        """Read a pre-checklist answer forward, once.

        A clinician who answered the old single question should resume where
        she left off rather than meet an empty checklist, so her saved route is
        read as the description of today it half was. Only ever seeds: once
        ``billing_setup_state`` is set — including to the empty list, which is
        her real answer of "not seeing clients yet" — this does nothing, so
        unticking a box can never be undone by the old value underneath it.
        """
        if self.billing_setup_state is None and self.billing_setup_route is not None:
            self.billing_setup_state = cast(
                "list[BillingSetupState]",
                list(_ROUTE_AS_STATE.get(self.billing_setup_route, [])),
            )
            if self.billing_setup_route in _ROUTE_WANTED_CREDENTIALING:
                self.billing_setup_wants_credentialing = True
        return self


class _StrictPreferences(UserPreferences):
    model_config = ConfigDict(extra="forbid")


def preference_changes(body: dict[str, Any]) -> dict[str, Any]:
    """Validate a partial preferences update, returning the keys to write.

    Each value is checked and normalised exactly as a full save checks it. A
    key sent as ``null`` comes back as ``None``, which means "remove this
    key": the stored blob then falls back to the field's default. A key that
    was not sent is not returned and stays as it is. An unknown key is
    refused rather than dropped, because a misspelt key that silently saves
    nothing looks like a save that worked.

    Raises ``pydantic.ValidationError`` with each problem located at its key.
    """
    fields = UserPreferences.model_fields
    removed = {key for key, value in body.items() if value is None and key in fields}
    written = {key: value for key, value in body.items() if key not in removed}
    validated = _StrictPreferences.model_validate(written)
    changes: dict[str, Any] = validated.model_dump(mode="json", include=set(written))
    changes.update(dict.fromkeys(removed))
    return changes


class UpdateThemeRequest(BaseModel):
    """Targeted update of just the UI theme preference."""

    theme: ThemeName


class AcceptBAARequest(BaseModel):
    """Request to accept Business Associate Agreement.

    Credential fields are no longer submitted here — they are read from
    the already-stored professional-info (legal_name on the user row,
    license_* on the clinician profile, address on the practice row).
    The snapshot is built server-side at acceptance time.
    """

    version: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    accepted: bool = True


class UpdateProfessionalInfoRequest(BaseModel):
    """Request to save professional credentials at the onboarding step."""

    legal_name: str | None = Field(None, min_length=1, max_length=255)
    license_number: str | None = Field(None, min_length=1, max_length=100)
    license_state: str | None = Field(None, min_length=2, max_length=2)
    business_address: str | None = Field(None, min_length=1, max_length=500)
    practice_name: str | None = Field(None, min_length=1, max_length=255)
    practice_phone: str | None = Field(None, min_length=1, max_length=50)
    # Prescriber credential identifiers — optional, only relevant to
    # provider types that prescribe. Stored once so downstream surfaces
    # can reuse them instead of re-typing per encounter.
    dea_number: str | None = Field(None, min_length=1, max_length=50)
    npi_number: str | None = Field(None, pattern=r"^\d{10}$")
    # NUCC health care provider taxonomy code — the specialty classification
    # a payer expects on a claim's rendering-provider loop. A short picker
    # of common behavioral-health codes plus free text, so no fixed pattern.
    taxonomy_code: str | None = Field(None, min_length=1, max_length=10)


# Keep in sync with the DB CHECK constraint ``ck_practices_audio_retention_days_range``
# (platform revision b8e3f5a1c724). 0 means "delete when the note is signed";
# see app.services.audio_retention.
AUDIO_RETENTION_MIN_DAYS = 0
AUDIO_RETENTION_MAX_DAYS = 2555


class AudioRetentionResponse(BaseModel):
    """Response for the caller's own practice audio retention window."""

    practice_id: str
    audio_retention_days: int


class UpdateAudioRetentionRequest(BaseModel):
    """Request to set the caller's own practice audio retention window."""

    audio_retention_days: int = Field(..., ge=AUDIO_RETENTION_MIN_DAYS, le=AUDIO_RETENTION_MAX_DAYS)


class BAAStatusResponse(BaseModel):
    """Response containing BAA acceptance status."""

    accepted: bool
    accepted_at: datetime | None = None
    version: str | None = None
    current_version: str
    # The practice name the agreement was signed under, so a client can
    # offer to sign again after the practice is renamed. None when no
    # practice-level acceptance has been recorded.
    signed_practice_name: str | None = None
    # A clinician who does not own the practice is cleared by the practice's
    # acceptance, not their own; these fields are for that screen.
    is_practice_owner: bool = True
    may_accept_new_versions: bool = True
    practice_accepted_at: datetime | None = None
    practice_version: str | None = None
    practice_accepted_by: str | None = None
    notice_seen_at: datetime | None = None


class AcknowledgeSecurityGuideRequest(BaseModel):
    """Request to record acknowledgment of the security & privacy guide.

    The version string is the YYYY-MM-DD effective date of the guide
    the user is acknowledging. The frontend declares the current
    version; this endpoint records whatever is sent.
    """

    version: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


class SecurityGuideStatusResponse(BaseModel):
    """Response containing security-guide acknowledgment status."""

    acknowledged: bool
    acknowledged_at: datetime | None = None
    version: str | None = None


@dataclass
class User:
    """
    User data model.

    Represents a therapist/clinician using the platform.
    """

    id: str
    email: str
    name: str
    created_at: datetime
    title: str | None = None
    credentials: str | None = None
    credential_titles: list[str] | None = None
    picture: str | None = None
    phone: str | None = None
    baa_accepted_at: datetime | None = None
    baa_version: str | None = None
    legal_name: str | None = None
    is_platform_admin: bool = False
    status: str = "approved"
    mfa_enrolled_at: datetime | None = None
    role: str = "clinician"
    provider_type: str | None = None
    security_guide_acknowledged_at: datetime | None = None
    security_guide_version: str | None = None
    onboarding_state: str | None = None
    profile_basics_completed_at: datetime | None = None
    import_source: str | None = None
    import_prompted_at: datetime | None = None
    practice_agreement_notice_seen_at: datetime | None = None
    chat_quality_review_opt_in: bool = False
    chat_quality_review_opt_in_at: datetime | None = None
    chat_quality_review_opt_out_at: datetime | None = None
    session_notes_quality_review_opt_in: bool = False
    session_notes_quality_review_opt_in_at: datetime | None = None
    session_notes_quality_review_opt_out_at: datetime | None = None
    quality_review_consent_prompted_at: datetime | None = None
    inbox_quality_review_opt_in: bool = False
    inbox_quality_review_opt_in_at: datetime | None = None
    inbox_quality_review_opt_out_at: datetime | None = None

    @property
    def is_admin(self) -> bool:
        """Backward-compat alias for is_platform_admin."""
        return self.is_platform_admin

    @property
    def shown_name(self) -> str:
        """Their name, or their email when the name is blank."""
        return (self.name or "").strip() or self.email

    @property
    def formal_name(self) -> str:
        """Return name with title if available."""
        if self.title:
            return f"{self.title} {self.name}"
        return self.name

    @property
    def professional_name(self) -> str:
        """Return name with credentials if available."""
        if self.credentials:
            return f"{self.name}, {self.credentials}"
        return self.name

    @property
    def full_name(self) -> str:
        """Return name with title and credentials if available."""
        parts = []
        if self.title:
            parts.append(self.title)
        parts.append(self.name)
        name = " ".join(parts)
        if self.credentials:
            name = f"{name}, {self.credentials}"
        return name

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> User:
        """Create User from dictionary."""
        return cls(
            id=data["id"],
            email=data["email"],
            name=data["name"],
            created_at=data["created_at"],
            title=data.get("title"),
            credentials=data.get("credentials"),
            picture=data.get("picture"),
            phone=data.get("phone"),
            baa_accepted_at=data.get("baa_accepted_at"),
            baa_version=data.get("baa_version"),
            legal_name=data.get("legal_name"),
            is_platform_admin=data.get("is_platform_admin", data.get("is_admin", False)),
            status=data.get("status", "approved"),
            mfa_enrolled_at=data.get("mfa_enrolled_at"),
            role=data.get("role", "clinician"),
            provider_type=data.get("provider_type"),
            security_guide_acknowledged_at=data.get("security_guide_acknowledged_at"),
            security_guide_version=data.get("security_guide_version"),
            onboarding_state=data.get("onboarding_state"),
            chat_quality_review_opt_in=data.get("chat_quality_review_opt_in", False),
            chat_quality_review_opt_in_at=data.get("chat_quality_review_opt_in_at"),
            chat_quality_review_opt_out_at=data.get("chat_quality_review_opt_out_at"),
            session_notes_quality_review_opt_in=data.get(
                "session_notes_quality_review_opt_in", False
            ),
            session_notes_quality_review_opt_in_at=data.get(
                "session_notes_quality_review_opt_in_at"
            ),
            session_notes_quality_review_opt_out_at=data.get(
                "session_notes_quality_review_opt_out_at"
            ),
            quality_review_consent_prompted_at=data.get("quality_review_consent_prompted_at"),
            import_source=data.get("import_source"),
            import_prompted_at=data.get("import_prompted_at"),
            practice_agreement_notice_seen_at=data.get("practice_agreement_notice_seen_at"),
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert User to dictionary."""
        return asdict(self)
