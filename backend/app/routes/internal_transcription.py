# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Internal transcription endpoints (service-authed, not user-facing).

Covers the AssemblyAI batch-transcription lifecycle once audio is in object
storage:

  * ``POST /api/internal/assemblyai-submit`` — reduce each channel to a
    single speech-only file with the energy VAD, stage it in object storage,
    and submit one AssemblyAI job per channel (fetched via a presigned GET).
    Runs on a Cloud Task so the multi-second submit never sits on the
    upload request thread.
  * ``POST /api/internal/transcription-poll`` — poll the submitted jobs;
    re-enqueue until every one is done, then merge and hand off.
  * ``POST /api/internal/transcription-complete`` — accept a finished
    transcript posted by an external worker and hand off.

The two hand-off routes and the shared ``process_transcription_result`` do
only cheap, bounded DB work (flip the session, persist the transcript) and
then enqueue the durable SOAP-generation worker — the LLM call never runs
inline here. Every endpoint is gated to the Cloud Tasks invoker service
account (``require_cloud_tasks_invoker``) — these routes drive privileged,
tenant-scoped work and must never be reachable by an ordinary user token.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from google.api_core.exceptions import AlreadyExists
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..auth.service import _resolve_practice, require_cloud_tasks_invoker
from ..db import (
    arm_current_user_id,
    create_standalone_session,
    publish_request_session,
    restore_request_session,
)
from ..db.models import NoteRow, TherapySessionRow
from ..db.platform_models import PlatformUserRow, PracticeRow

# Optional billing extension point, mirroring the trial gate in
# ``routes/sessions.py``. When a billing overlay is installed it registers
# ``app.routes.subscription``; otherwise the import fails and metering
# becomes a no-op, so OSS runs with no billing behaviour at all. The hook
# is called as ``record_recorded_session(email, session_id, settings, *,
# user_id)``; the account id rides along as a keyword so an implementation
# need not look the account up again by address.
try:
    from ..routes.subscription import (  # type: ignore[import-not-found]  # subscription routes exist only in the SaaS overlay
        record_recorded_session,
    )
except ImportError:  # pragma: no cover -- no subscription overlay installed
    record_recorded_session = None  # type: ignore[assignment]  # subscription routes exist only in the SaaS overlay
from ..models import SessionStatus, UploadTranscriptToSessionRequest
from ..models.audit import AuditAction
from ..notes.client_present import client_present_end, is_call, segments_from_utterances
from ..repositories import (
    get_notes_repository,
    get_patient_repository,
    get_session_repository,
    get_user_repository,
)
from ..services import (
    NoteService,
    RegistryNoteGenerationService,
    SessionNotFoundError,
    SOAPGenerationFailedError,
    get_audit_service,
)
from ..services.assemblyai_transcription_service import (
    AUDIO_CONTAINER_HEAD_BYTES,
    AssemblyAiTranscriptionService,
    RemoteAudio,
    is_one_sided,
    is_self_describing_audio,
    sniff_audio_container,
)
from ..services.cloud_tasks_service import enqueue_cloud_task
from ..services.file_storage import FileStorageProvider, file_storage_from_settings
from ..services.model_standin import model_standin_base_url
from ..services.session_audio_failure import session_audio_failure_extra
from ..services.session_service import SessionService
from ..services.session_transcription_standin import is_standin_job, standin_session_jobs
from ..services.transcription_keyterms import session_keyterms
from ..services.transcription_profile import transcription_profile_for_user
from ..settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from ..models.session import TherapySession
    from ..repositories.session import TherapySessionRepository

logger = logging.getLogger(__name__)

router = APIRouter(tags=["internal"])

# How long AssemblyAI's fetch of the staged speech-only audio has before the
# presigned GET expires. Fetches start within seconds of submit; an hour
# covers provider-side retries without leaving a long-lived URL around.
_SPEECH_AUDIO_URL_TTL_SECONDS = 3600


class TranscriptionCompleteRequest(BaseModel):
    """Callback payload from the transcription worker."""

    session_id: str
    tenant_db: str
    user_id: str
    transcript_content: str = Field(min_length=1)
    transcript_format: str = "vtt"


class TranscriptionPollRequest(BaseModel):
    """Cloud Task payload for polling AssemblyAI transcription status."""

    session_id: str
    user_id: str


class AssemblyAiSubmitRequest(BaseModel):
    """Cloud Task payload for submitting uploaded audio to AssemblyAI."""

    session_id: str
    user_id: str
    # Set only for a segmented (mid-session) upload; resolves which manifest
    # entry in ``transcription_job_metadata["segments"]`` to submit.
    segment_index: int | None = None


