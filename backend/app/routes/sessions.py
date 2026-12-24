# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""
Session API routes.

Thin HTTP handlers that delegate business logic to SessionService.
"""

import contextvars
import logging
import time
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from anyio import fail_after, to_thread
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from google.api_core.exceptions import AlreadyExists
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from ..api_errors import (
    BadRequestError,
    ConflictError,
    NotFoundError,
    ServerError,
    ServiceUnavailableError,
    UnprocessableEntityError,
)
from ..auth.service import (
    TenantContext,
    get_tenant_context,
    require_cloud_tasks_invoker,
)
from ..chart_proposals.dependencies import get_chart_proposal_step
from ..chart_proposals.models import Drafted
from ..chart_proposals.step import ChartProposalStep, proposes_chart_updates
from ..db import release_db_connection
from ..db.tenant_session import tenant_db_session
from ..jobs.task_queue import enqueue
from ..models import (
    AuditAction,
    FinalizeSessionRequest,
    NoteResponse,
    PatientDocument,
    PatientSummary,
    ScheduleSessionRequest,
    SessionListResponse,
    SessionResponse,
    SessionStatus,
    TodaySessionListResponse,
    TodaySessionResponse,
    UpdateSessionMetadataRequest,
    UpdateSessionRatingRequest,
    UpdateSessionStatusRequest,
    UploadSessionRequest,
    UploadTranscriptToSessionRequest,
    User,
)
from ..models.note import Note
from ..models.session import SessionListItem, TherapySession
from ..notes import (
    NoteTypeAuthorizer,
    NoteTypeDefinition,
    NoteTypeRegistry,
    get_note_type_authorizer,
)
from ..notes.chart_context import ChartContext
from ..people_term_lookup import worker_people_term_lookup
from ..permissions.practice_roles import require_clinician
from ..rate_limit import get_audio_upload_limiter
from ..repositories import (
    NotesRepository,
    PatientRepository,
    TherapySessionRepository,
    UserRepository,
    get_appointment_repository,
    get_user_repository,
)
from ..repositories import (
    get_chart_history_repository as _history_repo_factory,
)
from ..repositories import (
    get_chart_proposal_repository as _proposal_repo_factory,
)
from ..repositories import (
    get_medication_repository as _medication_repo_factory,
)
from ..repositories import (
    get_notes_repository as _notes_repo_factory,
)
from ..repositories import (
    get_patient_problem_repository as _problem_repo_factory,
)
from ..repositories import (
    get_patient_repository as _patient_repo_factory,
)
from ..repositories import (
    get_session_repository as _session_repo_factory,
)
from ..scheduling_engine.repositories.appointment import AppointmentRepository
from ..services import (
    AuditService,
    InvalidSessionStatusError,
    InvalidStatusTransitionError,
    NoteGenerationService,
    NoteService,
    PatientNotFoundError,
    SessionAlreadyInStatusError,
    SessionInTerminalStatusError,
    SessionNotFoundError,
    SessionService,
    SOAPGenerationFailedError,
    TransientSOAPGenerationError,
    get_audit_service,
)
from ..services.audio_retention import AudioOnSigning
from ..services.declined_recording import DECLINED_MESSAGE, ConsentRepo, discard_if_declined
from ..services.document_ai_ocr import DocumentAiOcrClient, get_document_ocr_client
from ..services.file_storage import FileTooLargeError, UploadTarget
from ..services.http_structured_llm_gateway import HttpStructuredLLMGateway
from ..services.note_import_service import (
    MAX_IMPORT_DOC_BYTES,
    DocumentReadTimeoutError,
    DocumentTextExtractionError,
    NoteImportService,
    UnsupportedDocumentTypeError,
    document_mime_type,
    read_document_text,
)
from ..services.patient_documents_service import PatientDocumentsService
from ..services.recording_consent import RecordingConsentGate, get_recording_consent_gate
from ..services.session_audio_failure import (
    UPLOAD_STARTS_BEFORE_ALERT,
    session_audio_failure_extra,
)
from ..services.session_generation_worker import (
    UnknownTenantError,
    resolve_tenant_schema_for_user,
    run_soap_generation_job,
)
from ..services.session_service import (
    DEFAULT_NOTE_TYPE,
    NoteGenerationLeasedError,
    NoteGenerationSettledError,
)
from ..services.transcription_queue_service import (
    MockTranscriptionQueueService,
    TranscriptionQueueService,
)
from ..settings import get_settings
from ..undo_window import UNDO_WINDOW_DAYS, IncludeDeletedMode
from ..uploads import read_bounded
from ..utcnow import utc_now
from ._deps import require_session_note_write
from .notes import get_audio_on_signing, get_note_generation_service, get_registry
from .patient_documents import get_patient_documents_service

# Optional subscription extension point. When a billing overlay is
# installed it registers ``app.routes.subscription``; otherwise the
# import fails and the gate becomes a no-op. Each hook is called as
# ``hook(email, settings, *, user_id)``: the account's address and
# settings positionally, and the account id as a keyword so an
# implementation need not look the account up again by address.
try:
    from ..routes.subscription import (  # type: ignore[import-not-found]  # subscription routes exist only in the SaaS overlay; absent here
        TrialLimitReachedError,
        check_and_count_trial_session,
    )
except ImportError:  # pragma: no cover -- no subscription overlay installed
    TrialLimitReachedError = None  # type: ignore[assignment,misc]  # subscription routes exist only in the SaaS overlay; absent here
    check_and_count_trial_session = None  # type: ignore[assignment]  # subscription routes exist only in the SaaS overlay; absent here

# Imported in its OWN try-block, not folded into the one above: a
# ``from ... import a, b`` fails wholesale when any single name is missing,
# so bundling this newer hook with the older ones would silently disable
# the trial gate on a deployment whose overlay predates the recording
# policy. Each block degrades independently.
try:
    from ..routes.subscription import (  # type: ignore[import-not-found]  # subscription routes exist only in the SaaS overlay; absent here
        RecordingNotEnabledError,
        check_recording_allowed,
    )
except ImportError:  # pragma: no cover -- overlay absent or predates the hook
    RecordingNotEnabledError = None  # type: ignore[assignment,misc]  # subscription routes exist only in the SaaS overlay; absent here
    check_recording_allowed = None  # type: ignore[assignment]  # subscription routes exist only in the SaaS overlay; absent here


def _gate_recording(user: User) -> None:
    """Refuse audio uploads when the deployment's recording policy says no.

    No-op when no policy hook is installed — recording stays available on
    a plain deployment. Only the AUDIO path consults this; transcript
    uploads and pasted notes are never policy-gated. The hook is called
    as ``check_recording_allowed(email, settings, *, user_id)``.
    """
    if check_recording_allowed is None:
        return
    settings = get_settings()
    try:
        check_recording_allowed(user.email, settings, user_id=user.id)
    except Exception as exc:
        if RecordingNotEnabledError is None or not isinstance(exc, RecordingNotEnabledError):
            raise
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": {
                    "code": "RECORDING_NOT_ENABLED",
                    "message": "Session recording is not enabled for this practice.",
                    "details": {},
                }
            },
        ) from exc


def _gate_trial_session(user: User) -> None:
    """Increment the trial-session counter and 402 if exhausted.

    No-op when no subscription overlay is installed. Wrapping the call
    in a helper keeps the per-route callsites a single line each. The
    hook is called as
    ``check_and_count_trial_session(email, settings, *, user_id)``.
    """
    if check_and_count_trial_session is None:
        return
    settings = get_settings()
    try:
        check_and_count_trial_session(user.email, settings, user_id=user.id)
    except Exception as exc:
        if TrialLimitReachedError is None or not isinstance(exc, TrialLimitReachedError):
            raise
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={
                "error": {
                    "code": "TRIAL_LIMIT_REACHED",
                    "message": "Trial session limit reached. Upgrade to continue.",
                    "details": {
                        "trial_sessions_used": exc.used,
                        "trial_sessions_limit": exc.limit,
                    },
                }
            },
        ) from exc


logger = logging.getLogger(__name__)

# Background transcription tasks — prevent garbage collection

router = APIRouter(tags=["sessions"])


def get_patient_repository(
    _ctx: TenantContext = Depends(get_tenant_context),
) -> PatientRepository:
    """Get patient repository scoped to the tenant's database."""
    return _patient_repo_factory()


def get_session_repository(
    _ctx: TenantContext = Depends(get_tenant_context),
) -> TherapySessionRepository:
    """Get session repository scoped to the tenant's database."""
    return _session_repo_factory()


def get_notes_repository(
    _ctx: TenantContext = Depends(get_tenant_context),
) -> NotesRepository:
    """Get notes repository scoped to the tenant's database."""
    return _notes_repo_factory()


def get_note_import_service() -> NoteImportService:
    """Get the imported-note parse service instance.

    Under the end-to-end stack the parse goes to its stand-in; the setting
    refuses to load outside development.
    """
    base_url = get_settings().note_generation_base_url
    if base_url:
        return NoteImportService(llm_gateway=HttpStructuredLLMGateway(base_url))
    return NoteImportService()


def get_note_service(
    notes_repo: NotesRepository = Depends(get_notes_repository),
) -> NoteService:
    """Get note service instance."""
    return NoteService(notes_repo)


