# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A Meeting Summary is never signed, and its transcript names no clinical roles."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from app.models import Note, Patient, SessionStatus
from app.models.notes import NoteResponse, NoteSignerFields
from app.models.session import FinalizeSessionRequest, SessionResponse, TherapySession
from app.models.transcript import Transcript
from app.notes.builtin import MEETING_SUMMARY_DEFINITION, NEVER_SIGNED_NOTE_TYPES
from app.notes.meeting_summary import build_meeting_summary_prompt
from app.notes.speakers import neutral_speakers
from app.repositories import (
    InMemoryNotesRepository,
    InMemoryPatientRepository,
    InMemoryTherapySessionRepository,
)
from app.services.note_service import NoteService
from app.services.note_signing import NoteNeverSignedError
from app.services.session_service import SessionService

USER = "user-1"
PATIENT = "patient-1"
NOW = datetime(2026, 12, 5, 15, 0, tzinfo=UTC)

SESSION_TRANSCRIPT = (
    "[00:01] Therapist: Thanks for joining.\n"
    "[00:04] Client A: Glad to be here.\n"
    "[00:09] Client B: Same.\n"
    "[00:12] Therapist: Let's start with the pilot."
)


def _note(note_type: str, session_id: str | None = None) -> Note:
    return Note(
        id=str(uuid.uuid4()),
        patient_id=PATIENT,
        session_id=session_id,
        note_type=note_type,
        content={"overview": {"summary": "S"}},
        created_at=NOW,
        updated_at=NOW,
    )


def _session(content: str = SESSION_TRANSCRIPT) -> TherapySession:
    return TherapySession(
        id=str(uuid.uuid4()),
        user_id=USER,
        patient_id=PATIENT,
        session_date=NOW,
        session_number=1,
        status=SessionStatus.PENDING_REVIEW,
        transcript=Transcript(format="txt", content=content),
        created_at=NOW,
        redacted_transcript=content,
    )


@pytest.fixture
def repos() -> tuple[InMemoryTherapySessionRepository, InMemoryNotesRepository]:
    sessions = InMemoryTherapySessionRepository()
    sessions.grant_access(PATIENT, USER)
    notes = InMemoryNotesRepository(sessions)
    notes.grant_access(PATIENT, USER)
    return sessions, notes


def test_only_the_meeting_summary_is_never_signed() -> None:
    assert {"meeting_summary"} == NEVER_SIGNED_NOTE_TYPES


def test_a_meeting_summary_cannot_be_signed_or_locked(
    repos: tuple[InMemoryTherapySessionRepository, InMemoryNotesRepository],
) -> None:
    _, notes = repos
    service = NoteService(notes)
    note = notes.add(_note("meeting_summary"), USER)

    with pytest.raises(NoteNeverSignedError):
        service.sign_note(note.id, signer_name="Dr. A", signer_credentials=None, user_id=USER)
    with pytest.raises(NoteNeverSignedError):
        service.finalize_note(note.id, user_id=USER)
    assert notes.get(note.id, USER).finalized_at is None  # type: ignore[union-attr]


def test_any_other_type_still_signs(
    repos: tuple[InMemoryTherapySessionRepository, InMemoryNotesRepository],
) -> None:
    _, notes = repos
    note = notes.add(_note("soap"), USER)

    signed, _ = NoteService(notes).sign_note(
        note.id, signer_name="Dr. A", signer_credentials=None, user_id=USER
    )

    assert signed.finalized_at is not None


def test_a_meeting_session_cannot_be_finalized(
    repos: tuple[InMemoryTherapySessionRepository, InMemoryNotesRepository],
) -> None:
    sessions, notes = repos
    patients = InMemoryPatientRepository(sessions)
    patients.create(
        Patient(id=PATIENT, first_name="A", last_name="B", created_at=NOW, updated_at=NOW), USER
    )
    session = sessions.create(_session())
    notes.add(_note("meeting_summary", session.id), USER)
    service = SessionService(sessions, patients, MagicMock(), NoteService(notes))

    with pytest.raises(NoteNeverSignedError):
        service.finalize_session(
            session.id,
            USER,
            FinalizeSessionRequest(signature=NoteSignerFields(signer_name="Dr. A")),
        )
    assert sessions.get(session.id, USER).status == SessionStatus.PENDING_REVIEW  # type: ignore[union-attr]


def test_meeting_minutes_are_never_awaiting_signature(
    repos: tuple[InMemoryTherapySessionRepository, InMemoryNotesRepository],
) -> None:
    sessions, notes = repos
    meeting, visit = sessions.create(_session()), sessions.create(_session())
    notes.add(_note("meeting_summary", meeting.id), USER)
    notes.add(_note("soap", visit.id), USER)

    assert [s.id for s in sessions.list_awaiting_signature(USER, limit=10)] == [visit.id]
    assert sessions.count_awaiting_signature(USER) == 1
    assert notes.count_unfinalized(USER) == 1


def test_the_response_says_whether_the_note_is_signed() -> None:
    assert NoteResponse.from_note(_note("meeting_summary")).requires_signature is False
    assert NoteResponse.from_note(_note("soap")).requires_signature is True


def test_role_labels_become_speaker_numbers_in_order_of_first_appearance() -> None:
    assert neutral_speakers(SESSION_TRANSCRIPT) == (
        "[00:01] Speaker 1: Thanks for joining.\n"
        "[00:04] Speaker 2: Glad to be here.\n"
        "[00:09] Speaker 3: Same.\n"
        "[00:12] Speaker 1: Let's start with the pilot."
    )


def test_a_known_name_and_a_role_word_inside_a_line_are_kept() -> None:
    content = (
        "[00:00:08]\nSarah Chen: The Client portal launches Monday.\n[00:00:12]\nTherapist: Noted."
    )

    assert neutral_speakers(content) == (
        "[00:00:08]\nSarah Chen: The Client portal launches Monday.\n[00:00:12]\nSpeaker 1: Noted."
    )


def test_a_meeting_transcript_is_shown_neutral_and_stored_unchanged() -> None:
    session = _session()
    note = NoteResponse.from_note(_note("meeting_summary", session.id))

    shown = SessionResponse.from_session(session, "A B", note)

    assert "Therapist" not in shown.transcript.content
    assert "Client" not in shown.transcript.content
    assert "Therapist" not in (shown.redacted_transcript or "")
    assert shown.transcript_segments is not None
    assert [s.speaker for s in shown.transcript_segments] == [
        "Speaker 1",
        "Speaker 2",
        "Speaker 3",
        "Speaker 1",
    ]
    assert session.transcript.content == SESSION_TRANSCRIPT


def test_a_session_transcript_is_shown_as_transcribed() -> None:
    session = _session()
    note = NoteResponse.from_note(_note("soap", session.id))

    shown = SessionResponse.from_session(session, "A B", note)

    assert shown.transcript.content == SESSION_TRANSCRIPT
    assert shown.transcript_segments is not None
    assert shown.transcript_segments[0].speaker == "Therapist"


def test_the_meeting_prompt_names_no_clinical_roles() -> None:
    patient = Patient(id=PATIENT, first_name="A", last_name="B", created_at=NOW, updated_at=NOW)

    prompt = build_meeting_summary_prompt(
        MEETING_SUMMARY_DEFINITION,
        Transcript(format="txt", content=SESSION_TRANSCRIPT),
        patient,
        NOW,
    )

    assert "Speaker 1: Thanks for joining." in prompt
    assert "Therapist:" not in prompt
    assert "Client A:" not in prompt