def _validate_tenant_db(tenant_db: str) -> None:
    """Validate that tenant_db corresponds to an active tenant."""
    with create_standalone_session() as db:
        practice = (
            db.execute(select(PracticeRow).where(PracticeRow.tenant_id == tenant_db))
            .scalars()
            .first()
        )

    if not practice:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Unknown tenant database",
        )


def _resolve_schema_for_user(user_id: str) -> str | None:
    """Resolve tenant schema from user_id via platform lookup."""
    with create_standalone_session() as tmp:
        user_row = tmp.get(PlatformUserRow, user_id)
        if user_row:
            practice = _resolve_practice(user_id, user_row.email)
            if practice:
                return practice[1]
    return None


def _meter_recorded_session(user_id: str, session_id: str) -> None:
    """Report a successfully transcribed recording to the billing overlay.

    No-op when no billing overlay is installed. This lives on the
    transcription-completion path rather than in the upload route's trial
    gate because only *recorded* sessions are billable — notes generated
    from uploaded or pasted transcripts are unlimited, and metering them
    would bill for something the pricing advertises as free.

    Never raises: a billing outage must not fail a clinician's
    transcription.
    """
    if record_recorded_session is None:
        return
    try:
        with create_standalone_session() as tmp:
            user_row = tmp.get(PlatformUserRow, user_id)
            email = user_row.email if user_row else None
        if email:
            record_recorded_session(email, session_id, get_settings(), user_id=user_id)
    except Exception:
        logger.exception("Could not meter recorded session %s", session_id)


def _record_transcript_upload_audit(session: TherapySession, user_id: str) -> None:
    """Emit SESSION_TRANSCRIPT_UPLOADED for a completed transcript.

    The user-facing upload ROUTE audits this, but the service-to-service
    completion path calls the service method directly and bypasses that
    route-level audit. This helper is the single funnel every completion path
    runs through, so the audit can't live on a route signature.
    get_audit_service() binds to the same armed, contextvar-scoped tenant
    session the caller commits, so the row lands in the tenant audit_logs in
    the same transaction.
    """
    audit_user = get_user_repository().get(user_id)
    if audit_user is not None:
        get_audit_service().log_session_action(
            AuditAction.SESSION_TRANSCRIPT_UPLOADED,
            audit_user,
            None,
            session,
        )


def _finish_without_transcript(
    session: TherapySession,
    session_repo: TherapySessionRepository,
    standalone_db: Any,
) -> dict[str, str]:
    """Resolve a session whose recording produced no speech.

    A silent recording, or one where nothing was captured, is an outcome
    rather than a fault. The empty string used to reach
    ``UploadTranscriptToSessionRequest``, whose ``content`` requires at least
    one character, and the ValidationError escaped as a 500 — which Cloud
    Tasks retried, turning one silent recording into a burst of server errors
    while the session sat unresolved.

    Ends the session terminally with a reason the clinician can read, and
    returns the success shape so the queue stops re-driving it. The caller
    returns immediately, which is also what keeps the SOAP worker unqueued:
    there is nothing to generate a note from.
    """
    logger.info(
        "Session %s produced an empty transcript; finishing without a note",
        session.id,
    )
    session.status = SessionStatus.FAILED
    session.error = "No speech was detected in this recording."
    session_repo.update(session)
    if standalone_db:
        standalone_db.commit()
    return {
        "id": session.id,
        "status": session.status,
        "message": "Transcript was empty; nothing to generate.",
    }


def _advance_to_recording_complete(
    session: TherapySession, session_repo: TherapySessionRepository
) -> None:
    """AssemblyAI completes while the session is still TRANSCRIBING, but
    ``prepare_transcript_session_for_generation`` requires
    recording_complete/failed — so advance it first."""
    if session.status == SessionStatus.TRANSCRIBING:
        session.status = SessionStatus.RECORDING_COMPLETE
        session_repo.update(session)
    elif session.status != SessionStatus.FAILED:
        logger.warning(
            "Session %s in unexpected status %s (expected transcribing); proceeding",
            session.id,
            session.status,
        )


