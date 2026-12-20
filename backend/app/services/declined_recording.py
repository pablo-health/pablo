# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Refusing to transcribe audio the client declined while it was being recorded.

A client asked once recording starts may say no. The recorder deletes that
audio itself; this is the server's own check, for a recorder that did not.
Both audio upload routes call :func:`discard_if_declined` once they have the
session and before anything is stored or queued. When the client's latest
AI-notes answer is a decline recorded at or after the session began, every
stored object of the recording is deleted, nothing is queued, and the session
returns to ``scheduled``, the state a note is written by hand from. A segment
the provider already has is deleted there too; a delete the provider refuses
keeps its id under ``discarded_jobs``, retried on every later discard.
Repeating the call is safe. The audit row carries the session id and counts.

A decline from before the start never reaches an upload: the start gate in
:mod:`app.services.recording_consent` refuses that session.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Annotated, Any

import httpx
from fastapi import Depends

from ..models import AuditAction, SessionStatus
from ..repositories import get_client_ai_consent_repository
from ..repositories.client_ai_consent import ClientAiConsentRepository
from ..settings import get_settings
from ..utcnow import utc_now
from .assemblyai_transcription_service import AssemblyAiTranscriptionService
from .client_ai_consent import ai_consent_record
from .session_transcription_standin import is_standin_job

if TYPE_CHECKING:
    from fastapi import Request

    from ..models import TherapySession, User
    from ..repositories import TherapySessionRepository
    from .audit_service import AuditService

logger = logging.getLogger(__name__)

ConsentRepo = Annotated[ClientAiConsentRepository, Depends(get_client_ai_consent_repository)]

DECLINED_MESSAGE = (
    "The client declined AI-assisted notes during this session. "
    "The recording was deleted; write this note yourself."
)

#: Where an upload may arrive, plus ``SCHEDULED``, where a discard leaves it.
_CHECKED_STATUSES = frozenset(
    {
        SessionStatus.IN_PROGRESS,
        SessionStatus.RECORDING_COMPLETE,
        SessionStatus.TRANSCRIBING,
        SessionStatus.FAILED,
        SessionStatus.SCHEDULED,
    }
)


def declined_during_session(session: TherapySession, consents: ClientAiConsentRepository) -> bool:
    """Whether the client's latest answer is a decline recorded since the session began."""
    if session.status not in _CHECKED_STATUSES:
        return False
    current = ai_consent_record(session.patient_id, repo=consents).current
    if current is None or current.decision != "declined":
        return False
    return current.recorded_at >= (session.started_at or session.created_at)


def discard_if_declined(
    session: TherapySession,
    consents: ClientAiConsentRepository,
    session_repo: TherapySessionRepository,
    user: User,
    request: Request,
    audit: AuditService,
) -> bool:
    """Discard the session's recording if the client declined during it; say whether it did."""
    if not declined_during_session(session, consents):
        return False
    deleted = _delete_recording(session)
    transcripts, kept = _delete_provider_transcripts(session.transcription_job_metadata or {})
    session.status = SessionStatus.SCHEDULED
    session.started_at = None
    session.ended_at = None
    session.audio_gcs_path = None
    session.transcription_job_metadata = {"discarded_jobs": kept} if kept else None
    session.updated_at = utc_now()
    session_repo.update(session)
    audit.log_session_action(
        AuditAction.AUDIO_PURGED,
        user,
        request,
        session,
        changes={
            "source": "client_declined",
            "objects": deleted,
            "transcripts": transcripts,
            "transcripts_kept": len(kept),
        },
    )
    return True


def _delete_recording(session: TherapySession) -> int:
    """Delete every stored object of the session's audio, and return how many there were.

    Each transport keeps a session's channels under its own prefix, and any
    earlier upload's objects are named on ``audio_gcs_path``; listing by those
    prefixes also finds segments and staged speech-only copies.
    """
    settings = get_settings()
    bucket = settings.transcription_audio_bucket
    if not bucket:
        return 0
    from .file_storage import file_storage_from_settings

    storage = file_storage_from_settings(settings)
    prefixes = {
        f"audio/{session.id}/",
        f"signed/{session.id}/",
        *(p.strip() for p in (session.audio_gcs_path or "").split(",") if p.strip()),
    }
    names = {n for prefix in prefixes for n in storage.list_names(bucket=bucket, prefix=prefix)}
    for name in sorted(names):
        storage.delete_all_versions(bucket=bucket, object_name=name)
    return len(names)


def _delete_provider_transcripts(metadata: dict[str, Any]) -> tuple[int, list[dict[str, str]]]:
    """Delete the provider's copy of each submitted segment; return (deleted, still held).

    A job still processing may refuse the delete. Only its id is kept: a
    merged job also carries transcript text, which the discard must not keep.
    """
    ids = sorted(
        {
            job["transcript_id"]
            for job in (*metadata.get("jobs", ()), *metadata.get("discarded_jobs", ()))
            if "transcript_id" in job and not is_standin_job(job)
        }
    )
    if not ids:
        return 0, []
    api_key = get_settings().assemblyai_api_key.get_secret_value()
    kept = []
    for transcript_id in ids:
        try:
            AssemblyAiTranscriptionService.delete_transcript(api_key, transcript_id)
        except httpx.HTTPError:
            logger.warning("Declined recording: could not delete transcript %s", transcript_id)
            kept.append({"transcript_id": transcript_id})
    return len(ids) - len(kept), kept
