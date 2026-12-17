# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Session domain models — TherapySession dataclass and API request/response models.

Sub-modules:
- enums.py: SessionStatus, SOAPSection, TranscriptFormat
- soap_note.py: SOAPNote, SOAPSentence, structured sub-fields, Pydantic models
- transcript.py: Transcript, TranscriptModel, parsing helpers
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

from ..notes.builtin import NEUTRAL_SPEAKER_NOTE_TYPES
from ..notes.client_present import recording_end, segments_from_transcript
from ..notes.speakers import neutral_speakers
from .enums import (
    SessionSource,
    SessionStatus,
    SessionType,
    SOAPSection,
    TranscriptFormat,
    VideoPlatform,
)
from .notes import NoteSignerFields
from .soap_note import (
    CONFIDENCE_THRESHOLDS,
    AssessmentNote,
    AssessmentNoteModel,
    ObjectiveNote,
    ObjectiveNoteModel,
    PlanNote,
    PlanNoteModel,
    SOAPNote,
    SOAPNoteModel,
    SOAPSentence,
    SOAPSentenceModel,
    StructuredSOAPNoteModel,
    SubjectiveNote,
    SubjectiveNoteModel,
)
from .transcript import (
    Transcript,
    TranscriptModel,
    TranscriptSegmentModel,
    parse_transcript_segments,
)


def session_date_as_aware(value: datetime) -> datetime:
    """A session date with a timezone: a naive value is read as UTC.

    The upload dialog's ``datetime-local`` field and a date read from an
    imported document both arrive with no offset, while
    ``patients.last_session_date`` is ``timestamptz`` and reads back aware.
    Python refuses to order the two, so every upload after a client's first
    failed with a 500 (PABLO-8vsn). An aware value keeps its own offset.

    UTC rather than the practice's timezone, because that timezone lives in
    the clinician's preferences and is not reachable from a request model or
    from ``import_session``. UTC is also what a naive value already meant: the
    database stored it as ``timestamptz`` read in the connection's UTC
    timezone, so sessions saved before and after this agree.
    """
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        return value.replace(tzinfo=UTC)
    return value


# --- API request/response models ---


class UploadSessionRequest(BaseModel):
    """Request to upload a session transcript."""

    patient_id: str
    session_date: datetime
    transcript: TranscriptModel
    note_type: str | None = Field(
        default=None,
        description="Note-type registry key to draft. Defaults to 'soap'.",
    )
    note_inputs: dict[str, str] | None = Field(
        default=None,
        description="Values for the note type's declared inputs.",
    )

    @field_validator("session_date")
    @classmethod
    def _session_date_is_aware(cls, value: datetime) -> datetime:
        return session_date_as_aware(value)


class FinalizeSessionRequest(BaseModel):
    """Request to finalize a session after therapist review.

    The quality rating is optional: a clinician can finalize a note
    without rating it. When a rating is supplied it must be 1-5.

    ``signature`` signs and locks the note in the same transaction, with the
    name and credentials as entered (see ``NoteService.sign_note``).
    """

    quality_rating: int | None = Field(default=None, ge=1, le=5)
    quality_rating_reason: str | None = None
    quality_rating_sections: list[SOAPSection] | None = None
    soap_note_edited: SOAPNoteModel | None = None
    signature: NoteSignerFields | None = None


class UpdateSessionRatingRequest(BaseModel):
    """Request to update session quality rating (for already finalized sessions)."""

    quality_rating: int = Field(ge=1, le=5)
    quality_rating_reason: str | None = None
    quality_rating_sections: list[SOAPSection] | None = None


class ScheduleSessionRequest(BaseModel):
    """Request to create a scheduled session (pre-recording)."""

    patient_id: str
    scheduled_at: datetime
    duration_minutes: int = Field(default=50, ge=1, le=480)
    video_link: str | None = None
    video_platform: VideoPlatform | None = None
    session_type: SessionType = SessionType.INDIVIDUAL
    source: SessionSource = SessionSource.COMPANION
    notes: str | None = None
    note_type: str | None = Field(
        default=None,
        description="Note-type registry key (e.g. 'soap', 'narrative'). Defaults to 'soap'.",
    )
    note_inputs: dict[str, str] | None = Field(
        default=None,
        description="Values for the note type's declared inputs.",
    )
    asking_consent_on_recording: bool = Field(
        default=False,
        description=(
            "The clinician asks the client about AI-assisted notes once recording "
            "starts, so the answer is on the recording. Required to record a "
            "session with a video link for a client with no answer on file."
        ),
    )


class UpdateSessionStatusRequest(BaseModel):
    """Request to transition session status."""

    status: SessionStatus