def get_session_service(
    session_repo: TherapySessionRepository = Depends(get_session_repository),
    patient_repo: PatientRepository = Depends(get_patient_repository),
    note_generation_service: NoteGenerationService = Depends(get_note_generation_service),
    note_service: NoteService = Depends(get_note_service),
) -> SessionService:
    """Get session service instance with all dependencies."""
    return SessionService(
        session_repo,
        patient_repo,
        note_generation_service,
        note_service,
    )


def get_worker_session_service(
    note_generation_service: NoteGenerationService = Depends(get_note_generation_service),
) -> SessionService:
    """SessionService for the off-request Cloud Tasks worker.

    Built from the raw repository factories — NOT the ``get_tenant_context``-
    scoped wrappers ``get_session_service`` uses. The worker authenticates as
    the Cloud-Tasks service account and arms its own tenant scope
    (``set_tenant_schema`` + RLS) inside ``run_soap_generation_job``, so it must
    not depend on ``get_tenant_context`` — that requires a Firebase user
    session and would 401 the service-account OIDC token before the handler
    runs. ``note_generation_service`` stays injected so tests can substitute a
    deterministic mock.
    """
    people = worker_people_term_lookup()
    return SessionService(
        _session_repo_factory(),
        _patient_repo_factory(),
        note_generation_service,
        NoteService(_notes_repo_factory()),
        _problem_repo_factory(),
        _medication_repo_factory(),
        _history_repo_factory(),
        ChartProposalStep(
            _proposal_repo_factory(), _history_repo_factory(), _medication_repo_factory(), people
        ),
        people,
    )


def _embed_note(note: Note | None) -> NoteResponse | None:
    return NoteResponse.from_note(note) if note is not None else None


@router.post("/api/patients/{patient_id}/sessions/upload", status_code=status.HTTP_202_ACCEPTED)
def upload_session(
    patient_id: str,
    http_request: Request,
    request: UploadSessionRequest,
    background: BackgroundTasks,
    user: User = Depends(require_clinician),
    session_service: SessionService = Depends(get_session_service),
    note_generation_service: NoteGenerationService = Depends(get_note_generation_service),
    audit: AuditService = Depends(get_audit_service),
    authorizer: NoteTypeAuthorizer = Depends(get_note_type_authorizer),
) -> SessionResponse:
    """
    Upload a transcript and start note generation asynchronously.

    Persists the session in ``processing`` and returns ``202`` immediately;
    the multi-second LLM generation runs on a Cloud Tasks worker
    (``/api/internal/jobs/generate-soap``) so it never holds the request
    thread (THERAPY-jonc). Poll ``GET /api/sessions/{id}`` for ``status`` —
    ``pending_review`` when the note is ready, ``failed`` if generation failed.
    The returned ``note`` is ``null`` until then.

    - **patient_id**: Patient ID for this session
    - **session_date**: ISO 8601 datetime of session
    - **transcript**: Transcript data (format and content)
    - **note_type**: Note type to draft (SOAP when omitted)
    """
    # Same gate as /api/sessions/schedule: an explicitly requested type must
    # be allowed; falling back to the default always is.
    if request.note_type is not None and not authorizer.is_allowed(user, request.note_type):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Note type {request.note_type!r} not allowed for this subscription",
        )
    _gate_trial_session(user)
    try:
        session, patient = session_service.create_session_for_generation(
            patient_id, user.id, request
        )
    except PatientNotFoundError as e:
        raise NotFoundError("Patient not found", {"patient_id": patient_id}) from e

    settings = get_settings()
    enqueue(
        settings.soap_generation_task_queue,
        "/api/internal/jobs/generate-soap",
        {"session_id": session.id, "user_id": user.id},
        dedup_key=session.id,
        dispatch_deadline_seconds=settings.soap_generation_dispatch_deadline_seconds,
    )
    # The end-to-end stack has no task queue (``enqueue`` only logs in
    # development), so where its drafting stand-in is configured the job runs
    # here, after the response, the way the worker would run it.
    if settings.note_generation_base_url:
        background.add_task(
            _draft_in_process,
            GenerateSoapJob(session_id=session.id, user_id=user.id),
            http_request,
            note_generation_service,
        )

    audit.log_session_action(AuditAction.SESSION_CREATED, user, http_request, session, patient)

    return SessionResponse.from_session(session, patient.display_name, _embed_note(None))


class GenerateSoapJob(BaseModel):
    """Cloud Tasks payload for off-request SOAP generation.

    Opaque identifiers only — deliberately no tenant schema name (it can
    identify a tenant) and no transcript/PHI. The worker re-resolves the schema
    from ``user_id`` server-side.
    """

    session_id: str
    user_id: str


def _soap_retry_count(request: Request) -> int:
    """The Cloud Tasks ``X-CloudTasks-TaskRetryCount`` (0 on the first attempt)."""
    raw = request.headers.get("X-CloudTasks-TaskRetryCount")
    try:
        return int(raw) if raw is not None else 0
    except ValueError:
        return 0


def _is_final_soap_attempt(request: Request) -> bool:
    """Whether this is the last Cloud Tasks delivery for a SOAP job.

    Compared against ``soap_generation_max_attempts`` so the worker can fail the
    session permanently only once the queue has exhausted its retries — before
    that, a transient failure returns 5xx and the queue retries with backoff.
    """
    return _soap_retry_count(request) >= get_settings().soap_generation_max_attempts - 1


@router.post("/api/internal/jobs/generate-soap", status_code=status.HTTP_200_OK)
def generate_soap_job(
    payload: GenerateSoapJob,
    http_request: Request,
    _invoker: None = Depends(require_cloud_tasks_invoker),
    session_service: SessionService = Depends(get_worker_session_service),
    user_repo: UserRepository = Depends(get_user_repository),
    audit: AuditService = Depends(get_audit_service),
) -> dict[str, str]:
    """Worker: generate the SOAP note for a ``PROCESSING`` session.

    Invoked only by Cloud Tasks (service-account OIDC, enforced by
    ``require_cloud_tasks_invoker``). Scopes itself to the job's tenant and runs
    the LLM off the upload request thread.

    The SOAP note — clinical PHI — is created here, not at upload, so this is
    where its creation is audited (``SESSION_NOTE_GENERATED``), once the tenant
    schema is in scope. The actor is the owning clinician; the request context
    is the Cloud Tasks delivery (system-initiated), which is recorded honestly.

    Answers ``200`` once the job is accounted for — a success, the non-retryable
    outcomes (unknown tenant, vanished session), and a recorded *deterministic*
    generation failure (the session is durably marked ``failed``). A ``200`` tells
    Cloud Tasks the job is done. A *transient* failure (e.g. an LLM 429) instead
    returns ``503`` so the queue retries with backoff, until the final attempt —
    at which point it is recorded as ``failed`` and answered ``200``.

    A delivery for a session an earlier attempt already settled answers ``200``
    with no model call and no audit row. One while another attempt is drafting
    answers ``503``, even on the final attempt: that attempt settles the session
    on its own record. Each attempt logs one line of ids, outcome and duration.
    """
    started = time.monotonic()
    outcome = "error"
    try:
        session, patient, note = run_soap_generation_job(
            session_id=payload.session_id,
            user_id=payload.user_id,
            session_service=session_service,
            transient_is_terminal=_is_final_soap_attempt(http_request),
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
    except NoteGenerationLeasedError as exc:
        outcome = "skipped_leased"
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Another attempt is drafting this note; checking back later.",
        ) from exc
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
    finally:
        logger.info(
            "generate-soap attempt: session=%s retry=%d outcome=%s duration_s=%.1f",
            payload.session_id,
            _soap_retry_count(http_request),
            outcome,
            time.monotonic() - started,
        )

    # Audit the PHI write at its creation point, in the tenant now in scope.
    owner = user_repo.get(payload.user_id)
    if owner is not None:
        audit.log_note_action(
            AuditAction.SESSION_NOTE_GENERATED,
            owner,
            http_request,
            note_id=note.id,
            patient_id=patient.id,
            session_id=session.id,
        )
    else:
        logger.warning(
            "generate-soap job: owner %s not found for audit on session %s",
            payload.user_id,
            session.id,
        )
    return {"status": "ok"}


def _draft_in_process(
    payload: GenerateSoapJob,
    http_request: Request,
    note_generation_service: NoteGenerationService,
) -> None:
    """Run the generate-soap job in this process, where no queue delivers it.

    Runs in an empty context: the upload's request-scoped database session is
    still being torn down by the middleware on another thread, and the job must
    open a session of its own rather than commit or release that one.
    """
    contextvars.Context().run(_run_draft_job, payload, http_request, note_generation_service)


def _run_draft_job(
    payload: GenerateSoapJob,
    http_request: Request,
    note_generation_service: NoteGenerationService,
) -> None:
    schema = resolve_tenant_schema_for_user(payload.user_id)
    if schema is None:
        logger.warning("in-process draft: no active tenant for session %s", payload.session_id)
        return
    with tenant_db_session(schema, payload.user_id):
        generate_soap_job(
            payload,
            http_request,
            None,
            get_worker_session_service(note_generation_service),
            get_user_repository(),
            get_audit_service(),
        )


# Generous guardrail for an uploaded note document. A single SOAP note is
# tiny; this only guards against accidental large uploads.
_MAX_IMPORT_DOC_BYTES = MAX_IMPORT_DOC_BYTES

# A normal parse takes about ten seconds. This leaves room for the truncation
# retry and a slow model, and stops well short of the model client's own 180 s
# timeout, so a stalled call comes back as "try again" rather than a 500.
IMPORT_PARSE_TIMEOUT_SECONDS = 90.0