def process_transcription_result(
    *,
    session_id: str,
    user_id: str,
    transcript_content: str,
    transcript_format: str = "google_meet",
    client_present_end_seconds: float | None = None,
) -> dict[str, str]:
    """Persist the transcript and hand SOAP generation to the shared worker.

    Shared logic used by both the HTTP callback endpoint (for external
    workers) and the in-process poll completion. This path does only the
    cheap, bounded DB work — flip the session to PROCESSING and persist the
    transcript — then enqueues the durable Cloud Tasks worker
    (``/api/internal/jobs/generate-soap``), which re-resolves the tenant from
    ``user_id`` and runs the multi-second LLM call off this request thread.
    The note is never generated inline here.
    """
    settings = get_settings()

    schema_name = _resolve_schema_for_user(user_id)
    standalone_db = create_standalone_session(practice_schema=schema_name)
    # Publish rather than set: this runs on a request thread, so something else
    # (the middleware) usually has a session open with a transaction already
    # begun. Publishing releases that session for the duration and restores it
    # afterwards; a bare set would strand it AND leave the request with no
    # session at all once this returns.
    binding = publish_request_session(standalone_db)
    # Arm the RLS GUC for this user so the SOAP session/note writes pass the
    # tenant tables' WITH CHECK policies under a NOBYPASSRLS role. This
    # off-request path doesn't go through the normal request auth, so it must
    # arm the GUC itself. Harmless when no tenant schema is set (single
    # tenant): just an unused session var.
    arm_current_user_id(standalone_db, user_id)

    try:
        # Repos read the active DB session from the request contextvar
        # published above, so no session arg is passed here.
        session_repo = get_session_repository()
        patient_repo = get_patient_repository()
        soap_service = RegistryNoteGenerationService()
        # Mirror the user-facing get_session_service() wiring: SessionService
        # requires a note_service. Build it from the same plain,
        # contextvar-scoped repo factory the request path uses, so this
        # background completion path can't drift out of sync with the
        # request-scoped dependency graph.
        note_service = NoteService(get_notes_repository())
        session_service = SessionService(session_repo, patient_repo, soap_service, note_service)

        session = session_repo.get(session_id, user_id)
        if not session:
            raise SessionNotFoundError(f"Session {session_id} not found")

        # Already generated (or finalized): nothing to do. A late duplicate
        # poll/callback after the worker finished must not regenerate.
        if session.status in (
            SessionStatus.PENDING_REVIEW,
            SessionStatus.FINALIZED,
        ):
            logger.info(
                "Session %s already has a note (status=%s); skipping",
                session.id,
                session.status,
            )
            return {
                "id": session.id,
                "status": session.status,
                "message": "Transcript already processed.",
            }

        # A transcript with nothing in it is a real outcome — a silent
        # recording, or one where no speech was captured — not a fault to
        # raise on. UploadTranscriptToSessionRequest requires at least one
        # character, so an empty string reached pydantic and the
        # ValidationError escaped as a 500. Cloud Tasks then retried it, so a
        # single silent recording produced a burst of server errors while the
        # session sat unresolved. Resolve it here instead, terminally, and
        # return the success shape so the queue stops re-driving it.
        if not transcript_content.strip():
            return _finish_without_transcript(session, session_repo, standalone_db)

        # Generation already handed off (a retry, or the second AssemblyAI
        # channel completing right behind the first). The transcript is
        # persisted and the session is PROCESSING; don't re-persist (that
        # would reset PROCESSING) — just ensure the worker is queued, since a
        # prior enqueue may have failed after the transcript commit.
        if session.status == SessionStatus.PROCESSING:
            logger.info(
                "Session %s already PROCESSING; ensuring generate-soap is queued",
                session.id,
            )
        else:
            _advance_to_recording_complete(session, session_repo)

            transcript_request = UploadTranscriptToSessionRequest(
                format=transcript_format,
                content=transcript_content,
            )
            # Request-thread half only: persist the transcript + PROCESSING and
            # commit. Releases the connection before any LLM call — the note is
            # generated on the shared Cloud Tasks worker, never inline here
            # (generating inline held this request's DB connection across the
            # multi-second LLM call; an idle SSL drop then 500'd the
            # PENDING_REVIEW write and orphaned the session in PROCESSING).
            session = session_service.prepare_transcript_session_for_generation(
                session_id,
                user_id,
                transcript_request,
                client_present_end_seconds=client_present_end_seconds,
            )
            _record_transcript_upload_audit(session, user_id)

            if standalone_db:
                standalone_db.commit()

            # Meter exactly here: this branch is the one place a recording
            # is newly transcribed. The PENDING_REVIEW/FINALIZED early
            # return and the PROCESSING branch above both skip it, so a
            # duplicate poll or a retried callback cannot double-count —
            # and the meter event carries the session id as Stripe's
            # idempotency key as a second line of defence.
            _meter_recorded_session(user_id, session_id)

        # Hand the multi-second SOAP generation to the durable shared worker.
        # It re-resolves the tenant schema from user_id (no schema/PHI in the
        # payload), runs the LLM off this request thread, and flips the session
        # to PENDING_REVIEW / FAILED. task_name=session_id dedupes a retry or a
        # double-channel completion within the queue's retention window.
        try:
            enqueue_cloud_task(
                queue_name=settings.soap_generation_task_queue,
                endpoint_path="/api/internal/jobs/generate-soap",
                payload={"session_id": session_id, "user_id": user_id},
                task_name=session_id,
                dispatch_deadline_seconds=settings.soap_generation_dispatch_deadline_seconds,
            )
        except AlreadyExists:
            logger.info("generate-soap already enqueued for session %s (dedup)", session_id)

        logger.info(
            "Transcription callback complete: session=%s status=%s (SOAP generation queued)",
            session.id,
            session.status,
        )
        return {
            "id": session.id,
            "status": session.status,
            "message": "Transcript received. SOAP generation queued.",
        }
    except Exception:
        if standalone_db:
            standalone_db.rollback()
        raise
    finally:
        if standalone_db:
            standalone_db.close()
        restore_request_session(binding)


