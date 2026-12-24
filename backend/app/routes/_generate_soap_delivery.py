# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""One delivery of the generate-soap job: what it did, and what follows it.

Each delivery logs one line of ids, outcome and duration. A delivery that
finds another attempt drafting answers ``503`` so the queue tries again. When
that happens on the queue's final attempt, nothing would try again, and a
holder that never finishes would leave the session ``PROCESSING`` for good.
So the final attempt queues one check, under a new task name, for when the
hold runs out. That check drafts the note if the holder never settled it. The
number of checks per session is capped; past the cap the delivery logs the
note-stage ``session_audio_failure`` event, which a deployment alerts on.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from fastapi import HTTPException, status
from google.api_core.exceptions import AlreadyExists
from pydantic import BaseModel

from ..jobs.task_queue import enqueue
from ..services import SOAPGenerationFailedError, TransientSOAPGenerationError
from ..services.note_generation_lease import NoteGenerationLeasedError, NoteGenerationSettledError
from ..services.session_audio_failure import session_audio_failure_extra
from ..services.session_generation_worker import UnknownTenantError, run_soap_generation_job
from ..services.session_service import SessionNotFoundError
from ..settings import get_settings
from ..utcnow import utc_now

if TYPE_CHECKING:
    from fastapi import Request

    from ..models import Patient, TherapySession
    from ..models.note import Note
    from ..services import SessionService

logger = logging.getLogger(__name__)

GENERATE_SOAP_PATH = "/api/internal/jobs/generate-soap"

#: Checks queued after a final attempt finds the session held. Each runs once
#: the hold has run out; past this many, the session is reported, not checked.
MAX_HOLD_RECHECKS = 2

#: Seconds past the hold's end the check is delivered, so it finds it expired.
_RECHECK_MARGIN_SECONDS = 5


class GenerateSoapJob(BaseModel):
    """Cloud Tasks payload for off-request SOAP generation.

    Opaque identifiers only — deliberately no tenant schema name (it can
    identify a tenant) and no transcript/PHI. The worker re-resolves the schema
    from ``user_id`` server-side. ``recheck`` counts the checks queued after a
    final attempt found the session held (0 for the job's own task).
    """

    session_id: str
    user_id: str
    recheck: int = 0


def soap_retry_count(request: Request) -> int:
    """The Cloud Tasks ``X-CloudTasks-TaskRetryCount`` (0 on the first attempt)."""
    raw = request.headers.get("X-CloudTasks-TaskRetryCount")
    try:
        return int(raw) if raw is not None else 0
    except ValueError:
        return 0


def is_final_soap_attempt(request: Request) -> bool:
    """Whether this is the last Cloud Tasks delivery for a SOAP job.

    Compared against ``soap_generation_max_attempts`` so the worker can fail the
    session permanently only once the queue has exhausted its retries — before
    that, a transient failure returns 5xx and the queue retries with backoff.
    """
    return soap_retry_count(request) >= get_settings().soap_generation_max_attempts - 1


Drafted = tuple["TherapySession", "Patient", "Note"]


def deliver_generate_soap(
    payload: GenerateSoapJob, http_request: Request, session_service: SessionService
) -> Drafted | dict[str, str]:
    """Run one delivery: the drafted ``(session, patient, note)``, or the answer.

    Raises ``HTTPException(503)`` where the queue should deliver again.
    """
    started = time.monotonic()
    outcome = "error"
    try:
        drafted = run_soap_generation_job(
            session_id=payload.session_id,
            user_id=payload.user_id,
            session_service=session_service,
            transient_is_terminal=is_final_soap_attempt(http_request),
        )
    except UnknownTenantError:
        outcome = "unknown_tenant"
        logger.warning(
            "generate-soap job: no active tenant for session %s — dropping (non-retryable)",
            payload.session_id,
        )
        return {"status": "unknown_tenant"}
    except SessionNotFoundError:
        outcome = "not_found"
        logger.warning(
            "generate-soap job: session %s not found — dropping (non-retryable)",
            payload.session_id,
        )
        return {"status": "not_found"}
    except NoteGenerationSettledError as settled:
        # An earlier attempt drafted or failed this note: nothing to do, and
        # no note was generated here, so nothing to audit.
        outcome = "skipped_done"
        return {"status": f"already_{settled.status}"}
    except NoteGenerationLeasedError as leased:
        if not is_final_soap_attempt(http_request):
            outcome = "skipped_leased"
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Another attempt is drafting this note; checking back later.",
            ) from leased
        outcome = _after_final_hold(payload, leased)
        return {"status": outcome}
    except TransientSOAPGenerationError as exc:
        # Retryable provider failure (e.g. 429), not the final attempt. The
        # session is left in its pre-generation status; answer 5xx so Cloud
        # Tasks retries this same job with backoff.
        outcome = "transient"
        logger.warning(
            "generate-soap job: transient failure for session %s — retrying via queue",
            payload.session_id,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Note generation temporarily unavailable; retrying.",
        ) from exc
    except SOAPGenerationFailedError:
        # Session already marked FAILED + committed inside the service. Don't
        # 5xx — a deterministic generation failure must not loop the queue.
        outcome = "failed"
        logger.error(
            "generate-soap job: note generation failed for session %s",
            payload.session_id,
            extra=session_audio_failure_extra("note", payload.user_id),
        )
        return {"status": "failed"}
    else:
        outcome = "drafted"
        return drafted
    finally:
        logger.info(
            "generate-soap attempt: session=%s retry=%d recheck=%d outcome=%s duration_s=%.1f",
            payload.session_id,
            soap_retry_count(http_request),
            payload.recheck,
            outcome,
            time.monotonic() - started,
        )


def _after_final_hold(payload: GenerateSoapJob, leased: NoteGenerationLeasedError) -> str:
    """The queue's last delivery found the session held: check again once it ends.

    Answered ``200``: the queue drops the task after this delivery either way.
    """
    recheck = payload.recheck + 1
    if recheck > MAX_HOLD_RECHECKS:
        logger.error(
            "generate-soap job: session %s still held after %d checks — not checking again",
            payload.session_id,
            payload.recheck,
            extra=session_audio_failure_extra("note", payload.user_id),
        )
        return "held_unchecked"
    delay = int((leased.held_until - utc_now()).total_seconds()) + _RECHECK_MARGIN_SECONDS
    try:
        enqueue(
            get_settings().soap_generation_task_queue,
            GENERATE_SOAP_PATH,
            {"session_id": payload.session_id, "user_id": payload.user_id, "recheck": recheck},
            dedup_key=f"{payload.session_id}-recheck-{recheck}",
            delay_seconds=max(delay, _RECHECK_MARGIN_SECONDS),
            dispatch_deadline_seconds=get_settings().soap_generation_dispatch_deadline_seconds,
        )
    except AlreadyExists:
        pass  # this check is already queued
    except Exception:
        logger.exception(
            "generate-soap job: could not queue the check for held session %s",
            payload.session_id,
            extra=session_audio_failure_extra("note", payload.user_id),
        )
        return "held_unchecked"
    logger.warning(
        "generate-soap job: final attempt found session %s held — check %d queued in %d s",
        payload.session_id,
        recheck,
        max(delay, _RECHECK_MARGIN_SECONDS),
    )
    return "recheck_queued"