# The chart-proposal call on an imported document is smaller than the parse.
# Running out of time records the note as not checked; the import still lands.
IMPORT_PROPOSALS_TIMEOUT_SECONDS = 60.0


async def _propose_from_document(
    step: ChartProposalStep,
    generator: NoteGenerationService,
    definition: NoteTypeDefinition,
    chart: ChartContext | None,
    text: str,
) -> Drafted | None:
    """The chart updates an imported document proposes, off the event loop. Never raises."""
    if chart is None:
        return None
    ask = partial(step.draft_from_document, generator, definition, chart, text)
    try:
        with fail_after(IMPORT_PROPOSALS_TIMEOUT_SECONDS):
            return await to_thread.run_sync(ask, abandon_on_cancel=True)
    except TimeoutError as exc:
        logger.warning("Imported-note chart proposals timed out; the note is not checked")
        return Drafted([], error_class=type(exc).__name__)


async def _store_original(
    documents: PatientDocumentsService,
    patient_id: str,
    user: User,
    file: UploadFile,
    data: bytes,
    text: str,
) -> PatientDocument | None:
    """Write the uploaded file to the client's documents, off the event loop.

    Runs before anything is written to the database, so a storage failure
    refuses the import whole: no session, no note, no document row. A
    deployment with no document storage keeps importing, without the file.
    """
    if not documents.configured:
        logger.warning("Imported note's file not kept: document storage is not configured")
        return None
    store = partial(
        documents.store_imported_file,
        patient_id=patient_id,
        user_id=user.id,
        filename=file.filename or "imported-note",
        mime_type=document_mime_type(file.content_type, file.filename),
        data=data,
        extracted_text=text,
    )
    try:
        return await to_thread.run_sync(store)
    except Exception as exc:
        logger.exception("Storing an imported note's file failed")
        raise ServiceUnavailableError(
            "We couldn't save a copy of this file. Try again in a moment.",
            code="IMPORT_FILE_NOT_STORED",
        ) from exc


def _record_original(
    documents: PatientDocumentsService, original: PatientDocument | None
) -> str | None:
    """Add the kept file's row in the import's own transaction; its id, to link.

    Before the session, which references it.
    """
    return documents.record_imported_file(original).id if original is not None else None


def _audit_original(
    original: PatientDocument | None, user: User, request: Request, audit: AuditService
) -> None:
    """Audited as a clinician's own upload to the client's documents is."""
    if original is None:
        return
    for action in (
        AuditAction.PATIENT_DOCUMENT_UPLOAD_INITIATED,
        AuditAction.PATIENT_DOCUMENT_UPLOADED,
    ):
        audit.log_patient_document_action(
            action,
            user,
            request,
            document_id=original.id,
            patient_id=original.patient_id,
            mime_type=original.mime_type,
            size_bytes=original.size_bytes,
            category=original.category.value,
        )


def _resolve_import_session_date(override: str | None, extracted: datetime | None) -> datetime:
    """Pick the session date for an import: caller override > document > now.

    Falls back to upload time (as a naive datetime, matching the date the
    transcript-upload path stores from a ``datetime-local`` input) so the
    import still succeeds when no date is found; the clinician can correct
    it on the session's page.
    """
    if override:
        try:
            return datetime.fromisoformat(override)
        except ValueError as exc:
            raise BadRequestError(
                "Invalid session_date; expected ISO 8601.",
                {"session_date": override},
                code="INVALID_SESSION_DATE",
            ) from exc
    if extracted is not None:
        return extracted
    logger.warning("Imported note had no detectable session date; defaulting to now")
    return utc_now().replace(tzinfo=None)


def _importable_note_type(
    note_type: str, registry: NoteTypeRegistry, authorizer: NoteTypeAuthorizer, user: User
) -> NoteTypeDefinition:
    """The definition a document is imported into, or the reason it can't be.

    The same set a clinician can start a visit note from: a built-in or one of
    the practice's active types, of session context, and not a hand-written
    restricted type (an import is a model reading the document).
    """
    if not registry.has(note_type):
        raise BadRequestError(
            "That note type isn't available.",
            {"note_type": note_type},
            code="UNKNOWN_NOTE_TYPE",
        )
    definition = registry.get(note_type)
    if definition.context != "session" or definition.restricted:
        raise BadRequestError(
            f"{definition.label} notes can't be imported.",
            {"note_type": note_type},
            code="NOTE_TYPE_NOT_IMPORTABLE",
        )
    if not authorizer.is_allowed(user, note_type):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Note type {note_type!r} not allowed for this subscription",
        )
    return definition


@router.post(
    "/api/patients/{patient_id}/sessions/import",
    status_code=status.HTTP_201_CREATED,
)
async def import_session(
    patient_id: str,
    file: UploadFile,
    http_request: Request,
    session_date: str | None = Form(default=None),
    note_type: str = Form(default=DEFAULT_NOTE_TYPE),
    _ctx: TenantContext = Depends(get_tenant_context),
    user: User = Depends(require_clinician),
    session_service: SessionService = Depends(get_session_service),
    note_import_service: NoteImportService = Depends(get_note_import_service),
    ocr: DocumentAiOcrClient = Depends(get_document_ocr_client),
    registry: NoteTypeRegistry = Depends(get_registry),
    authorizer: NoteTypeAuthorizer = Depends(get_note_type_authorizer),
    generator: NoteGenerationService = Depends(get_note_generation_service),
    proposal_step: ChartProposalStep = Depends(get_chart_proposal_step),
    documents: PatientDocumentsService = Depends(get_patient_documents_service),
    audit: AuditService = Depends(get_audit_service),
) -> SessionResponse:
    """Import an existing note (PDF, Word or TXT) as a reference copy.

    Extracts the document's text, parses it into the fields of ``note_type``
    (SOAP unless named) plus the date the session took place, the values it
    states for the type's declared inputs and who signed it, and creates an
    ``imported`` session dated from the document — or from ``session_date``
    when the caller overrides it. The original text is kept as the session
    transcript so it can be read beside the parsed note, and the file itself
    is kept in the client's documents and linked from the session. The note is
    never signed here: the visit was documented and signed where it happened.
    One file per request; the client uploads several in parallel for a bulk
    chart import.

    A type that proposes chart updates proposes them here, from the
    document, as a drafted note does from its transcript: each cites the
    paragraphs that state it, and they are decided on the session's page.
    """
    definition = _importable_note_type(note_type, registry, authorizer, user)
    _gate_trial_session(user)
    chart = None
    if proposes_chart_updates(definition):
        charted = session_service.patient_repo.get(patient_id, user.id)
        if charted is None:
            raise NotFoundError("Patient not found", {"patient_id": patient_id})
        chart = proposal_step.chart(charted, user.id)

    data = await read_bounded(
        file,
        _MAX_IMPORT_DOC_BYTES,
        too_large=HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File too large. Max {_MAX_IMPORT_DOC_BYTES // (1024 * 1024)} MB.",
        ),
    )

    # Release the request-scoped DB connection before reading the document
    # (OCR of a scan) and the multi-second LLM parse. The middleware opens a
    # transaction (SET search_path) at request entry; holding that pooled
    # connection idle across the Gemini call is what let Cloud SQL reap it
    # mid-request, surfacing as a 500 on the first query inside
    # import_session. Tenant scoping re-arms on the next checkout -- same seam
    # pattern as upload_session (THERAPY-da7t).
    release_db_connection()

    try:
        text = await read_document_text(
            data, content_type=file.content_type, filename=file.filename, ocr=ocr
        )
    except UnsupportedDocumentTypeError as exc:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=str(exc)
        ) from exc
    except DocumentTextExtractionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except DocumentReadTimeoutError as exc:
        raise ServiceUnavailableError(str(exc), code="DOCUMENT_READ_TIMEOUT") from exc

    # The parse is a blocking model call; run on the event loop it froze every
    # other request on the instance until it returned. The worker thread carries
    # this request's context. On timeout the thread is abandoned -- it ends at
    # the model client's own timeout -- and the caller gets a retryable 503.
    try:
        with fail_after(IMPORT_PARSE_TIMEOUT_SECONDS):
            parsed = await to_thread.run_sync(
                note_import_service.parse_note, text, definition, abandon_on_cancel=True
            )
    except TimeoutError as exc:
        logger.warning("Imported-note parse timed out after %.0fs", IMPORT_PARSE_TIMEOUT_SECONDS)
        raise ServiceUnavailableError(
            "Reading this note is taking longer than usual. Try again in a moment.",
            code="IMPORT_PARSE_TIMEOUT",
        ) from exc
    except ValueError as exc:
        logger.exception("Imported-note parse failed")
        raise ServerError("Could not read the note from this document.") from exc

    drafted = await _propose_from_document(proposal_step, generator, definition, chart, text)
    resolved_date = _resolve_import_session_date(session_date, parsed.session_datetime())

    if session_service.patient_repo.get(patient_id, user.id) is None:
        raise NotFoundError("Patient not found", {"patient_id": patient_id})
    original = await _store_original(documents, patient_id, user, file, data, text)

    try:
        session, patient, note = session_service.import_session(
            patient_id,
            user.id,
            session_date=resolved_date,
            source_text=text,
            note_content=parsed.content,
            note_type=definition.key,
            note_type_version=definition.version,
            note_inputs=parsed.note_inputs,
            source_signer=parsed.signed_by,
            source_document_id=_record_original(documents, original),
        )
    except PatientNotFoundError as exc:
        raise NotFoundError("Patient not found", {"patient_id": patient_id}) from exc
    if chart is not None:
        proposal_step.store(note, definition, chart, drafted, parsed.content)

    _audit_original(original, user, http_request, audit)
    audit.log_session_action(AuditAction.SESSION_CREATED, user, http_request, session, patient)

    return SessionResponse.from_session(session, patient.display_name, _embed_note(note))