@router.post(
    "/api/internal/transcription-complete", dependencies=[Depends(require_cloud_tasks_invoker)]
)
def transcription_complete(
    request: TranscriptionCompleteRequest,
) -> dict[str, str]:
    """Receive a completed transcript from an external worker and start SOAP."""
    _validate_tenant_db(request.tenant_db)

    try:
        return process_transcription_result(
            session_id=request.session_id,
            user_id=request.user_id,
            transcript_content=request.transcript_content,
            transcript_format=request.transcript_format,
        )
    except SessionNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session {request.session_id} not found",
        ) from None
    except SOAPGenerationFailedError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SOAP generation failed after transcription",
        ) from None


def _delete_staged_speech_objects(audio_gcs_path: str | None, session_id: str) -> None:
    """Delete the per-channel staged speech-only object once polling is done.

    ``assemblyai_submit`` stages a speech-only copy of each channel next to
    its source object, named ``"<object>.speech.<ext>"`` — the extension
    follows the sniffed audio container and isn't recorded anywhere, so this
    lists by prefix rather than guessing it. Best-effort: a failure here
    leaves the object for ``hard_purge_cron``'s sibling sweep to catch later,
    so it only logs a warning instead of failing the poll.
    """
    if not audio_gcs_path or "," not in audio_gcs_path:
        return
    settings = get_settings()
    bucket = settings.transcription_audio_bucket
    storage = file_storage_from_settings(settings)
    parts = [part.strip() for part in audio_gcs_path.split(",", 1)]
    for part_index, object_name in enumerate(parts):
        if not object_name:
            continue
        try:
            for sibling in storage.list_names(bucket=bucket, prefix=f"{object_name}.speech."):
                storage.delete(bucket=bucket, object_name=sibling)
        except Exception:
            logger.warning(
                "transcription-poll: failed to delete staged speech object session=%s part=%d",
                session_id,
                part_index,
                exc_info=True,
            )


def _find_segment(metadata: dict[str, Any], segment_index: int) -> dict[str, Any] | None:
    """Look up one segment's manifest entry by index."""
    segments: list[dict[str, Any]] = metadata.get("segments") or []
    for segment in segments:
        if segment.get("index") == segment_index:
            return segment
    return None


def _channel_audio(
    storage: FileStorageProvider, bucket: str, object_name: str, inline_max_bytes: int
) -> bytes | RemoteAudio:
    """One channel for the submit step: its bytes, or a URL when it is too large.

    Preparing a channel in memory (silence trimming, downmixing) holds the whole
    recording plus several working copies, so peak memory is a multiple of the
    channel's size. Above ``inline_max_bytes`` the channel is handed to the
    provider by signed URL as stored instead, which needs only its first bytes
    read here. That only works for a self-describing container; a headerless
    channel that large is refused rather than loaded.
    """
    meta = storage.fetch_metadata(bucket=bucket, object_name=object_name)
    if meta is None or meta[0] <= inline_max_bytes:
        return storage.download_bytes(bucket=bucket, object_name=object_name)
    size = meta[0]
    head = storage.download_head(
        bucket=bucket, object_name=object_name, length=AUDIO_CONTAINER_HEAD_BYTES
    )
    if not is_self_describing_audio(head):
        raise ValueError(
            f"a {size}-byte audio channel has no WAV or AAC header and is too large "
            "to prepare in memory"
        )
    logger.info("assemblyai-submit: %d-byte channel submitted by URL, untrimmed", size)
    return RemoteAudio(
        storage.make_download_url(
            bucket=bucket, object_name=object_name, ttl_seconds=_SPEECH_AUDIO_URL_TTL_SECONDS
        )
    )


