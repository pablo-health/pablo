# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""List routes send what a row shows; a note or transcript comes from opening one."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from app.models import SessionStatus, TherapySession, Transcript
from app.models.audit import AuditAction
from app.models.note import Note

from tests.patient_seeds import seed_patient

from .conftest import audited_entries

if TYPE_CHECKING:
    from app.repositories import (
        InMemoryNotesRepository,
        InMemoryPatientRepository,
        InMemoryTherapySessionRepository,
    )
    from app.services import AuditService
    from fastapi.testclient import TestClient

# Every piece of content carries this, so one text search covers every field.
SECRET = "words-only-the-open-record-carries"

SESSION_CONTENT_FIELDS = {
    "transcript",
    "transcript_segments",
    "redacted_transcript",
    "naturalized_transcript",
    "error",
}
NOTE_CONTENT_FIELDS = {
    "content",
    "content_edited",
    "note_inputs",
    "quality_rating_reason",
    "quality_rating_sections",
}


def _seed(
    patients: InMemoryPatientRepository,
    sessions: InMemoryTherapySessionRepository,
    notes: InMemoryNotesRepository,
    owner: str,
    *,
    transcript: str = f"Client: {SECRET}",
) -> tuple[TherapySession, Note]:
    patient = seed_patient(patients, owner)
    now = datetime.now(UTC)
    session = sessions.create(
        TherapySession(
            id=str(uuid.uuid4()),
            user_id=owner,
            patient_id=patient.id,
            session_date=datetime(2026, 2, 4, tzinfo=UTC),
            session_number=1,
            status=SessionStatus.PENDING_REVIEW,
            transcript=Transcript(format="txt", content=transcript),
            notes="Telehealth, first visit",
            video_link="https://meet.example.com/abc",
            video_platform="zoom",
            error=SECRET,
            redacted_transcript=SECRET,
            naturalized_transcript=SECRET,
            created_at=now,
        )
    )
    note = notes.add(
        Note(
            id=str(uuid.uuid4()),
            patient_id=patient.id,
            session_id=session.id,
            note_type="soap",
            content={"subjective": SECRET, "objective": "O", "assessment": "A", "plan": "P"},
            content_edited={"subjective": SECRET},
            note_inputs={"focus": SECRET},
            quality_rating=4,
            quality_rating_reason=SECRET,
            quality_rating_sections=["subjective"],
            finalized_at=now,
            author_user_id=owner,
            created_at=now,
            updated_at=now,
        )
    )
    return session, note


def test_session_list_carries_no_transcript_or_note_body(
    client: TestClient,
    mock_repo: InMemoryPatientRepository,
    mock_session_repo: InMemoryTherapySessionRepository,
    mock_notes_repo: InMemoryNotesRepository,
    mock_user_id: str,
) -> None:
    session, note = _seed(mock_repo, mock_session_repo, mock_notes_repo, mock_user_id)

    resp = client.get("/api/sessions")

    assert resp.status_code == 200
    assert SECRET not in resp.text
    (row,) = resp.json()["data"]
    assert row["id"] == session.id
    assert row["has_transcript"] is True
    assert not SESSION_CONTENT_FIELDS & row.keys()
    # The companion's Session History row shows these.
    assert row["notes"] == "Telehealth, first visit"
    assert row["video_platform"] == "zoom"
    assert row["video_link"] == "https://meet.example.com/abc"
    # What the sessions page shows is still there.
    assert row["note"]["id"] == note.id
    assert row["note"]["quality_rating"] == 4
    assert row["note"]["finalized_at"] is not None
    assert row["note"]["requires_signature"] is True
    assert not NOTE_CONTENT_FIELDS & row["note"].keys()


def test_session_list_says_when_there_is_no_transcript(
    client: TestClient,
    mock_repo: InMemoryPatientRepository,
    mock_session_repo: InMemoryTherapySessionRepository,
    mock_notes_repo: InMemoryNotesRepository,
    mock_user_id: str,
) -> None:
    _seed(mock_repo, mock_session_repo, mock_notes_repo, mock_user_id, transcript="  \n")

    (row,) = client.get("/api/sessions").json()["data"]

    assert row["has_transcript"] is False


def test_recently_deleted_list_carries_no_transcript(
    client: TestClient,
    mock_repo: InMemoryPatientRepository,
    mock_session_repo: InMemoryTherapySessionRepository,
    mock_notes_repo: InMemoryNotesRepository,
    mock_user_id: str,
) -> None:
    session, _note = _seed(mock_repo, mock_session_repo, mock_notes_repo, mock_user_id)
    mock_session_repo.delete(session.id, mock_user_id)

    resp = client.get(f"/api/sessions?include_deleted=recent&patient_id={session.patient_id}")

    assert resp.status_code == 200
    assert [row["id"] for row in resp.json()["data"]] == [session.id]
    assert SECRET not in resp.text


def test_opening_a_session_returns_its_content_and_one_viewed_row(
    client: TestClient,
    mock_repo: InMemoryPatientRepository,
    mock_session_repo: InMemoryTherapySessionRepository,
    mock_notes_repo: InMemoryNotesRepository,
    mock_audit_service: AuditService,
    mock_user_id: str,
) -> None:
    session, note = _seed(mock_repo, mock_session_repo, mock_notes_repo, mock_user_id)

    resp = client.get(f"/api/sessions/{session.id}")

    assert resp.status_code == 200
    body = resp.json()
    assert body["transcript"]["content"] == f"Client: {SECRET}"
    assert body["note"]["id"] == note.id
    assert body["note"]["content"]["subjective"] == SECRET
    viewed = [
        entry.resource_id
        for entry in audited_entries(mock_audit_service)
        if entry.action == AuditAction.SESSION_VIEWED.value
    ]
    assert viewed == [session.id]


def test_patient_notes_list_carries_no_note_body(
    client: TestClient,
    mock_repo: InMemoryPatientRepository,
    mock_session_repo: InMemoryTherapySessionRepository,
    mock_notes_repo: InMemoryNotesRepository,
    mock_user_id: str,
) -> None:
    session, note = _seed(mock_repo, mock_session_repo, mock_notes_repo, mock_user_id)

    resp = client.get(f"/api/patients/{session.patient_id}/notes")

    assert resp.status_code == 200
    assert SECRET not in resp.text
    (row,) = resp.json()["data"]
    assert row["id"] == note.id
    assert row["note_type"] == "soap"
    assert not NOTE_CONTENT_FIELDS & row.keys()
    # The single-note read still has the body.
    opened = client.get(f"/api/notes/{note.id}").json()
    assert opened["content"]["subjective"] == SECRET