@router.get("/api/sessions")
def list_sessions(
    request: Request,
    page: int = Query(1, ge=1, description="Page number (1-indexed)"),
    page_size: int = Query(20, ge=1, le=100, description="Items per page"),
    patient_id: str | None = Query(None, description="Only this patient's sessions"),
    include_deleted: IncludeDeletedMode | None = Query(
        None,
        description=(
            "If 'recent', return sessions soft-deleted on their own within the "
            "30-day undo window instead of live sessions. Default lists only live sessions."
        ),
    ),
    user: User = Depends(require_clinician),
    session_repo: TherapySessionRepository = Depends(get_session_repository),
    patient_repo: PatientRepository = Depends(get_patient_repository),
    notes_repo: NotesRepository = Depends(get_notes_repository),
    audit: AuditService = Depends(get_audit_service),
) -> SessionListResponse:
    """
    List sessions for the current user with pagination.

    - **page**: Page number (default 1)
    - **page_size**: Items per page (default 20, max 100)
    - **patient_id**: Narrow the listing to one patient
    - **include_deleted**: ``recent`` switches to the 30-day soft-delete
      undo window (PABLO-ocvu). Default lists only live sessions.

    Returns sessions sorted by session_date descending (newest first).
    """
    if include_deleted is IncludeDeletedMode.RECENT:
        # Recently-deleted slice: pagination intentionally does not apply,
        # for the same reason as the patient listing — the window is
        # bounded by 30 days of soft-deletes per user, and the hard-purge
        # cron (THERAPY-cgy) caps the upper bound. Notes are not embedded:
        # the note was tombstoned with the session and comes back with it.
        deleted_pairs = session_repo.list_recently_deleted(
            user.id, patient_id=patient_id, window_days=UNDO_WINDOW_DAYS
        )
        deleted_patients = patient_repo.get_multiple(
            list({s.patient_id for s, _stamp in deleted_pairs}), user.id
        )
        responses = []
        with audit.batched():
            for s, stamp in deleted_pairs:
                patient = deleted_patients.get(s.patient_id)
                responses.append(
                    SessionListItem.from_session(
                        s,
                        patient.display_name if patient else "Unknown",
                        deleted_at=stamp,
                        restore_deadline=stamp + timedelta(days=UNDO_WINDOW_DAYS),
                    )
                )
                audit.log_session_action(AuditAction.SESSION_VIEWED, user, request, s, patient)
        return SessionListResponse(
            data=responses,
            total=len(responses),
            page=1,
            page_size=len(responses),
        )

    sessions, total = session_repo.list_by_user(
        user.id, page=page, page_size=page_size, patient_id=patient_id
    )

    patient_ids = list({s.patient_id for s in sessions})
    patients = patient_repo.get_multiple(patient_ids, user.id)
    notes = notes_repo.get_by_session_ids([s.id for s in sessions], user.id)

    session_responses = []
    for s in sessions:
        patient = patients.get(s.patient_id)
        patient_name = patient.display_name if patient else "Unknown"
        session_responses.append(SessionListItem.from_session(s, patient_name, notes.get(s.id)))
    # Rows carry no note or transcript (SessionListItem), but each still names
    # a client and a visit: one session_viewed per session, coalesced, in one
    # batch.
    with audit.batched():
        for s in sessions:
            audit.log_session_action(
                AuditAction.SESSION_VIEWED, user, request, s, patients.get(s.patient_id)
            )

    return SessionListResponse(
        data=session_responses,
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/api/sessions/today")
def get_today_sessions(
    request: Request,
    timezone: str = Query("UTC", description="IANA timezone (e.g. America/New_York)"),
    user: User = Depends(require_clinician),
    session_repo: TherapySessionRepository = Depends(get_session_repository),
    patient_repo: PatientRepository = Depends(get_patient_repository),
    audit: AuditService = Depends(get_audit_service),
) -> TodaySessionListResponse:
    """Fetch today's sessions for the authenticated therapist."""
    try:
        sessions = session_repo.list_today_by_user(user.id, timezone)
    except KeyError:
        raise BadRequestError(f"Invalid timezone: {timezone}", {"field": "timezone"}) from None

    # Batch-fetch patients to avoid N+1
    patient_ids = list({s.patient_id for s in sessions})
    patients = patient_repo.get_multiple(patient_ids, user.id)

    data = []
    for s in sessions:
        patient = patients.get(s.patient_id)
        patient_summary = PatientSummary(
            id=patient.id if patient else s.patient_id,
            first_name=patient.first_name if patient else "Unknown",
            last_name=patient.last_name if patient else "",
        )
        data.append(
            TodaySessionResponse(
                id=s.id,
                patient_id=s.patient_id,
                patient=patient_summary,
                status=SessionStatus(s.status),
                scheduled_at=s.scheduled_at,
                duration_minutes=s.duration_minutes or 50,
                video_link=s.video_link,
                video_platform=s.video_platform,
                session_type=s.session_type or "individual",
                source=s.source or "companion",
                notes=s.notes,
                started_at=s.started_at,
                ended_at=s.ended_at,
                created_at=s.created_at,
                updated_at=s.updated_at,
            )
        )
    # Names and free-text session notes for every session today.
    audit.log_session_list(user, request, "today_sessions", sessions)

    return TodaySessionListResponse(data=data, total=len(data))


@router.get("/api/sessions/{session_id}")
def get_session(
    session_id: str,
    request: Request,
    user: User = Depends(require_clinician),
    session_repo: TherapySessionRepository = Depends(get_session_repository),
    patient_repo: PatientRepository = Depends(get_patient_repository),
    notes_repo: NotesRepository = Depends(get_notes_repository),
    appointment_repo: AppointmentRepository = Depends(get_appointment_repository),
    audit: AuditService = Depends(get_audit_service),
) -> SessionResponse:
    """
    Get session details by ID.

    - **session_id**: The session's unique identifier

    Returns the session if found and belongs to the current user, with
    the associated note (if any) embedded under ``note``.
    """
    session = session_repo.get(session_id, user.id)

    if not session:
        raise NotFoundError("Session not found", {"session_id": session_id})

    patient = patient_repo.get(session.patient_id, user.id)
    patient_name = patient.display_name if patient else "Unknown"
    note = notes_repo.get_by_session_id(session.id, user.id)

    visit = appointment_repo.get_by_session_ids([session.id], user.id).get(session.id)
    audit.log_session_action(AuditAction.SESSION_VIEWED, user, request, session, patient)

    response = SessionResponse.from_session(session, patient_name, _embed_note(note))
    return response.model_copy(update={"appointment_id": visit.id if visit else None})


@router.post("/api/sessions/{session_id}/restore")
def restore_session(
    session_id: str,
    request: Request,
    user: User = Depends(require_clinician),
    session_repo: TherapySessionRepository = Depends(get_session_repository),
    patient_repo: PatientRepository = Depends(get_patient_repository),
    notes_repo: NotesRepository = Depends(get_notes_repository),
    audit: AuditService = Depends(get_audit_service),
) -> SessionResponse:
    """Reverse a session's soft-delete inside the 30-day undo window (PABLO-ocvu).

    Mirrors ``restore_patient``. Returns 404 if the session is not
    soft-deleted, is not on a patient the caller is granted on, or its
    ``deleted_at`` is past the window — the same status as a missing
    session, so the lifecycle state of rows the caller can no longer act
    on does not leak. Once the hard-purge cron has run the row is gone and
    the same 404 applies.

    A session whose patient is also soft-deleted is refused with 409
    ``PATIENT_DELETED``: it comes back with the patient, through
    ``POST /api/patients/{id}/restore``, and reviving it alone would leave a
    live session on a tombstoned chart.

    The note tombstoned together with the session comes back with it.
    ``session_number`` is preserved (THERAPY-nyb).
    """
    found = session_repo.get_recently_deleted(session_id, user.id, window_days=UNDO_WINDOW_DAYS)
    if found is None:
        raise NotFoundError("Session not found", {"session_id": session_id})
    deleted, _stamp = found

    # ``get`` hides a soft-deleted patient, and the grant check already
    # passed on the session, so a miss here means the patient is deleted.
    patient = patient_repo.get(deleted.patient_id, user.id)
    if patient is None:
        raise ConflictError(
            "Restore the client first; this session comes back with them.",
            {"session_id": session_id, "patient_id": deleted.patient_id},
            code="PATIENT_DELETED",
        )

    restored = session_repo.restore(session_id, user.id, window_days=UNDO_WINDOW_DAYS)
    if restored is None:
        raise NotFoundError("Session not found", {"session_id": session_id})

    # Restore first, then audit: an audit-write failure propagates out of
    # the handler, the middleware rolls the transaction back, and
    # ``deleted_at`` is a tombstone again. Same order as delete_patient.
    audit.log_session_action(AuditAction.SESSION_RESTORED, user, request, restored, patient)

    note = notes_repo.get_by_session_id(restored.id, user.id)
    return SessionResponse.from_session(restored, patient.display_name, _embed_note(note))


@router.patch("/api/sessions/{session_id}/finalize")
def finalize_session(
    session_id: str,
    http_request: Request,
    request: FinalizeSessionRequest,
    user: User = Depends(require_clinician),
    session_service: SessionService = Depends(get_session_service),
    audit: AuditService = Depends(get_audit_service),
    audio_on_signing: AudioOnSigning = Depends(get_audio_on_signing),
) -> SessionResponse:
    """Finalize a session after review: apply any note edits, sign if signed, mark it finalized.

    The note write is gated like ``PATCH /api/notes/{id}``: 403 unless the caller may write it.
    """
    require_session_note_write(session_id, user, session_service.note_service)
    try:
        session, patient, note = session_service.finalize_session(session_id, user.id, request)
    except SessionNotFoundError as e:
        raise NotFoundError("Session not found", {"session_id": session_id}) from e
    except InvalidSessionStatusError as e:
        raise BadRequestError(
            f"Cannot finalize session with status '{e.current_status}'",
            {"current_status": e.current_status},
            code="INVALID_STATUS",
        ) from e

    patient_name = patient.display_name if patient else "Unknown"

    audit.log_session_action(
        AuditAction.SESSION_FINALIZED,
        user,
        http_request,
        session,
        patient,
        changes={"quality_rating": request.quality_rating},
    )
    if request.signature is not None:
        audit.log_note_action(
            action=AuditAction.NOTE_SIGNED,
            user=user,
            request=http_request,
            note_id=note.id,
            patient_id=note.patient_id,
            session_id=note.session_id,
        )
    audio_on_signing.after_signing(note, user, http_request, audit)

    return SessionResponse.from_session(session, patient_name, _embed_note(note))


@router.patch("/api/sessions/{session_id}/rating")
def update_session_rating(
    session_id: str,
    http_request: Request,
    request: UpdateSessionRatingRequest,
    user: User = Depends(require_clinician),
    session_service: SessionService = Depends(get_session_service),
    audit: AuditService = Depends(get_audit_service),
) -> SessionResponse:
    """
    Update quality rating for a finalized session.

    - **session_id**: The session's unique identifier
    - **quality_rating**: New quality rating 1-5
    - **quality_rating_reason**: Textual explanation for the rating (optional)
    - **quality_rating_sections**: SOAP sections needing improvement (optional)

    Allows therapist to update rating after finalization.
    """
    try:
        updated = session_service.update_rating(session_id, user.id, request)
    except SessionNotFoundError as e:
        raise NotFoundError("Session not found", {"session_id": session_id}) from e
    except InvalidSessionStatusError as e:
        raise BadRequestError(
            "Can only update rating for finalized sessions",
            {"current_status": "not_finalized"},
            code="INVALID_STATUS",
        ) from e

    patient_name = updated.patient.display_name if updated.patient else "Unknown"

    audit.log_session_action(
        AuditAction.SESSION_RATING_UPDATED,
        user,
        http_request,
        updated.session,
        updated.patient,
        changes={"quality_rating": {"old": updated.old_rating, "new": request.quality_rating}},
    )

    return SessionResponse.from_session(updated.session, patient_name, _embed_note(updated.note))


# --- Companion scheduling endpoints ---


@router.post("/api/sessions/schedule", status_code=status.HTTP_201_CREATED)
def schedule_session(
    http_request: Request,
    request: ScheduleSessionRequest,
    user: User = Depends(require_clinician),
    session_service: SessionService = Depends(get_session_service),
    audit: AuditService = Depends(get_audit_service),
    authorizer: NoteTypeAuthorizer = Depends(get_note_type_authorizer),
    consent_gate: RecordingConsentGate = Depends(get_recording_consent_gate),
) -> SessionResponse:
    """Create a scheduled session (pre-recording).

    Refused with ``CLIENT_DECLINED_AI_NOTES`` when the client declined
    AI-assisted notes, and with ``CLIENT_AI_CONSENT_NEEDED`` for a session with
    a video link and no answer on file unless ``asking_consent_on_recording``,
    before the trial counter is spent on a session that cannot be recorded.
    """
    patient = session_service.patient_repo.get(request.patient_id, user.id)
    if patient is None:
        raise NotFoundError("Patient not found", code="PATIENT_NOT_FOUND")
    consent_gate.refuse_unless_recordable(
        patient,
        user,
        http_request,
        audit,
        telehealth=request.video_link is not None,
        asking_on_recording=request.asking_consent_on_recording,
    )
    _gate_trial_session(user)
    # Authorize an explicitly requested note type — same gate as
    # /api/appointments/{id}/start-session; falling back to the default
    # is always allowed.
    if request.note_type is not None and not authorizer.is_allowed(user, request.note_type):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Note type {request.note_type!r} not allowed for this subscription",
        )
    try:
        session, patient = session_service.schedule_session(user.id, request)
    except PatientNotFoundError as e:
        raise NotFoundError("Patient not found", code="PATIENT_NOT_FOUND") from e

    audit.log_session_action(AuditAction.SESSION_CREATED, user, http_request, session, patient)

    return SessionResponse.from_session(session, patient.display_name)