def _resolve_submit_target(
    db: Session,
    session_row: TherapySessionRow,
    metadata: dict[str, Any],
    session_id: str,
    user_id: str,
    segment_index: int | None,
) -> tuple[str, str, float] | dict[str, str]:
    """Resolve which two objects to submit and their session-start offset.

    Returns ``(therapist_object, client_object, offset_seconds)`` to submit,
    or a status dict when the caller should return immediately (segment
    missing from the manifest, already submitted, or audio incomplete).
    """
    if segment_index is not None:
        segment = _find_segment(metadata, segment_index)
        if segment is None:
            logger.warning(
                "assemblyai-submit: session %s has no manifest entry for segment %d "
                "— dropping (non-retryable)",
                session_id,
                segment_index,
            )
            return {"status": "not_found"}

        already_submitted = any(
            job.get("segment_index") == segment_index for job in metadata.get("jobs", [])
        )
        if already_submitted:
            logger.info(
                "assemblyai-submit: session %s segment %d already submitted",
                session_id,
                segment_index,
            )
            if metadata.get("final"):
                _enqueue_poll(session_id, user_id)
            return {"status": "already_submitted"}

        return (segment["therapist"], segment["client"], float(segment["offset_seconds"]))

    # Already submitted (a retry, or a double-enqueue): don't re-submit to
    # AssemblyAI — just make sure the poller is running.
    if metadata.get("jobs"):
        logger.info(
            "assemblyai-submit: session %s already submitted; ensuring poll is queued",
            session_id,
        )
        _enqueue_poll(session_id, user_id)
        return {"status": "already_submitted"}

    audio_path = session_row.audio_gcs_path
    if not audio_path or "," not in audio_path:
        logger.error(
            "assemblyai-submit: session %s has no dual-channel audio path",
            session_id,
            extra=session_audio_failure_extra("transcription_submit", user_id),
        )
        session_row.status = SessionStatus.FAILED.value
        session_row.error = "Audio upload incomplete; cannot transcribe."
        db.commit()
        return {"status": "error"}

    therapist_object, client_object = (part.strip() for part in audio_path.split(",", 1))
    return (therapist_object, client_object, 0.0)


def _submit_to_provider(
    db: Session,
    storage: FileStorageProvider,
    channel_objects: tuple[str, str],
    *,
    user_id: str,
    stage: Callable[[str, bytes], str],
    keyterms: list[str],
) -> list[dict[str, Any]]:
    """Submit both channels to the provider; one job each."""
    settings = get_settings()
    bucket = settings.transcription_audio_bucket
    inline_max = settings.transcription_inline_audio_max_bytes
    therapist_object, client_object = channel_objects
    therapist_audio = _channel_audio(storage, bucket, therapist_object, inline_max)
    client_audio = _channel_audio(storage, bucket, client_object, inline_max)
    service = AssemblyAiTranscriptionService(settings)
    transcription_profile = transcription_profile_for_user(db, user_id)
    return asyncio.run(
        service.submit_dual_channel(
            therapist_audio=therapist_audio,
            client_audio=client_audio,
            audio_url_factory=stage,
            keyterms=keyterms,
            transcription_profile=transcription_profile,
        )
    )