class UpdateSessionMetadataRequest(BaseModel):
    """Request to update session metadata (reschedule, change video link, etc.)."""

    scheduled_at: datetime | None = None
    # The date/time the session occurred. Editable on review so a clinician can
    # correct a date the importer read from a document (e.g. a misparsed date).
    session_date: datetime | None = None
    video_link: str | None = None
    video_platform: VideoPlatform | None = None
    duration_minutes: int | None = Field(default=None, ge=1, le=480)
    notes: str | None = None


class UploadTranscriptToSessionRequest(BaseModel):
    """Request to upload a transcript to an existing session."""

    format: str
    content: str = Field(min_length=1)


class PatientSummary(BaseModel):
    """Inline patient summary to avoid N+1 fetches."""

    id: str
    first_name: str
    last_name: str


class TodaySessionResponse(BaseModel):
    """Response model for a session in today's day view."""

    id: str
    patient_id: str
    patient: PatientSummary
    status: SessionStatus
    scheduled_at: datetime | None = None
    duration_minutes: int = 50
    video_link: str | None = None
    video_platform: str | None = None
    session_type: str = "individual"
    source: str = "companion"
    notes: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    created_at: datetime
    updated_at: datetime | None = None


class TodaySessionListResponse(BaseModel):
    """Response model for GET /api/sessions/today."""

    data: list[TodaySessionResponse]
    total: int


class SessionResponse(BaseModel):
    """Response model for therapy session.

    Note content (SOAP body, edits, quality, export status) lives under
    ``note`` — see :class:`app.models.notes.NoteResponse`. Frontend should
    read ``response.note.*`` rather than the legacy flat fields.
    """

    id: str
    user_id: str
    patient_id: str
    patient_name: str
    session_date: datetime
    session_number: int
    status: SessionStatus
    transcript: TranscriptModel
    created_at: datetime
    # Companion scheduling fields
    scheduled_at: datetime | None = None
    video_link: str | None = None
    video_platform: str | None = None
    session_type: str | None = None
    duration_minutes: int | None = None
    source: str | None = None
    notes: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    # Seconds into the recording when the client was last present (0 for a
    # dictation), and how long the clinician dictated after that. Both None
    # when the boundary is unknown.
    client_present_end_seconds: float | None = None
    clinician_addendum_seconds: float | None = None
    updated_at: datetime | None = None
    # Parsed transcript segments for source linking
    transcript_segments: list[TranscriptSegmentModel] | None = None
    processing_started_at: datetime | None = None
    processing_completed_at: datetime | None = None
    error: str | None = None
    # PII-redacted transcript variants
    redacted_transcript: str | None = None
    naturalized_transcript: str | None = None
    # An imported note's signer as its document states it (see TherapySession).
    source_signer: str | None = None
    # The client document holding the file an imported note was read from.
    source_document_id: str | None = None
    # Embedded note (None when this session has no generated note yet).
    note: NoteResponse | None = None
    # The visit this session was recorded for. Set on the single-session read only.
    appointment_id: str | None = None
    # Populated only on the recently-deleted listing
    # (``GET /api/sessions?include_deleted=recent``, PABLO-ocvu); live reads
    # leave both None. Mirrors ``PatientResponse``.
    deleted_at: datetime | None = None
    restore_deadline: datetime | None = None

    @staticmethod
    def from_session(
        session: TherapySession,
        patient_name: str,
        note: NoteResponse | None = None,
        *,
        deleted_at: datetime | None = None,
        restore_deadline: datetime | None = None,
    ) -> SessionResponse:
        """Convert TherapySession dataclass to API response model.

        ``note`` is the embedded :class:`NoteResponse` for this session, if
        a note has been generated. Callers fetch the note via
        ``NotesRepository.get_by_session_id`` and pass it through.

        Pass ``deleted_at`` and ``restore_deadline`` for a soft-deleted row
        surfaced through ``include_deleted=recent``; the dataclass does not
        carry the tombstone, so the listing hands it in out-of-band.
        """
        # A meeting's transcript is shown with neutral speaker labels; the
        # stored text keeps the labels it was transcribed with.
        neutral = note is not None and note.note_type in NEUTRAL_SPEAKER_NOTE_TYPES

        def shown(content: str | None) -> str | None:
            return neutral_speakers(content) if neutral and content else content

        transcript_content = shown(session.transcript.content) or ""
        transcript_segments = None
        if note is not None and note.content is not None:
            transcript_segments = parse_transcript_segments(transcript_content)
        if note is not None and session.status == SessionStatus.IMPORTED:
            note = note.model_copy(update={"imported": True})

        return SessionResponse(
            id=session.id,
            user_id=session.user_id,
            patient_id=session.patient_id,
            patient_name=patient_name,
            session_date=session.session_date,
            session_number=session.session_number,
            status=SessionStatus(session.status),
            transcript=TranscriptModel(
                format=TranscriptFormat(session.transcript.format),
                content=transcript_content,
            ),
            created_at=session.created_at,
            scheduled_at=session.scheduled_at,
            video_link=session.video_link,
            video_platform=session.video_platform,
            session_type=session.session_type,
            duration_minutes=session.duration_minutes,
            source=session.source,
            notes=session.notes,
            started_at=session.started_at,
            ended_at=session.ended_at,
            client_present_end_seconds=session.client_present_end_seconds,
            clinician_addendum_seconds=_clinician_addendum_seconds(session),
            updated_at=session.updated_at,
            transcript_segments=transcript_segments,
            processing_started_at=session.processing_started_at,
            processing_completed_at=session.processing_completed_at,
            error=session.error,
            redacted_transcript=shown(session.redacted_transcript),
            naturalized_transcript=shown(session.naturalized_transcript),
            source_signer=session.source_signer,
            source_document_id=session.source_document_id,
            note=note,
            deleted_at=deleted_at,
            restore_deadline=restore_deadline,
        )