@router.patch("/api/sessions/{session_id}/status")
def update_session_status(
    session_id: str,
    http_request: Request,
    request: UpdateSessionStatusRequest,
    user: User = Depends(require_clinician),
    session_service: SessionService = Depends(get_session_service),
    audit: AuditService = Depends(get_audit_service),
) -> SessionResponse:
    """Transition session status with state machine validation."""
    try:
        session, patient = session_service.transition_status(session_id, user.id, request)
    except SessionNotFoundError as e:
        raise NotFoundError("Session not found") from e
    except SessionAlreadyInStatusError as e:
        raise ConflictError(
            f"Session is already in status '{e.status}'", code="ALREADY_IN_STATUS"
        ) from e
    except InvalidStatusTransitionError as e:
        raise BadRequestError(
            f"Cannot transition from '{e.current}' to '{e.target}'",
            code="INVALID_STATUS_TRANSITION",
        ) from e

    patient_name = patient.display_name if patient else "Unknown"

    audit.log_session_action(
        AuditAction.SESSION_CREATED,
        user,
        http_request,
        session,
        patient,
        changes={"status": request.status.value},
    )

    return SessionResponse.from_session(session, patient_name)


@router.patch("/api/sessions/{session_id}")
def update_session_metadata(
    session_id: str,
    http_request: Request,
    request: UpdateSessionMetadataRequest,
    user: User = Depends(require_clinician),
    session_service: SessionService = Depends(get_session_service),
    audit: AuditService = Depends(get_audit_service),
) -> SessionResponse:
    """Update session metadata (reschedule, change video link, etc.)."""
    try:
        session, patient = session_service.update_session_metadata(session_id, user.id, request)
    except SessionNotFoundError as e:
        raise NotFoundError("Session not found") from e
    except SessionInTerminalStatusError as e:
        raise BadRequestError(
            f"Cannot modify session in terminal status '{e.status}'",
            code="TERMINAL_STATUS",
        ) from e

    patient_name = patient.display_name if patient else "Unknown"
    changed_fields = sorted(request.model_dump(exclude_unset=True).keys())
    audit.log_session_action(
        AuditAction.SESSION_UPDATED,
        user,
        http_request,
        session,
        patient,
        changes={"changed_fields": changed_fields},
    )
    return SessionResponse.from_session(session, patient_name)


@router.post("/api/sessions/{session_id}/transcript", status_code=status.HTTP_202_ACCEPTED)
def upload_transcript_to_session(
    session_id: str,
    http_request: Request,
    request: UploadTranscriptToSessionRequest,
    background: BackgroundTasks,
    user: User = Depends(require_clinician),
    session_service: SessionService = Depends(get_session_service),
    note_generation_service: NoteGenerationService = Depends(get_note_generation_service),
    audit: AuditService = Depends(get_audit_service),
) -> dict[str, str]:
    """Attach a transcript to an existing session and start async generation.

    Persists the transcript, marks the session ``processing``, returns ``202``,
    and enqueues SOAP generation on the Cloud Tasks worker — the note is
    produced off the request thread (THERAPY-jonc). Poll
    ``GET /api/sessions/{id}`` for status (``pending_review`` / ``failed``).
    """
    try:
        session = session_service.prepare_transcript_session_for_generation(
            session_id, user.id, request
        )
    except SessionNotFoundError as e:
        raise NotFoundError("Session not found") from e
    except InvalidSessionStatusError as e:
        raise BadRequestError(
            f"Session must be in 'recording_complete' status, got '{e.current_status}'",
            code="INVALID_STATUS",
        ) from e

    settings = get_settings()
    try:
        enqueue(
            settings.soap_generation_task_queue,
            "/api/internal/jobs/generate-soap",
            {"session_id": session.id, "user_id": user.id},
            dedup_key=session.id,
            dispatch_deadline_seconds=settings.soap_generation_dispatch_deadline_seconds,
        )
    except AlreadyExists:
        # A generation job for this session is already queued (e.g. a
        # double-submit, or a retry inside the dedup window). The session is
        # PROCESSING and the in-flight job reads the latest transcript, so
        # there's nothing to do — answer 202 either way.
        logger.info("generate-soap already enqueued for session %s (dedup)", session.id)
    # As in ``upload_session``: with the stand-in configured and no queue, the
    # job runs here, after the response.
    if settings.note_generation_base_url:
        background.add_task(
            _draft_in_process,
            GenerateSoapJob(session_id=session.id, user_id=user.id),
            http_request,
            note_generation_service,
        )

    audit.log_session_action(
        AuditAction.SESSION_TRANSCRIPT_UPLOADED,
        user,
        http_request,
        session,
        changes={"format": request.format},
    )
    return {
        "id": session.id,
        "status": session.status,
        "message": "Transcript received. SOAP note generation started.",
    }


