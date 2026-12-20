# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""An upload for a session whose client declined AI-assisted notes during it.

Both upload routes, ``POST /upload-audio/finalize`` and the multipart
``POST /upload-audio``, delete every stored object of the recording, queue
nothing, and return the session to ``scheduled`` (200), when the client's
latest answer is a decline recorded at or after the session began. An agree,
no answer, or a decline from before the start leaves the upload unchanged.

Storage is a real :class:`LocalFileStorage` under ``tmp_path``, so "deleted"
means the files are gone.
"""

from __future__ import annotations

import types
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
from app.models import SessionStatus, TherapySession, Transcript
from app.models.audit import AuditAction
from app.services.client_ai_consent import record_ai_consent
from app.services.file_storage import LocalFileStorage
from pydantic import SecretStr

from .conftest import audited_entries

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from app.models.client_ai_consent import AiConsentDecision
    from app.repositories import InMemoryTherapySessionRepository
    from app.repositories.client_ai_consent import InMemoryClientAiConsentRepository
    from app.services import AuditService
    from fastapi.testclient import TestClient

_STARTED = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)


def _settings(bucket: Path, provider: str = "assemblyai") -> types.SimpleNamespace:
    return types.SimpleNamespace(
        transcription_enabled=True,
        transcription_provider=provider,
        transcription_audio_bucket=str(bucket),
        transcription_task_queue="test-transcription-queue",
        assemblyai_api_key=SecretStr("aai-key"),
        transcription_audio_upload_url_ttl_seconds=3600,
        transcription_audio_max_bytes=500 * 1024 * 1024,
        pablo_edition="solo",
        is_development=False,
    )


class _Rig:
    def __init__(self, bucket: Path, enqueue: MagicMock, whisper: MagicMock) -> None:
        self.bucket = bucket
        self.enqueue = enqueue
        self.whisper = whisper

    def store(self, *names: str) -> None:
        for name in names:
            path = self.bucket / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"audio")

    def stored(self) -> set[str]:
        return {
            p.relative_to(self.bucket).as_posix() for p in self.bucket.rglob("*") if p.is_file()
        }

    def nothing_queued(self) -> bool:
        return (
            not self.enqueue.called and not self.whisper.return_value.enqueue_transcription.called
        )


@pytest.fixture(params=["assemblyai", "whisper"])
def rig(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[_Rig]:
    bucket = tmp_path / "bucket"
    bucket.mkdir()
    settings = _settings(bucket, request.param)
    with (
        patch("app.routes.sessions.get_settings", return_value=settings),
        patch("app.services.declined_recording.get_settings", return_value=settings),
        patch(
            "app.services.file_storage.file_storage_from_settings",
            return_value=LocalFileStorage(),
        ),
        patch("app.routes.sessions.enqueue") as enqueue,
        patch("app.routes.sessions.TranscriptionQueueService") as whisper,
        patch("app.routes.sessions.release_db_connection"),
        # Not under test, and shared per process: real uploads here would
        # spend other files' per-minute budget.
        patch("app.routes.sessions.get_audio_upload_limiter"),
    ):
        whisper.return_value.upload_audio.side_effect = lambda _d, sid, name: f"w/{sid}/{name}"
        yield _Rig(bucket, enqueue, whisper)


def _session(
    repo: InMemoryTherapySessionRepository,
    owner: str,
    status: SessionStatus = SessionStatus.RECORDING_COMPLETE,
) -> TherapySession:
    created: TherapySession = repo.create(
        TherapySession(
            id=str(uuid.uuid4()),
            user_id=owner,
            patient_id=str(uuid.uuid4()),
            session_date=_STARTED,
            session_number=1,
            status=status,
            transcript=Transcript(format="txt", content=""),
            created_at=_STARTED - timedelta(days=7),
            started_at=_STARTED,
        )
    )
    return created


def _answer(
    consents: InMemoryClientAiConsentRepository,
    session: TherapySession,
    decision: AiConsentDecision,
    at: datetime,
) -> None:
    with patch("app.services.client_ai_consent.utc_now", return_value=at):
        record_ai_consent(
            session.patient_id, decision, date(2026, 12, 18), "clinician", "u", repo=consents
        )


def _reload(
    repo: InMemoryTherapySessionRepository, session: TherapySession, owner: str
) -> TherapySession:
    found = repo.get(session.id, owner)
    assert found is not None
    return found


def _signed(session: TherapySession) -> list[str]:
    return [f"signed/{session.id}/therapist.pcm", f"signed/{session.id}/client.pcm"]


def _finalize(client: TestClient, session: TherapySession) -> Any:
    return client.post(f"/api/sessions/{session.id}/upload-audio/finalize")


def _multipart(client: TestClient, session: TherapySession) -> Any:
    return client.post(
        f"/api/sessions/{session.id}/upload-audio",
        files={
            "therapist_audio": ("t.pcm", b"therapist-audio", "application/octet-stream"),
            "client_audio": ("c.pcm", b"client-audio", "application/octet-stream"),
        },
    )


def _purges(audit: AuditService) -> list[dict[str, Any] | None]:
    return [e.changes for e in audited_entries(audit) if e.action == AuditAction.AUDIO_PURGED]


class TestFinalizeAfterInSessionDecline:
    def test_deletes_both_objects_and_queues_nothing(
        self,
        client: TestClient,
        rig: _Rig,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_consent_repo: InMemoryClientAiConsentRepository,
        mock_audit_service: AuditService,
        mock_user_id: str,
    ) -> None:
        session = _session(mock_session_repo, mock_user_id)
        other = _session(mock_session_repo, mock_user_id)
        rig.store(*_signed(session), f"signed/{session.id}/client.pcm.speech.wav", *_signed(other))
        _answer(mock_consent_repo, session, "declined", _STARTED + timedelta(minutes=2))

        resp = _finalize(client, session)

        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == SessionStatus.SCHEDULED
        assert rig.stored() == set(_signed(other))
        assert rig.nothing_queued()
        after = _reload(mock_session_repo, session, mock_user_id)
        assert after.status == SessionStatus.SCHEDULED
        assert after.audio_gcs_path is None
        assert after.started_at is None
        assert _purges(mock_audit_service) == [
            {"source": "client_declined", "objects": 3, "transcripts": 0, "transcripts_kept": 0}
        ]

    def test_a_retry_is_answered_the_same_way(
        self,
        client: TestClient,
        rig: _Rig,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_consent_repo: InMemoryClientAiConsentRepository,
        mock_user_id: str,
    ) -> None:
        session = _session(mock_session_repo, mock_user_id)
        rig.store(*_signed(session))
        _answer(mock_consent_repo, session, "declined", _STARTED + timedelta(minutes=2))

        first = _finalize(client, session)
        # The upload is re-sent after the discard, then finalized again.
        rig.store(*_signed(session))
        second = _finalize(client, session)

        assert (first.status_code, second.status_code) == (200, 200)
        assert second.json()["status"] == SessionStatus.SCHEDULED
        assert rig.stored() == set()
        assert rig.nothing_queued()

    def test_decline_at_the_start_instant_counts(
        self,
        client: TestClient,
        rig: _Rig,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_consent_repo: InMemoryClientAiConsentRepository,
        mock_user_id: str,
    ) -> None:
        session = _session(mock_session_repo, mock_user_id)
        rig.store(*_signed(session))
        _answer(mock_consent_repo, session, "declined", _STARTED)

        assert _finalize(client, session).status_code == 200
        assert rig.nothing_queued()


_DELETE = "app.services.declined_recording.AssemblyAiTranscriptionService.delete_transcript"


def _with_submitted_segment(
    repo: InMemoryTherapySessionRepository, session: TherapySession
) -> None:
    """Segment 0 went to the provider before the client answered; no poll has run."""
    session.status = SessionStatus.IN_PROGRESS
    session.transcription_job_metadata = {
        "provider": "assemblyai",
        "segments": [{"index": 0, "therapist": "t0", "client": "c0", "offset_seconds": 0}],
        "jobs": [
            {"transcript_id": "aai-seg0-t", "speaker": "Therapist", "segment_index": 0},
            {
                "transcript_id": "aai-seg0-c",
                "speaker": "Client",
                "segment_index": 0,
                "utterances": [{"speaker": "Client", "text": "words"}],
            },
            {"transcript_id": "standin-1", "standin": True, "segment_index": 0},
        ],
    }
    repo.update(session)


class TestProviderTranscriptsOfADiscard:
    def test_each_submitted_segment_is_deleted_at_the_provider(
        self,
        client: TestClient,
        rig: _Rig,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_consent_repo: InMemoryClientAiConsentRepository,
        mock_audit_service: AuditService,
        mock_user_id: str,
    ) -> None:
        session = _session(mock_session_repo, mock_user_id)
        _with_submitted_segment(mock_session_repo, session)
        rig.store(*_signed(session))
        _answer(mock_consent_repo, session, "declined", _STARTED + timedelta(minutes=2))

        with patch(_DELETE) as delete:
            resp = _finalize(client, session)

        assert resp.status_code == 200, resp.text
        assert sorted(c.args for c in delete.call_args_list) == [
            ("aai-key", "aai-seg0-c"),
            ("aai-key", "aai-seg0-t"),
        ]
        assert _reload(mock_session_repo, session, mock_user_id).transcription_job_metadata is None
        assert _purges(mock_audit_service) == [
            {"source": "client_declined", "objects": 2, "transcripts": 2, "transcripts_kept": 0}
        ]

    def test_a_refused_delete_keeps_only_the_id_and_a_retry_deletes_it(
        self,
        client: TestClient,
        rig: _Rig,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_consent_repo: InMemoryClientAiConsentRepository,
        mock_audit_service: AuditService,
        mock_user_id: str,
    ) -> None:
        session = _session(mock_session_repo, mock_user_id)
        _with_submitted_segment(mock_session_repo, session)
        _answer(mock_consent_repo, session, "declined", _STARTED + timedelta(minutes=2))

        def still_processing(_key: str, transcript_id: str) -> None:
            if transcript_id == "aai-seg0-c":
                raise httpx.HTTPStatusError(
                    "processing", request=MagicMock(), response=MagicMock(status_code=400)
                )

        with patch(_DELETE, side_effect=still_processing):
            assert _finalize(client, session).status_code == 200
        after = _reload(mock_session_repo, session, mock_user_id)
        assert after.transcription_job_metadata == {
            "discarded_jobs": [{"transcript_id": "aai-seg0-c"}]
        }

        with patch(_DELETE) as delete:
            assert _finalize(client, session).status_code == 200

        assert [c.args for c in delete.call_args_list] == [("aai-key", "aai-seg0-c")]
        assert _reload(mock_session_repo, session, mock_user_id).transcription_job_metadata is None
        assert [(p or {}).get("transcripts_kept") for p in _purges(mock_audit_service)] == [1, 0]


class TestFinalizeUnchanged:
    @pytest.mark.parametrize(
        ("answers"),
        [
            pytest.param([], id="no-answer"),
            pytest.param([("consented", 2)], id="agreed-in-session"),
            pytest.param([("declined", -1)], id="declined-before-start"),
            pytest.param([("declined", 2), ("consented", 3)], id="declined-then-agreed"),
        ],
    )
    def test_transcription_is_queued(
        self,
        client: TestClient,
        rig: _Rig,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_consent_repo: InMemoryClientAiConsentRepository,
        mock_audit_service: AuditService,
        mock_user_id: str,
        answers: list[tuple[AiConsentDecision, int]],
    ) -> None:
        session = _session(mock_session_repo, mock_user_id)
        rig.store(*_signed(session))
        for decision, minutes in answers:
            _answer(mock_consent_repo, session, decision, _STARTED + timedelta(minutes=minutes))

        resp = _finalize(client, session)

        assert resp.status_code in (200, 202), resp.text
        assert resp.json()["status"] == SessionStatus.TRANSCRIBING
        assert rig.stored() == set(_signed(session))
        assert not rig.nothing_queued()
        assert _purges(mock_audit_service) == []

    def test_a_signed_session_is_not_touched(
        self,
        client: TestClient,
        rig: _Rig,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_consent_repo: InMemoryClientAiConsentRepository,
        mock_user_id: str,
    ) -> None:
        session = _session(mock_session_repo, mock_user_id, SessionStatus.FINALIZED)
        session.audio_gcs_path = ",".join(_signed(session))
        mock_session_repo.update(session)
        rig.store(*_signed(session))
        _answer(mock_consent_repo, session, "declined", _STARTED + timedelta(days=1))

        resp = _finalize(client, session)

        assert resp.status_code == 400
        assert _reload(mock_session_repo, session, mock_user_id).status == SessionStatus.FINALIZED
        assert rig.stored() == set(_signed(session))


class TestMultipartAfterInSessionDecline:
    def test_stores_nothing_and_deletes_earlier_segments(
        self,
        client: TestClient,
        rig: _Rig,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_consent_repo: InMemoryClientAiConsentRepository,
        mock_audit_service: AuditService,
        mock_user_id: str,
    ) -> None:
        session = _session(mock_session_repo, mock_user_id)
        earlier = [
            f"audio/{session.id}/therapist.seg000.pcm",
            f"audio/{session.id}/client.seg000.pcm",
        ]
        rig.store(*earlier)
        _answer(mock_consent_repo, session, "declined", _STARTED + timedelta(minutes=2))

        resp = _multipart(client, session)

        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == SessionStatus.SCHEDULED
        assert rig.stored() == set()
        assert rig.nothing_queued()
        assert not rig.whisper.return_value.upload_audio.called
        assert _reload(mock_session_repo, session, mock_user_id).status == SessionStatus.SCHEDULED
        assert _purges(mock_audit_service) == [
            {"source": "client_declined", "objects": 2, "transcripts": 0, "transcripts_kept": 0}
        ]

    def test_an_agree_is_unchanged(
        self,
        client: TestClient,
        rig: _Rig,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_consent_repo: InMemoryClientAiConsentRepository,
        mock_user_id: str,
    ) -> None:
        session = _session(mock_session_repo, mock_user_id)
        _answer(mock_consent_repo, session, "consented", _STARTED + timedelta(minutes=2))

        resp = _multipart(client, session)

        assert resp.status_code in (200, 202), resp.text
        assert resp.json()["status"] == SessionStatus.TRANSCRIBING
        assert not rig.nothing_queued()

    def test_deletes_what_an_earlier_upload_recorded(
        self,
        client: TestClient,
        rig: _Rig,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_consent_repo: InMemoryClientAiConsentRepository,
        mock_user_id: str,
    ) -> None:
        # A failed earlier upload left its objects where the session points.
        session = _session(mock_session_repo, mock_user_id, SessionStatus.FAILED)
        earlier = [f"2026-12-18/{session.id}/a.pcm", f"2026-12-18/{session.id}/b.pcm"]
        session.audio_gcs_path = ",".join(earlier)
        mock_session_repo.update(session)
        rig.store(*earlier)
        _answer(mock_consent_repo, session, "declined", _STARTED + timedelta(minutes=2))

        assert _multipart(client, session).status_code == 200
        assert rig.stored() == set()
        assert _reload(mock_session_repo, session, mock_user_id).audio_gcs_path is None