@router.post(
    "/api/internal/assemblyai-submit",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_cloud_tasks_invoker)],
)
def assemblyai_submit(
    request: AssemblyAiSubmitRequest,
) -> dict[str, str]:
    """Submit uploaded dual-channel audio to AssemblyAI (Cloud Tasks worker).

    Reads the two channel objects the upload route streamed to object
    storage, runs the VAD split + region upload + submit off the upload
    request thread, records the job ids, and enqueues the poller. Invoked
    only by Cloud Tasks (service-account OIDC).

    Idempotent under retry: if the jobs are already recorded it just ensures
    the poller is queued. A submit failure marks the session ``failed`` and
    answers 200 so the queue does not loop a broken job — the session is then
    in a retryable status and the client can re-upload.

    A request carrying ``segment_index`` submits one manifest segment instead
    of the whole-session audio path: its jobs are tagged with that index and
    appended to (never replacing) the recorded jobs, and the poller is only
    enqueued once the manifest is ``final`` — polling before the session
    finishes recording would burn the poll budget on a job that isn't done
    yet.
    """
    settings = get_settings()
    schema_name = _resolve_schema_for_user(request.user_id)
    segment_index = request.segment_index

    with create_standalone_session(practice_schema=schema_name) as db:
        # Arm the RLS GUC so the tenant-scoped TherapySessionRow lookup isn't
        # fail-closed to zero rows under a NOBYPASSRLS role.
        if schema_name is not None:
            arm_current_user_id(db, request.user_id)

        session_row = (
            db.execute(
                select(TherapySessionRow).filter_by(id=request.session_id, user_id=request.user_id)
            )
            .scalars()
            .first()
        )
        if not session_row:
            logger.warning(
                "assemblyai-submit: session %s not found — dropping (non-retryable)",
                request.session_id,
            )
            return {"status": "not_found"}

        metadata = session_row.transcription_job_metadata or {}

        target = _resolve_submit_target(
            db, session_row, metadata, request.session_id, request.user_id, segment_index
        )
        if isinstance(target, dict):
            return target
        therapist_object, client_object, segment_offset_seconds = target

        bucket = settings.transcription_audio_bucket
        storage = file_storage_from_settings(settings)

        # The prepared audio is staged back into the bucket and handed to
        # AssemblyAI as a presigned GET, so the (potentially large) audio never
        # has to be pushed through this process a second time. The extension +
        # content-type follow the prepared bytes (WAV or AAC).
        base_objects = {"Therapist": therapist_object, "Client": client_object}

        def _stage_prepared_audio(speaker: str, prepared_bytes: bytes) -> str:
            ext, content_type = sniff_audio_container(prepared_bytes)
            object_name = f"{base_objects[speaker]}.speech.{ext}"
            storage.upload_bytes(
                bucket=bucket,
                object_name=object_name,
                data=prepared_bytes,
                content_type=content_type,
            )
            return storage.make_download_url(
                bucket=bucket,
                object_name=object_name,
                ttl_seconds=_SPEECH_AUDIO_URL_TTL_SECONDS,
            )

        keyterms = (
            session_keyterms(db, session_row.patient_id, request.user_id)
            if settings.assemblyai_chart_keyterms
            else []
        )
        logger.info(
            "assemblyai-submit: session=%s vocabulary of %d terms",
            request.session_id,
            len(keyterms),
        )
        # A practice listed in MODEL_STANDIN_PRACTICES is transcribed by the
        # stand-in: its jobs come back complete, so the poll asks no provider.
        standin = model_standin_base_url()
        try:
            jobs = (
                standin_session_jobs(
                    standin,
                    offset_seconds=segment_offset_seconds if segment_index is not None else 0.0,
                )
                if standin
                else _submit_to_provider(
                    db,
                    storage,
                    (therapist_object, client_object),
                    user_id=request.user_id,
                    stage=_stage_prepared_audio,
                    keyterms=keyterms,
                )
            )
        except Exception as exc:
            # Fail hard rather than loop the queue: mark the session failed and
            # answer 200. failed is a retryable upload status, so the client can
            # re-upload to try again.
            logger.exception(
                "assemblyai-submit failed for session %s",
                request.session_id,
                extra=session_audio_failure_extra("transcription_submit", request.user_id),
            )
            session_row.status = SessionStatus.FAILED.value
            session_row.error = f"Transcription submit failed: {exc}"
            db.commit()
            return {"status": "error"}

        if segment_index is not None:
            if not standin:
                jobs = AssemblyAiTranscriptionService.shift_job_offsets(
                    jobs, segment_offset_seconds
                )
            for job in jobs:
                job["segment_index"] = segment_index
            session_row.transcription_job_metadata = {
                **metadata,
                "jobs": [*metadata.get("jobs", []), *jobs],
            }
            should_poll = bool(metadata.get("final"))
        else:
            session_row.transcription_job_metadata = {"provider": "assemblyai", "jobs": jobs}
            should_poll = True
        db.commit()

    if should_poll:
        _enqueue_poll(request.session_id, request.user_id)
        logger.info(
            "assemblyai-submit: session=%s submitted %d jobs; poll queued",
            request.session_id,
            len(jobs),
        )
    else:
        logger.info(
            "assemblyai-submit: session=%s submitted segment %d (%d jobs); "
            "awaiting final segment before polling",
            request.session_id,
            segment_index,
            len(jobs),
        )
    return {"status": "ok"}


def _enqueue_poll(session_id: str, user_id: str) -> None:
    """Enqueue the AssemblyAI poller (HIPAA: no schema_name in payload)."""
    enqueue_cloud_task(
        queue_name=get_settings().transcription_task_queue,
        endpoint_path="/api/internal/transcription-poll",
        payload={"session_id": session_id, "user_id": user_id},
    )


# Poll pacing: cycles are spaced so a long transcription doesn't hot-loop the
# queue, and capped so a job the provider never finishes becomes a visible
# failure instead of a session stuck in TRANSCRIBING forever.
_POLL_CYCLE_DELAY_SECONDS = 15
_MAX_POLL_CYCLES = 240  # x 15s = ~60 minutes of polling


def _poll_job_status(api_key: str, job: dict, session_id: str) -> tuple[str, dict | None] | None:
    """Check one job's status, tolerating a transient provider error.

    Returns ``None`` (leave the job pending this cycle) on a transient httpx
    error — 429/5xx/timeout/connection drop — mirroring how the submit path
    already tolerates provider failures. The caller's existing re-enqueue
    path retries the job next cycle; never raise out of here and never fail
    the session for a transient error.
    """
    try:
        return AssemblyAiTranscriptionService.check_job_status(api_key, job["transcript_id"])
    except httpx.HTTPError as exc:
        logger.warning(
            "Transcription poll: provider error on job %s (session=%s): %s",
            job["transcript_id"],
            session_id,
            exc,
        )
        return None