# --- Audio upload for server-side transcription ---


def _max_audio_bytes() -> int:
    """Per-channel audio ceiling, from ``transcription_audio_max_bytes``.

    Read per request rather than captured at import, so a deployment can change
    it with an environment variable and a restart. It is the size limit signed
    into each PUT URL, so object storage itself enforces it on the
    direct-to-storage path.
    """
    return get_settings().transcription_audio_max_bytes


_AUDIO_CHUNK_SIZE = 1 * 1024 * 1024  # 1 MiB
_ALLOWED_AUDIO_TYPES = {
    "audio/wav",
    "audio/wave",
    "audio/x-wav",
    "audio/mpeg",
    "audio/mp4",
    "audio/ogg",
    "audio/webm",
    "audio/flac",
    "application/octet-stream",
}

# Bytes to peek for the magic-byte sniff. 'ftyp' lives at offset 4 in MP4/M4A,
# so we need at least 12; 16 leaves headroom without buffering the payload.
_AUDIO_SNIFF_BYTES = 16

# 11-bit MPEG audio frame sync: 0xFF followed by the top 3 bits of the next
# byte set. Matched against the first two header bytes read big-endian.
_MP3_FRAME_SYNC_MASK = 0xFFE0


def _has_audio_container_signature(header: bytes) -> bool:
    """Whether ``header`` begins with a recognised audio-container signature.

    Covers the container formats accepted by Content-Type. Raw PCM (uploaded
    as ``application/octet-stream``) is headerless and deliberately excluded —
    callers skip the sniff for that transport.
    """
    return (
        (header[:4] == b"RIFF" and header[8:12] == b"WAVE")  # WAV
        or header[:3] == b"ID3"  # MP3 with an ID3 tag
        or int.from_bytes(header[:2], "big") & _MP3_FRAME_SYNC_MASK == _MP3_FRAME_SYNC_MASK  # MP3
        or header[:4] == b"OggS"  # Ogg
        or header[:4] == b"fLaC"  # FLAC
        or header[4:8] == b"ftyp"  # MP4 / M4A
        or header[:4] == b"\x1a\x45\xdf\xa3"  # WebM / Matroska (EBML)
    )


async def _reject_if_not_audio(upload: UploadFile, label: str) -> None:
    """Reject an upload whose bytes don't match its declared audio container.

    The Content-Type allowlist is a cheap first pass a client controls; the
    byte sniff is the authoritative check. Non-audio mislabelled as ``audio/*``
    is rejected synchronously here instead of failing minutes later in the
    transcription worker and orphaning the session. The header is peeked and
    the stream rewound so the full payload still reaches storage untouched.
    Raw PCM (``application/octet-stream``) has no signature and is passed
    through.
    """
    content_type = upload.content_type
    if not content_type or content_type == "application/octet-stream":
        return
    header = await upload.read(_AUDIO_SNIFF_BYTES)
    await upload.seek(0)
    if not _has_audio_container_signature(header):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"{label} does not contain valid audio data.",
        )


async def _read_bounded(upload: UploadFile, label: str) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(_AUDIO_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > _max_audio_bytes():
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"{label} too large. Max {_max_audio_bytes() // (1024 * 1024)} MB.",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _audio_multipart_object_name(
    session_id: str, channel: str, segment_index: int | None = None
) -> str:
    """Per-session object name for a multipart-streamed channel.

    Kept separate from the ``signed/`` prefix the direct-to-GCS path uses so
    the two transports never collide on an object name. A segmented upload
    gets a ``.seg000``-style suffix per index so later segments never
    overwrite earlier ones.
    """
    if segment_index is None:
        return f"audio/{session_id}/{channel}.pcm"
    return f"audio/{session_id}/{channel}.seg{segment_index:03d}.pcm"


async def _stream_audio_to_storage(
    upload: UploadFile,
    label: str,
    *,
    bucket: str,
    object_name: str,
) -> None:
    """Stream one channel's ``UploadFile`` straight to object storage.

    ``UploadFile`` already spools past ~1 MiB to a temp file, so the bytes are
    never held whole in heap — the win over ``_read_bounded`` (which joins
    every chunk into one ``bytes``) that would OOM under concurrent long
    sessions. The blocking storage write runs in a worker thread so it doesn't
    stall the event loop.
    """
    from ..services.file_storage import file_storage_from_settings

    storage = file_storage_from_settings(get_settings())
    try:
        await run_in_threadpool(
            storage.upload_stream,
            bucket=bucket,
            object_name=object_name,
            fileobj=upload.file,
            content_type=upload.content_type or "application/octet-stream",
            max_bytes=_max_audio_bytes(),
        )
    except FileTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"{label} too large. Max {_max_audio_bytes() // (1024 * 1024)} MB.",
        ) from exc


def _revert_transcribing_and_raise(
    session: TherapySession,
    session_repo: TherapySessionRepository,
    session_id: str,
    provider: str,
) -> None:
    """Revert a session out of TRANSCRIBING after a failed transcription enqueue.

    Without this, a failure between status=TRANSCRIBING and the queue task
    leaves the session stuck in TRANSCRIBING with no poller — orphan forever.
    Reverting to RECORDING_COMPLETE lets the client retry the upload.
    """
    logger.exception(
        "Failed to enqueue %s transcription for session %s; reverting status so client can retry",
        provider,
        session_id,
    )
    session.status = SessionStatus.RECORDING_COMPLETE
    session_repo.update(session)
    raise ServerError(
        "Audio uploaded but transcription could not be queued. Please retry the upload."
    ) from None


def _validate_segmented_upload_fields(
    segment_index: int | None,
    segment_offset_seconds: float | None,
    provider: str,
) -> None:
    """Cross-field validation for the optional segmented-upload form fields.

    ``segment_index`` opts in; the other two are only checked once it's set.
    """
    if segment_index is None:
        return
    if segment_offset_seconds is None:
        raise UnprocessableEntityError(
            "segment_offset_seconds is required when segment_index is set"
        )
    if provider != "assemblyai":
        raise BadRequestError(
            "Segmented upload is only supported for the AssemblyAI provider",
            code="SEGMENTS_UNSUPPORTED",
        )


def _apply_segment_to_manifest(
    existing: dict[str, Any] | None,
    *,
    segment_index: int,
    segment_offset_seconds: float,
    therapist_object: str,
    client_object: str,
    final: bool,
) -> dict[str, Any]:
    """Fold one segment's upload into the segmented-mode manifest.

    Re-uploading an index replaces its entry (idempotent retry); ``final``
    is sticky once set. Starts a fresh manifest if the prior metadata wasn't
    already in segmented shape (e.g. a first segment after a plain upload).
    """
    base: dict[str, Any] = existing if existing and "segments" in existing else {"final": False}
    prior_segments: list[dict[str, Any]] = base.get("segments") or []
    segments = [s for s in prior_segments if s["index"] != segment_index]
    segments.append(
        {
            "index": segment_index,
            "offset_seconds": segment_offset_seconds,
            "therapist": therapist_object,
            "client": client_object,
        }
    )
    segments.sort(key=lambda s: s["index"])
    return {
        "provider": "assemblyai",
        "segments": segments,
        "final": bool(base.get("final", False)) or final,
    }


async def _stream_and_submit_assemblyai(
    *,
    session: TherapySession,
    session_repo: TherapySessionRepository,
    session_id: str,
    therapist_audio: UploadFile,
    client_audio: UploadFile,
    user: User,
    http_request: Request,
    audit: AuditService,
    segment_index: int | None = None,
    segment_offset_seconds: float | None = None,
    final: bool = False,
) -> dict[str, str]:
    """Stream both channels to object storage and enqueue the submit worker.

    Keeps the bytes off the heap (streamed, never buffered whole) and the
    multi-second VAD-split + provider submit off this request thread — the
    Cloud Task worker does that against ``audio_gcs_path`` (or, in segmented
    mode, against the segment's manifest entry).
    """
    settings = get_settings()
    bucket = settings.transcription_audio_bucket
    if not bucket:
        raise ServerError("Transcription audio bucket is not configured")

    therapist_object = _audio_multipart_object_name(session_id, "therapist", segment_index)
    client_object = _audio_multipart_object_name(session_id, "client", segment_index)
    await _stream_audio_to_storage(
        therapist_audio, "therapist_audio", bucket=bucket, object_name=therapist_object
    )
    await _stream_audio_to_storage(
        client_audio, "client_audio", bucket=bucket, object_name=client_object
    )

    session.status = SessionStatus.TRANSCRIBING
    session.updated_at = utc_now()
    session.audio_gcs_path = f"{therapist_object},{client_object}"

    if segment_index is None:
        # "submitting" is the pre-submit marker; the submit worker overwrites
        # it with the provider job ids. Persisted so a retry is idempotent.
        session.transcription_job_metadata = {"provider": "assemblyai", "state": "submitting"}
        dedup_key = f"aai-submit-{session_id}"
        task_payload: dict[str, object] = {"session_id": session_id, "user_id": user.id}
    else:
        if segment_offset_seconds is None:
            # The route validates this before dispatching here; guards the
            # type for the manifest helper below.
            raise ServerError("segment_offset_seconds is required for a segmented upload")
        session.transcription_job_metadata = _apply_segment_to_manifest(
            session.transcription_job_metadata,
            segment_index=segment_index,
            segment_offset_seconds=segment_offset_seconds,
            therapist_object=therapist_object,
            client_object=client_object,
            final=final,
        )
        dedup_key = f"aai-submit-{session_id}-{segment_index}"
        task_payload = {
            "session_id": session_id,
            "user_id": user.id,
            "segment_index": segment_index,
        }

    # Commit, not just flush, before the worker is dispatched: it is a separate
    # request and cannot see this row until the transaction lands. `update()`
    # only flushes and the commit happens at request end, so flushing here is not
    # enough on its own — the same race the signed-URL path below actually loses
    # in the wild. This path merely loses it less often.
    session_repo.update(session)
    release_db_connection()

    try:
        enqueue(
            settings.transcription_task_queue,
            "/api/internal/assemblyai-submit",
            task_payload,
            dedup_key=dedup_key,
        )
    except AlreadyExists:
        # A submit task for this session (segment) is already queued
        # (double-submit or a retry inside the dedup window) — the worker
        # reads the latest state, so there's nothing to do. Don't revert.
        logger.info("assemblyai-submit already enqueued for session %s (dedup)", session_id)
    except Exception:
        _revert_transcribing_and_raise(session, session_repo, session_id, "assemblyai")

    audit.log_session_action(
        AuditAction.SESSION_AUDIO_UPLOADED,
        user,
        http_request,
        session,
        changes={"provider": "assemblyai", "channels": 2},
    )
    return {
        "id": session.id,
        "status": session.status,
        "provider": "assemblyai",
        "message": "Audio uploaded (2 channels). Transcription queued (AssemblyAI).",
    }