def _clinician_addendum_seconds(session: TherapySession) -> float | None:
    boundary = session.client_present_end_seconds
    if boundary is None:
        return None
    end = recording_end(segments_from_transcript(session.transcript))
    return max(end - boundary, 0.0)


class SessionListItem(BaseModel):
    """A session as a list row shows it: no transcript and no note body.

    The content comes from ``GET /api/sessions/{id}`` when one is opened.
    """

    id: str
    user_id: str
    patient_id: str
    patient_name: str
    session_date: datetime
    session_number: int
    status: SessionStatus
    created_at: datetime
    updated_at: datetime | None = None
    scheduled_at: datetime | None = None
    # The companion's Session History shows these three on each row.
    video_link: str | None = None
    video_platform: str | None = None
    notes: str | None = None
    session_type: str | None = None
    duration_minutes: int | None = None
    source: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    processing_started_at: datetime | None = None
    processing_completed_at: datetime | None = None
    has_transcript: bool
    note: NoteSummary | None = None
    # Set only on the recently-deleted listing (``include_deleted=recent``).
    deleted_at: datetime | None = None
    restore_deadline: datetime | None = None

    @staticmethod
    def from_session(
        session: TherapySession,
        patient_name: str,
        note: Note | None = None,
        *,
        deleted_at: datetime | None = None,
        restore_deadline: datetime | None = None,
    ) -> SessionListItem:
        imported = session.status == SessionStatus.IMPORTED
        return SessionListItem(
            id=session.id,
            user_id=session.user_id,
            patient_id=session.patient_id,
            patient_name=patient_name,
            session_date=session.session_date,
            session_number=session.session_number,
            status=SessionStatus(session.status),
            created_at=session.created_at,
            updated_at=session.updated_at,
            scheduled_at=session.scheduled_at,
            video_link=session.video_link,
            video_platform=session.video_platform,
            notes=session.notes,
            session_type=session.session_type,
            duration_minutes=session.duration_minutes,
            source=session.source,
            started_at=session.started_at,
            ended_at=session.ended_at,
            processing_started_at=session.processing_started_at,
            processing_completed_at=session.processing_completed_at,
            has_transcript=bool((session.transcript.content or "").strip()),
            note=NoteSummary.from_note(note, imported=imported) if note else None,
            deleted_at=deleted_at,
            restore_deadline=restore_deadline,
        )


class SessionListResponse(BaseModel):
    """Response model for ``GET /api/sessions``."""

    data: list[SessionListItem]
    total: int
    page: int
    page_size: int


# Resolve the forward refs to the notes models. The local import
# avoids a circular import at module load: notes.py imports nothing from
# this module, but session.py is imported before notes.py from
# ``app.models.__init__``, so we cannot import them at the top.
from .note import Note  # noqa: E402, TC001
from .notes import NoteResponse, NoteSummary  # noqa: E402

SessionResponse.model_rebuild()
SessionListItem.model_rebuild()


# --- TherapySession dataclass ---