def _poll_pending_jobs(api_key: str, jobs: list[dict], session_id: str) -> str | None:
    """Poll every job still missing utterances, mutating ``jobs`` in place.

    Returns an application-level error message if AssemblyAI reported one
    (stops at the first, matching prior behavior), else ``None``. A job whose
    provider check hits a transient httpx error is left pending — it is not
    an application-level error and does not stop the loop.
    """
    for job in jobs:
        if "utterances" in job:
            continue  # fetched on an earlier cycle
        status_result = _poll_job_status(api_key, job, session_id)
        if status_result is None:
            continue  # transient provider error; retried next cycle
        job_status, result = status_result
        if job_status == "error":
            error_detail = result.get("error", "unknown") if result else "unknown"
            return f"AssemblyAI job {job['transcript_id']}: {error_detail}"
        if job_status == "completed" and result is not None:
            job["utterances"] = AssemblyAiTranscriptionService.parse_result(job, result)
    return None


def _awaiting_segments(job_metadata: dict[str, Any], jobs: list[dict]) -> bool:
    """Whether a segmented manifest is still missing its final segment or a job.

    A segment's submit task can land after this poll cycle starts, so
    finishing as soon as every *recorded* job has utterances isn't enough —
    segmented sessions also need the manifest itself marked ``final`` and
    every listed segment to have a tagged job.
    """
    segments: list[dict[str, Any]] = job_metadata.get("segments") or []
    if not segments:
        return False
    if not job_metadata.get("final"):
        return True
    tagged = {job.get("segment_index") for job in jobs}
    return any(seg["index"] not in tagged for seg in segments)


def _warn_if_one_sided(
    jobs: list[dict[str, Any]],
    session_id: str,
    *,
    video_platform: str | None,
    note_type: str | None,
) -> None:
    """Flag a video-call SOAP session whose client channel is nearly empty.

    Only video calls are judged: there the client's voice arrives through the
    call, on the system-audio channel, so an empty client channel means the
    capture failed. In person, both voices land on the mic and the client
    channel is legitimately empty — no ``video_platform``, no judgement.
    Meeting summaries are skipped too (a dictation or a room has no client
    channel to expect).

    The note still generates; this only makes the problem visible (an ops
    alert keys on ``alert_type``). Counts only — no transcript text is logged.
    """
    if not video_platform or (note_type or "soap") != "soap":
        return
    counts = AssemblyAiTranscriptionService.channel_word_counts(jobs)
    span = AssemblyAiTranscriptionService.recording_span_seconds(jobs)
    if not is_one_sided(counts, span):
        return
    logger.warning(
        "companion_session_alert one_sided session=%s therapist_words=%d client_words=%d",
        session_id,
        counts.get("Therapist", 0),
        counts.get("Client", 0),
        extra={
            "alert_type": "companion_session_alert",
            "condition": "one_sided",
            "session_id": session_id,
            "therapist_words": counts.get("Therapist", 0),
            "client_words": counts.get("Client", 0),
            "span_seconds": round(span),
            "page": False,
        },
    )