@router.post("/api/sessions/{session_id}/upload-audio")
async def upload_audio(
    session_id: str,
    therapist_audio: UploadFile,
    client_audio: UploadFile,
    http_request: Request,
    response: Response,
    consents: ConsentRepo,
    _ctx: TenantContext = Depends(get_tenant_context),
    user: User = Depends(require_clinician),
    session_repo: TherapySessionRepository = Depends(get_session_repository),
    audit: AuditService = Depends(get_audit_service),
    segment_index: int | None = Form(default=None, ge=0),
    segment_offset_seconds: float | None = Form(default=None, ge=0),
    final: bool = Form(default=False),
) -> dict[str, str]:
    """Upload dual-channel audio for server-side transcription.

    Accepts two audio files (therapist mic + client system audio), matching
    the companion app's AudioCaptureKit channel split. Each channel is
    transcribed separately with speaker labels, then merged by timestamp.

    For AssemblyAI the bytes are streamed straight to object storage and the
    provider submit runs on a Cloud Task, so a long session neither holds the
    request thread nor buffers hundreds of MB per channel in heap; the route
    answers 202. Practice tier users get priority processing; Solo tier uses
    the standard queue.

    ``segment_index`` opts into segmented (mid-session) upload: the caller
    streams the audio it has so far instead of waiting for the recording to
    finish, tagging each chunk with its index and its offset from the start
    of the session. ``segment_offset_seconds`` is then required, and the last
    chunk sets ``final=true`` so the worker knows the manifest is complete.
    """
    # Deployment recording policy first — a refused caller shouldn't burn
    # rate-limit budget on a request that was never going to transcribe.
    _gate_recording(user)

    # Per-user burst guard: each upload spawns a transcription job, so cap how
    # fast a single caller can trigger them (per-minute + per-hour). Raises 429.
    get_audio_upload_limiter().check(user.id)

    settings = get_settings()
    if not settings.transcription_enabled:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Server-side transcription is not enabled.",
        )

    segmented = segment_index is not None
    _validate_segmented_upload_fields(
        segment_index, segment_offset_seconds, settings.transcription_provider
    )

    session = session_repo.get(session_id, user.id)
    if not session:
        raise NotFoundError("Session not found")
    if discard_if_declined(session, consents, session_repo, user, http_request, audit):
        return {"id": session.id, "status": session.status, "message": DECLINED_MESSAGE}

    _retryable_statuses = {
        SessionStatus.RECORDING_COMPLETE,
        SessionStatus.TRANSCRIBING,
        SessionStatus.FAILED,
    }
    if segmented:
        # A segment can arrive while the session is still being recorded.
        _retryable_statuses = _retryable_statuses | {SessionStatus.IN_PROGRESS}
    if session.status not in _retryable_statuses:
        allowed = ", ".join(f"'{s.value}'" for s in sorted(_retryable_statuses))
        raise BadRequestError(
            f"Session must be in one of [{allowed}] status, got '{session.status}'",
            code="INVALID_STATUS",
        )

    for label, f in [("therapist_audio", therapist_audio), ("client_audio", client_audio)]:
        if f.content_type and f.content_type not in _ALLOWED_AUDIO_TYPES:
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail=f"Unsupported audio type for {label}: {f.content_type}",
            )
        await _reject_if_not_audio(f, label)

    if settings.transcription_provider == "assemblyai":
        result = await _stream_and_submit_assemblyai(
            session=session,
            session_repo=session_repo,
            session_id=session_id,
            therapist_audio=therapist_audio,
            client_audio=client_audio,
            user=user,
            http_request=http_request,
            audit=audit,
            segment_index=segment_index,
            segment_offset_seconds=segment_offset_seconds,
            final=final,
        )
        response.status_code = status.HTTP_202_ACCEPTED
        return result

    # Whisper: buffer + upload to GCS, submit GCP Batch job
    therapist_data = await _read_bounded(therapist_audio, "therapist_audio")
    client_data = await _read_bounded(client_audio, "client_audio")

    session.status = SessionStatus.TRANSCRIBING
    session.updated_at = utc_now()

    queue_service: TranscriptionQueueService
    if settings.is_development:
        queue_service = MockTranscriptionQueueService()
    else:
        queue_service = TranscriptionQueueService()

    therapist_filename = therapist_audio.filename or f"{session_id}-therapist.pcm"
    client_filename = client_audio.filename or f"{session_id}-client.pcm"
    therapist_gcs_path = queue_service.upload_audio(therapist_data, session_id, therapist_filename)
    client_gcs_path = queue_service.upload_audio(client_data, session_id, client_filename)

    session.audio_gcs_path = f"{therapist_gcs_path},{client_gcs_path}"
    session_repo.update(session)

    is_practice = settings.pablo_edition == "practice"
    try:
        queue_service.enqueue_transcription(
            session_id=session_id,
            tenant_db="(default)",
            user_id=user.id,
            gcs_path=session.audio_gcs_path,
            priority=is_practice,
        )
    except Exception:
        _revert_transcribing_and_raise(session, session_repo, session_id, "whisper")

    queue_type = "priority" if is_practice else "standard"
    audit.log_session_action(
        AuditAction.SESSION_AUDIO_UPLOADED,
        user,
        http_request,
        session,
        changes={"provider": "whisper", "queue": queue_type, "channels": 2},
    )
    return {
        "id": session.id,
        "status": session.status,
        "provider": "whisper",
        "queue": queue_type,
        "message": f"Audio uploaded (2 channels). Transcription queued ({queue_type}).",
    }


# --- Audio upload via signed-URL direct-to-GCS (additive) ---
#
# Complements the multipart ``/upload-audio`` endpoint above. The
# companion app can opt into this path to keep Cloud Run bandwidth
# flat when many users record concurrently — bytes flow browser→GCS
# directly. The multipart endpoint stays so existing companion
# builds keep working; migrating is its own bead.
#
# Both providers are supported: finalize records the object paths and
# dispatches. Whisper submits a GCP Batch job; AssemblyAI hands off to the
# same submit worker the multipart path uses — that worker downloads the
# objects and runs the VAD split server-side, so browser-direct and
# multipart converge on one transport-agnostic completion path.


def _audio_signed_object_name(session_id: str, channel: str) -> str:
    """Per-session object names for signed PUT URLs.

    Lives under ``signed/`` so the GCS-side bucket policy can apply
    a different retention / IAM shape if needed without touching the
    multipart-path objects.
    """
    return f"signed/{session_id}/{channel}.pcm"


class _AudioUploadChannel(BaseModel):
    # Self-describing upload recipe (url/method/headers/fields); the
    # client executes it without knowing which provider is configured.
    upload: UploadTarget
    gcs_path: str
    #: Size of the object already at ``gcs_path`` from an earlier attempt, or
    #: None. Objects only appear once a PUT completes, so a retrying client
    #: skips re-sending a channel whose size matches the file it would upload.
    existing_bytes: int | None = None


class _AudioInitResponse(BaseModel):
    session_id: str
    therapist: _AudioUploadChannel
    client: _AudioUploadChannel
    # For client-side pre-flight UX only; the storage layer enforces.
    max_bytes: int


class _AudioFinalizeResponse(BaseModel):
    id: str
    status: str
    provider: str
    queue: str
    message: str


def _existing_object_bytes(storage: Any, bucket: str, object_name: str) -> int | None:
    meta = storage.fetch_metadata(bucket=bucket, object_name=object_name)
    return meta[0] if meta is not None else None


#: Statuses in which a session's audio has not reached transcription yet.
_AWAITING_AUDIO_STATUSES = frozenset(
    {SessionStatus.IN_PROGRESS, SessionStatus.RECORDING_COMPLETE, SessionStatus.FAILED}
)