@dataclass
class TherapySession:
    """Therapy session (recording-only) data model.

    Represents the recording side of a therapy encounter — transcript,
    audio, status. Note content lives on :class:`app.models.note.Note`
    (see pa-0nx). At most one note exists per session, joined via
    ``Note.session_id``.

    Status flow: queued -> processing -> pending_review -> finalized (or failed)
    """

    id: str
    user_id: str
    patient_id: str
    session_date: datetime
    session_number: int
    status: str
    transcript: Transcript
    created_at: datetime
    # Companion scheduling fields
    scheduled_at: datetime | None = None
    video_link: str | None = None
    video_platform: str | None = None
    session_type: str | None = None
    duration_minutes: int | None = None
    source: str | None = None
    notes: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    #: Seconds into the recording when the client was last present; see
    #: :mod:`app.notes.client_present`.
    client_present_end_seconds: float | None = None
    updated_at: datetime | None = None
    audio_gcs_path: str | None = None
    transcription_job_metadata: dict[str, Any] | None = None
    processing_started_at: datetime | None = None
    processing_completed_at: datetime | None = None
    error: str | None = None
    # PII-redacted transcript variants (note-side variants live on Note).
    redacted_transcript: str | None = None
    naturalized_transcript: str | None = None
    #: Who signed an imported note in the system it came from, exactly as the
    #: document states it. Never matched to a user; ``None`` when unstated.
    source_signer: str | None = None
    #: The client document holding the file an imported note was read from.
    source_document_id: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TherapySession:
        """Create TherapySession from dictionary."""
        transcript_data = data["transcript"]
        transcript = Transcript(
            format=transcript_data["format"], content=transcript_data["content"]
        )

        return cls(
            id=data["id"],
            user_id=data["user_id"],
            patient_id=data["patient_id"],
            session_date=data["session_date"],
            session_number=data["session_number"],
            status=data["status"],
            transcript=transcript,
            created_at=data["created_at"],
            scheduled_at=data.get("scheduled_at"),
            video_link=data.get("video_link"),
            video_platform=data.get("video_platform"),
            session_type=data.get("session_type"),
            duration_minutes=data.get("duration_minutes"),
            source=data.get("source"),
            notes=data.get("notes"),
            started_at=data.get("started_at"),
            ended_at=data.get("ended_at"),
            client_present_end_seconds=data.get("client_present_end_seconds"),
            updated_at=data.get("updated_at"),
            audio_gcs_path=data.get("audio_gcs_path"),
            transcription_job_metadata=data.get("transcription_job_metadata"),
            processing_started_at=data.get("processing_started_at"),
            processing_completed_at=data.get("processing_completed_at"),
            error=data.get("error"),
            redacted_transcript=data.get("redacted_transcript"),
            naturalized_transcript=data.get("naturalized_transcript"),
            source_signer=data.get("source_signer"),
            source_document_id=data.get("source_document_id"),
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert TherapySession to dictionary."""
        return {
            "id": self.id,
            "user_id": self.user_id,
            "patient_id": self.patient_id,
            "session_date": self.session_date,
            "session_number": self.session_number,
            "status": self.status,
            "transcript": self.transcript.to_dict(),
            "created_at": self.created_at,
            "scheduled_at": self.scheduled_at,
            "video_link": self.video_link,
            "video_platform": self.video_platform,
            "session_type": self.session_type,
            "duration_minutes": self.duration_minutes,
            "source": self.source,
            "notes": self.notes,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "client_present_end_seconds": self.client_present_end_seconds,
            "updated_at": self.updated_at,
            "audio_gcs_path": self.audio_gcs_path,
            "transcription_job_metadata": self.transcription_job_metadata,
            "processing_started_at": self.processing_started_at,
            "processing_completed_at": self.processing_completed_at,
            "error": self.error,
            "redacted_transcript": self.redacted_transcript,
            "naturalized_transcript": self.naturalized_transcript,
            "source_signer": self.source_signer,
            "source_document_id": self.source_document_id,
        }


# --- Backward-compatible re-exports ---
# All symbols that were previously importable from app.models.session remain available.
# The unused imports below are intentional re-exports.
__all__ = [
    # soap_note
    "CONFIDENCE_THRESHOLDS",
    "AssessmentNote",
    "AssessmentNoteModel",
    # session (defined here)
    "FinalizeSessionRequest",
    "ObjectiveNote",
    "ObjectiveNoteModel",
    "PatientSummary",
    "PlanNote",
    "PlanNoteModel",
    "SOAPNote",
    "SOAPNoteModel",
    "SOAPSection",
    "SOAPSentence",
    "SOAPSentenceModel",
    "ScheduleSessionRequest",
    "SessionListResponse",
    "SessionResponse",
    "SessionSource",
    "SessionStatus",
    "SessionType",
    "StructuredSOAPNoteModel",
    "SubjectiveNote",
    "SubjectiveNoteModel",
    "TherapySession",
    "TodaySessionListResponse",
    "TodaySessionResponse",
    # transcript
    "Transcript",
    "TranscriptFormat",
    "TranscriptModel",
    "TranscriptSegmentModel",
    "UpdateSessionMetadataRequest",
    "UpdateSessionRatingRequest",
    "UpdateSessionStatusRequest",
    "UploadSessionRequest",
    "UploadTranscriptToSessionRequest",
    "VideoPlatform",
]