@router.post(
    "/api/internal/transcription-poll", dependencies=[Depends(require_cloud_tasks_invoker)]
)
def transcription_poll(
    request: TranscriptionPollRequest,
) -> dict[str, str]:
    """Poll AssemblyAI for transcription completion (called by Cloud Tasks).

    Each completed job's parsed utterances are persisted into the session's
    job metadata the first time they're seen, so later cycles only hit the
    provider for jobs still pending — a cycle's cost can't grow with how
    much has already finished.
    """
    settings = get_settings()
    schema_name = _resolve_schema_for_user(request.user_id)

    with create_standalone_session(practice_schema=schema_name) as db:
        # Arm the RLS GUC so the tenant-scoped TherapySessionRow lookup below
        # isn't fail-closed to zero rows under a NOBYPASSRLS role.
        if schema_name is not None:
            arm_current_user_id(db, request.user_id)
        session_row = (
            db.execute(
                select(TherapySessionRow).filter_by(id=request.session_id, user_id=request.user_id)
            )
            .scalars()
            .first()
        )

        if not session_row:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Session {request.session_id} not found",
            )

        audio_gcs_path = session_row.audio_gcs_path
        video_platform = session_row.video_platform
        # The session's note type lives on its Note row (set at schedule
        # time); no row yet means the default, SOAP — as in session_service.
        note_type = (
            db.execute(select(NoteRow.note_type).filter_by(session_id=request.session_id))
            .scalars()
            .first()
        )
        job_metadata = session_row.transcription_job_metadata
        if not job_metadata or not job_metadata.get("jobs"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No transcription jobs found for this session",
            )

        api_key = settings.assemblyai_api_key.get_secret_value()
        jobs = job_metadata["jobs"]
        error_msg = _poll_pending_jobs(api_key, jobs, request.session_id)

        poll_cycles = int(job_metadata.get("poll_cycles", 0)) + 1
        # New top-level dict so the ORM sees the JSON column change; the
        # mutated jobs list rides along inside it.
        session_row.transcription_job_metadata = {
            **job_metadata,
            "jobs": jobs,
            "poll_cycles": poll_cycles,
        }

        if error_msg:
            logger.error(
                "Transcription poll failed: session=%s %s",
                request.session_id,
                error_msg,
                extra=session_audio_failure_extra("transcription", request.user_id),
            )
            session_row.status = "failed"
            session_row.error = f"Transcription failed: {error_msg}"
            db.commit()
            return {"status": "error", "detail": error_msg}

        pending = sum(1 for job in jobs if "utterances" not in job)
        awaiting_segments = _awaiting_segments(job_metadata, jobs)
        if pending or awaiting_segments:
            total = len(jobs)
            if poll_cycles >= _MAX_POLL_CYCLES:
                logger.error(
                    "Transcription poll budget exhausted: session=%s %d/%d complete "
                    "after %d cycles",
                    request.session_id,
                    total - pending,
                    total,
                    poll_cycles,
                    extra=session_audio_failure_extra("transcription", request.user_id),
                )
                session_row.status = "failed"
                session_row.error = "Transcription timed out. Please retry the upload."
                db.commit()
                return {"status": "error", "detail": "poll budget exhausted"}

            # Commit the fetched utterances before re-enqueueing: if the
            # enqueue fails and Cloud Tasks retries this cycle, the retry
            # skips everything already fetched.
            db.commit()
            enqueue_cloud_task(
                queue_name=settings.transcription_task_queue,
                endpoint_path="/api/internal/transcription-poll",
                payload={"session_id": request.session_id, "user_id": request.user_id},
                schedule_delay_seconds=_POLL_CYCLE_DELAY_SECONDS,
            )
            logger.info(
                "Transcription poll: %d/%d complete, next cycle in %ds: session=%s",
                total - pending,
                total,
                _POLL_CYCLE_DELAY_SECONDS,
                request.session_id,
            )
            return {"status": "polling", "detail": f"{total - pending}/{total} complete"}

        db.commit()

    _warn_if_one_sided(jobs, request.session_id, video_platform=video_platform, note_type=note_type)
    transcript = AssemblyAiTranscriptionService.merge_utterances(jobs)
    # Measured here, from the provider's own utterance ends: the merged text
    # keeps only each turn's start.
    boundary = client_present_end(
        segments_from_utterances(u for job in jobs for u in job.get("utterances", [])),
        client_channel_expected=is_call(video_platform),
    )
    _delete_staged_speech_objects(audio_gcs_path, request.session_id)

    try:
        result = process_transcription_result(
            session_id=request.session_id,
            user_id=request.user_id,
            transcript_content=transcript,
            # process_completed_jobs emits bracketed canonical lines
            # ("[HH:MM:SS]" on its own line, then "Speaker: text") — the
            # google_meet shape, NOT WebVTT. Labeling it "vtt" routes it to
            # the _normalize_vtt parser, which only emits on "-->" cues, finds
            # none, and returns "" — so every SOAP comes back empty ("No
            # transcript provided"). Match the label to the bytes.
            transcript_format="google_meet",
            client_present_end_seconds=boundary,
        )
    except SessionNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session {request.session_id} not found",
        ) from None
    except SOAPGenerationFailedError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SOAP generation failed after transcription",
        ) from None

    _delete_completed_jobs(api_key, jobs)
    return result


def _delete_completed_jobs(api_key: str, jobs: list[dict]) -> None:
    """Delete each job's transcript now that its utterances are merged in.

    Best-effort: the session already has the merged transcript by this
    point, so a delete failure here doesn't affect the session -- it just
    leaves that job's transcript in AssemblyAI-side storage a bit longer.
    """
    for job in jobs:
        if is_standin_job(job):
            continue  # never held by the provider
        transcript_id = job["transcript_id"]
        try:
            AssemblyAiTranscriptionService.delete_transcript(api_key, transcript_id)
        except httpx.HTTPError:
            logger.warning(
                "Transcription poll: could not delete AssemblyAI transcript %s", transcript_id
            )