def _count_upload_start(
    session: TherapySession, session_repo: TherapySessionRepository, user_id: str
) -> None:
    """Record one more upload start, and log when the recording looks stuck.

    A recorder retries a failed upload by starting it again, so starts that
    never reach ``finalize`` are the only server-side trace of a recording
    that cannot be delivered: the upload itself goes straight to storage and
    fails there. The count lives in ``transcription_job_metadata``, which
    ``finalize`` replaces, so a successful upload clears it. Logged once, on
    the start that reaches the threshold, not on every start after it.
    """
    if session.status not in _AWAITING_AUDIO_STATUSES:
        return
    metadata = dict(session.transcription_job_metadata or {})
    starts = int(metadata.get("upload_starts", 0)) + 1
    metadata["upload_starts"] = starts
    session.transcription_job_metadata = metadata
    session_repo.update(session)
    if starts == UPLOAD_STARTS_BEFORE_ALERT:
        logger.error(
            "Session %s audio upload started %d times without finishing",
            session.id,
            starts,
            extra=session_audio_failure_extra("upload", user_id),
        )


@router.post(
    "/api/sessions/{session_id}/upload-audio/init",
    status_code=status.HTTP_201_CREATED,
)
def init_audio_upload(
    session_id: str,
    http_request: Request,
    user: User = Depends(require_clinician),
    session_repo: TherapySessionRepository = Depends(get_session_repository),
    audit: AuditService = Depends(get_audit_service),
) -> _AudioInitResponse:
    """Mint two signed PUT URLs (therapist + client channels).

    Each channel also reports ``existing_bytes`` — the size of the object a
    previous attempt already landed, or None — so a retry on a slow link
    re-sends only what is missing. Metadata lookup only; nothing is read.

    Audit emission carries channel count and provider only — no
    filename, no caller-provided metadata to redact.
    """
    # Same recording policy as the multipart ``upload_audio``: a refused
    # caller gets no upload URLs.
    _gate_recording(user)

    settings = get_settings()
    if not settings.transcription_enabled:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Server-side transcription is not enabled.",
        )

    session = session_repo.get(session_id, user.id)
    if not session:
        raise NotFoundError("Session not found")

    bucket = settings.transcription_audio_bucket
    if not bucket:
        raise ServerError("Transcription audio bucket is not configured")

    from ..services.file_storage import file_storage_from_settings

    storage = file_storage_from_settings(settings)
    content_type = "application/octet-stream"
    therapist_path = _audio_signed_object_name(session_id, "therapist")
    client_path = _audio_signed_object_name(session_id, "client")
    therapist_target = storage.make_upload_target(
        bucket=bucket,
        object_name=therapist_path,
        content_type=content_type,
        max_bytes=_max_audio_bytes(),
        ttl_seconds=settings.transcription_audio_upload_url_ttl_seconds,
    )
    client_target = storage.make_upload_target(
        bucket=bucket,
        object_name=client_path,
        content_type=content_type,
        max_bytes=_max_audio_bytes(),
        ttl_seconds=settings.transcription_audio_upload_url_ttl_seconds,
    )

    audit.log_session_action(
        AuditAction.SESSION_AUDIO_UPLOAD_INITIATED,
        user,
        http_request,
        session,
        changes={
            "provider": settings.transcription_provider,
            "channels": 2,
            "transport": "signed_url",
        },
    )
    _count_upload_start(session, session_repo, user.id)

    return _AudioInitResponse(
        session_id=session_id,
        therapist=_AudioUploadChannel(
            upload=therapist_target,
            gcs_path=therapist_path,
            existing_bytes=_existing_object_bytes(storage, bucket, therapist_path),
        ),
        client=_AudioUploadChannel(
            upload=client_target,
            gcs_path=client_path,
            existing_bytes=_existing_object_bytes(storage, bucket, client_path),
        ),
        max_bytes=_max_audio_bytes(),
    )


@router.post("/api/sessions/{session_id}/upload-audio/finalize")
def finalize_audio_upload(
    session_id: str,
    http_request: Request,
    response: Response,
    consents: ConsentRepo,
    user: User = Depends(require_clinician),
    session_repo: TherapySessionRepository = Depends(get_session_repository),
    audit: AuditService = Depends(get_audit_service),
) -> _AudioFinalizeResponse:
    """Verify both channel blobs landed in object storage, then start transcription.

    Provider-agnostic: the browser uploaded both channels directly to object
    storage via the signed URLs, so this only records the object paths and
    dispatches. Whisper submits a GCP Batch job; AssemblyAI hands off to the
    same submit worker the multipart path uses (it just reads
    ``audio_gcs_path``), so both transports converge there.

    Idempotent on retry: the size/exists check is read-only against storage,
    and both hand-offs dedupe by ``session_id``.
    """
    # Checked again here, not only at init: URLs minted before the policy
    # changed must not reach transcription.
    _gate_recording(user)

    settings = get_settings()

    session = session_repo.get(session_id, user.id)
    if not session:
        raise NotFoundError("Session not found")
    if discard_if_declined(session, consents, session_repo, user, http_request, audit):
        return _AudioFinalizeResponse(
            id=session.id, status=session.status, provider="", queue="", message=DECLINED_MESSAGE
        )

    _retryable_statuses = {
        SessionStatus.RECORDING_COMPLETE,
        SessionStatus.TRANSCRIBING,
        SessionStatus.FAILED,
    }
    if session.status not in _retryable_statuses:
        raise BadRequestError(
            f"Session must be in 'recording_complete', 'transcribing', "
            f"or 'failed' status, got '{session.status}'",
            code="INVALID_STATUS",
        )

    bucket = settings.transcription_audio_bucket
    if not bucket:
        raise ServerError("Transcription audio bucket is not configured")

    from ..services.file_storage import file_storage_from_settings

    storage = file_storage_from_settings(settings)
    therapist_path = _audio_signed_object_name(session_id, "therapist")
    client_path = _audio_signed_object_name(session_id, "client")

    for label, path in (("therapist", therapist_path), ("client", client_path)):
        meta = storage.fetch_metadata(bucket=bucket, object_name=path)
        if meta is None:
            raise BadRequestError(
                f"{label} audio upload not complete",
                {"channel": label},
                code="UPLOAD_NOT_COMPLETE",
            )

    session.status = SessionStatus.TRANSCRIBING
    session.updated_at = utc_now()
    session.audio_gcs_path = f"{therapist_path},{client_path}"

    if settings.transcription_provider == "assemblyai":
        # "submitting" is the pre-submit marker; the submit worker overwrites
        # it with the provider job ids. Persisted so a retry is idempotent.
        session.transcription_job_metadata = {"provider": "assemblyai", "state": "submitting"}

        # Commit BEFORE enqueueing. The submit worker is a separate request that
        # re-reads this row, so it can only see `audio_gcs_path` once this
        # transaction has committed — and `update()` only flushes; the commit
        # lands when the request ends, which is after the task may already have
        # been dispatched. Enqueueing first therefore races the worker, and the
        # loser reads an empty path, logs "has no dual-channel audio path", and
        # marks the session FAILED.
        #
        # Not theoretical: two identical harness runs minutes apart, one reached
        # "SOAP generation queued" and the other died at submit. This is also the
        # transport the app actually uses (#102 moved to signed URLs to avoid the
        # load balancer's request-size limit) — the multipart path below flushes
        # before enqueueing and is what every test exercises, which is why the
        # race lives where nothing covers it.
        session_repo.update(session)
        release_db_connection()

        try:
            enqueue(
                settings.transcription_task_queue,
                "/api/internal/assemblyai-submit",
                {"session_id": session_id, "user_id": user.id},
                dedup_key=f"aai-submit-{session_id}",
            )
        except AlreadyExists:
            logger.info("assemblyai-submit already enqueued for session %s (dedup)", session_id)
        except Exception:
            # The row is already committed as TRANSCRIBING, so the revert has to
            # persist too — it re-reads, sets RECORDING_COMPLETE and flushes,
            # and the request's own commit finishes it.
            _revert_transcribing_and_raise(session, session_repo, session_id, "assemblyai")
        audit.log_session_action(
            AuditAction.SESSION_AUDIO_UPLOADED,
            user,
            http_request,
            session,
            changes={"provider": "assemblyai", "channels": 2, "transport": "signed_url"},
        )
        response.status_code = status.HTTP_202_ACCEPTED
        return _AudioFinalizeResponse(
            id=session.id,
            status=session.status,
            provider="assemblyai",
            queue="",
            message=(
                "Audio uploaded via signed URL (2 channels). Transcription queued (AssemblyAI)."
            ),
        )

    queue_service: TranscriptionQueueService = (
        MockTranscriptionQueueService() if settings.is_development else TranscriptionQueueService()
    )
    is_practice = settings.pablo_edition == "practice"
    try:
        queue_service.enqueue_transcription(
            session_id=session_id,
            tenant_db="(default)",
            user_id=user.id,
            gcs_path=session.audio_gcs_path,
            priority=is_practice,
        )
    except Exception:
        _revert_transcribing_and_raise(session, session_repo, session_id, "whisper")

    session_repo.update(session)
    queue_type = "priority" if is_practice else "standard"
    audit.log_session_action(
        AuditAction.SESSION_AUDIO_UPLOADED,
        user,
        http_request,
        session,
        changes={
            "provider": "whisper",
            "queue": queue_type,
            "channels": 2,
            "transport": "signed_url",
        },
    )

    return _AudioFinalizeResponse(
        id=session.id,
        status=session.status,
        provider="whisper",
        queue=queue_type,
        message=f"Audio uploaded via signed URL (2 channels). Transcription queued ({queue_type}).",
    )
