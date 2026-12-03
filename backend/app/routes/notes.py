# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Notes API routes (pa-0nx.2 + pa-0nx.3).

Notes are first-class clinical artifacts. These endpoints expose the
note lifecycle (read / edit / finalize) directly,
rather than going through the session route. The session route still
embeds the note for backward compatibility — see ``routes/sessions.py``.

The ``patient_notes_router`` adds the standalone-note creation path —
``POST /api/patients/{patient_id}/notes`` — for notes a clinician
authors without an associated recorded session.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel

from ..api_errors import BadRequestError, ConflictError, NotFoundError
from ..auth.service import (
    TenantContext,
    get_tenant_context,
    require_baa_acceptance,
    require_cloud_tasks_invoker,
)
from ..chart_proposals.dependencies import get_chart_proposal_step
from ..chart_proposals.step import ChartProposalStep, refreshes_on_edit
from ..db import arm_current_user_id, get_db_session, release_db_connection, set_tenant_schema
from ..jobs.task_queue import enqueue
from ..models import (
    AuditAction,
    CreateStandaloneNoteRequest,
    FinalizeNoteRequest,
    Note,
    NoteResponse,
    PatientNotesListResponse,
    Transcript,
    TranscriptModel,
    UpdateNoteEditsRequest,
    User,
)
from ..models.note_signing import NoteAddendum, NoteSignature  # noqa: TC001 — runtime annotation
from ..models.notes import (
    CreateNoteAddendumRequest,
    NoteAddendumResponse,
    NoteSignatureResponse,
    NoteSigningRecordResponse,
    SignNoteRequest,
    UnlockNoteRequest,
)
from ..notes import (
    NoteTypeAuthorizer,
    NoteTypeDefinition,
    NoteTypeRegistry,
    get_default_registry,
    get_note_type_authorizer,
)
from ..notes.chart_context import chart_context_for
from ..notes.chart_fields import compose_from_chart, rendered_fields
from ..notes.practice_types import validate_note_inputs
from ..people_term_lookup import worker_people_term_lookup
from ..permissions.clinician_roles import for_client
from ..problems.dependencies import get_problem_service
from ..repositories import (
    ChartHistoryRepository,
    MedicationRepository,
    NotesRepository,
    PatientProblemRepository,
    PatientRepository,
    TherapySessionRepository,
    UserRepository,
    get_session_dictation_repository,
    get_session_repository,
    get_user_repository,
)
from ..repositories import (
    get_appointment_repository as _appt_repo_factory,
)
from ..repositories import (
    get_appointment_type_repository as _appt_type_repo_factory,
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
from ..scheduling_engine.exceptions import AppointmentNotFoundError
from ..scheduling_engine.services.scheduling import SchedulingService
from ..scheduling_engine.services.type_place import remember_place
from ..services import (
    AuditService,
    NoteAlreadyFinalizedError,
    NoteGenerationService,
    NoteNotFoundError,
    NoteService,
    get_audit_service,
)
from ..services.audio_retention import AudioOnSigning
from ..services.file_storage import file_storage_from_settings
from ..services.imported_notes import imported_note_ids, refuse_imported_note
from ..services.note_generation_factory import note_generation_service
from ..services.note_generation_service import TransientNoteGenerationError
from ..services.note_redraft import as_shown
from ..services.note_signing import current_signature
from ..services.session_dictation_service import awaiting_addendum
from ..services.session_generation_worker import resolve_tenant_schema_for_user
from ..settings import get_settings
from ..utcnow import utc_now
from .patients import get_therapy_session_repository

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ..models import Patient
    from ..problems.service import ProblemService
    from ..scheduling_engine.models.appointment import Appointment
    from ..scheduling_engine.repositories.appointment import AppointmentRepository
    from ..scheduling_engine.repositories.appointment_type import AppointmentTypeRepository

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/notes", tags=["notes"])
patient_notes_router = APIRouter(prefix="/api/patients", tags=["notes"])
internal_jobs_router = APIRouter(tags=["notes"])


def get_notes_repository(
    _ctx: TenantContext = Depends(get_tenant_context),
) -> NotesRepository:
    """Get notes repository scoped to the tenant's database."""
    return _notes_repo_factory()


def get_patient_repository(
    _ctx: TenantContext = Depends(get_tenant_context),
) -> PatientRepository:
    """Get patient repository scoped to the tenant's database."""
    return _patient_repo_factory()


def get_note_service(
    notes_repo: NotesRepository = Depends(get_notes_repository),
) -> NoteService:
    """Get note service instance."""
    return NoteService(notes_repo)


def get_note_generation_service() -> NoteGenerationService:
    """Get note generation service for standalone-note dictation flows.

    Also drafts note-type previews. Under the end-to-end stack the drafts
    come from its stand-in (the setting refuses to load outside
    development), so a spec sees the same draft every run. The stand-in
    answers every model, fallbacks included, so the fallback order runs
    there as it does against real providers.
    """
    return note_generation_service()


def get_appointment_repository(
    _ctx: TenantContext = Depends(get_tenant_context),
) -> AppointmentRepository:
    """Get appointment repository scoped to the tenant's database."""
    return _appt_repo_factory()


def get_appointment_type_repository(
    _ctx: TenantContext = Depends(get_tenant_context),
) -> AppointmentTypeRepository:
    """Get appointment type repository scoped to the tenant's database.

    Used so a place of service coded with the note teaches the visit's type,
    the same as one entered on the appointment.
    """
    return _appt_type_repo_factory()


def get_scheduling_service(
    repo: AppointmentRepository = Depends(get_appointment_repository),
) -> SchedulingService:
    """Get scheduling service.

    Used to write visit billing codes entered at note-creation time onto
    the same appointment record the standalone visit-edit surface writes to.
    """
    return SchedulingService(repo)


def get_audio_on_signing(ctx: TenantContext = Depends(get_tenant_context)) -> AudioOnSigning:
    """What signing does with the session's audio, by the practice's retention setting."""
    from ..db.platform_models import PracticeRow

    settings = get_settings()
    practice = get_db_session().get(PracticeRow, ctx.practice_id) if ctx.practice_id else None
    return AudioOnSigning(
        retention_days=practice.audio_retention_days if practice else None,
        session_repo=get_session_repository(),
        dictation_repo=get_session_dictation_repository(),
        storage=file_storage_from_settings(settings),
        bucket=settings.transcription_audio_bucket,
    )


def get_registry() -> NoteTypeRegistry:
    """Indirection so tests can swap the registry per-request."""
    return get_default_registry()


def _restricted_change(note: Note) -> dict[str, bool]:
    """The audit ``changes`` entry a restricted note carries, or nothing.

    Same audit actions as every other note; the flag is what lets a review
    of the log tell an author-only read from an ordinary one.
    """
    return {"restricted": True} if note.restricted else {}


def writable_note(note_id: str, user: User, note_service: NoteService) -> Note:
    """The note, once the caller's role on its client lets them write it (403 if not)."""
    try:
        note = note_service.get_note(note_id, user.id)
    except NoteNotFoundError as exc:
        raise NotFoundError("Note not found", {"note_id": note_id}) from exc
    for_client(user, note.patient_id).require_note_write(note)
    return note


def _refuse_imported(
    note_id: str, user: User, note_service: NoteService, sessions: TherapySessionRepository
) -> None:
    """409 for an imported note: it is never signed, unlocked or added to here."""
    refuse_imported_note(note_service.get_note(note_id, user.id), sessions, user.id)


def get_worker_note_service() -> NoteService:
    """NoteService for the off-request Cloud Tasks worker.

    Built from the raw repository factory — NOT the ``get_tenant_context``-
    scoped ``get_note_service`` above. The worker authenticates as the
    Cloud-Tasks service account, which has no Firebase user session, so it
    must not depend on ``get_tenant_context``. The route handler arms the
    request-scoped DB session's tenant schema (resolved from the job's
    ``user_id``) before this service's repository does any reads or writes —
    same pattern as ``sessions.get_worker_session_service``.
    """
    return NoteService(_notes_repo_factory())


def get_worker_patient_repository() -> PatientRepository:
    """PatientRepository for the off-request Cloud Tasks worker (see get_worker_note_service)."""
    return _patient_repo_factory()


def get_worker_problem_repository() -> PatientProblemRepository:
    """The problem list, for the same worker: the chart a draft is written against."""
    return _problem_repo_factory()


def get_worker_medication_repository() -> MedicationRepository:
    """The medication list, for the same worker."""
    return _medication_repo_factory()


def get_worker_proposal_step() -> ChartProposalStep:
    """The chart-proposal step after a draft, for the worker (it arms its own tenant)."""
    return ChartProposalStep(
        _proposal_repo_factory(),
        _history_repo_factory(),
        _medication_repo_factory(),
        worker_people_term_lookup(),
    )


def get_worker_history_repository() -> ChartHistoryRepository:
    """Chart history, for the same worker."""
    return _history_repo_factory()


@router.get("/{note_id}")
def get_note(
    note_id: str,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    note_service: NoteService = Depends(get_note_service),
    sessions: TherapySessionRepository = Depends(get_therapy_session_repository),
    audit: AuditService = Depends(get_audit_service),
) -> NoteResponse:
    """Fetch a single note by id."""
    try:
        note = note_service.get_note(note_id, user.id)
    except NoteNotFoundError as exc:
        raise NotFoundError("Note not found", {"note_id": note_id}) from exc
    imported = note.id in imported_note_ids([note], sessions, user.id)

    audit.log_note_action(
        action=AuditAction.SESSION_VIEWED,
        user=user,
        request=http_request,
        note_id=note.id,
        patient_id=note.patient_id,
        session_id=note.session_id,
        changes=_restricted_change(note) or None,
    )
    return NoteResponse.from_note(note, imported=imported)


@router.patch("/{note_id}")
def update_note(
    note_id: str,
    http_request: Request,
    request: UpdateNoteEditsRequest,
    user: User = Depends(require_baa_acceptance),
    note_service: NoteService = Depends(get_note_service),
    patients: PatientRepository = Depends(get_patient_repository),
    proposal_step: ChartProposalStep = Depends(get_chart_proposal_step),
    registry: NoteTypeRegistry = Depends(get_registry),
    audit: AuditService = Depends(get_audit_service),
) -> NoteResponse:
    """Persist clinician edits to a note's content, and what they now propose for the chart."""
    writable_note(note_id, user, note_service)
    try:
        note = note_service.update_note_edits(note_id, request.content_edited, user.id)
    except NoteNotFoundError as exc:
        raise NotFoundError("Note not found", {"note_id": note_id}) from exc
    _refresh_chart_proposals(note, user, patients, proposal_step, registry)

    audit.log_note_action(
        action=AuditAction.SESSION_UPDATED,
        user=user,
        request=http_request,
        note_id=note.id,
        patient_id=note.patient_id,
        session_id=note.session_id,
        changes={"changed_fields": ["content_edited"], **_restricted_change(note)},
    )
    return NoteResponse.from_note(note)


def _refresh_chart_proposals(
    note: Note,
    user: User,
    patients: PatientRepository,
    step: ChartProposalStep,
    registry: NoteTypeRegistry,
) -> None:
    """What the note's own text proposes for the chart, after an edit to it is saved."""
    try:
        definition: NoteTypeDefinition | None = registry.get(note.note_type, note.note_type_version)
    except KeyError:
        definition = None
    patient = patients.get(note.patient_id, user.id)
    if patient is not None and refreshes_on_edit(definition):
        step.edited(
            note, definition, patient, as_shown(note.note_type, note.content, note.content_edited)
        )


@router.post("/{note_id}/finalize")
def finalize_note(
    note_id: str,
    http_request: Request,
    request: FinalizeNoteRequest,
    user: User = Depends(require_baa_acceptance),
    note_service: NoteService = Depends(get_note_service),
    sessions: TherapySessionRepository = Depends(get_therapy_session_repository),
    audit: AuditService = Depends(get_audit_service),
    audio_on_signing: AudioOnSigning = Depends(get_audio_on_signing),
) -> NoteResponse:
    """Finalize a note — record quality rating + finalized_at."""
    writable_note(note_id, user, note_service)
    try:
        _refuse_imported(note_id, user, note_service, sessions)
        note = note_service.finalize_note(
            note_id,
            quality_rating=request.quality_rating,
            quality_rating_reason=request.quality_rating_reason,
            quality_rating_sections=(
                [s.value for s in request.quality_rating_sections]
                if request.quality_rating_sections
                else None
            ),
            user_id=user.id,
        )
    except NoteNotFoundError as exc:
        raise NotFoundError("Note not found", {"note_id": note_id}) from exc
    except NoteAlreadyFinalizedError as exc:
        raise ConflictError(
            "Note is already finalized",
            {"note_id": note_id},
            code="NOTE_ALREADY_FINALIZED",
        ) from exc

    audit.log_note_action(
        action=AuditAction.SESSION_FINALIZED,
        user=user,
        request=http_request,
        note_id=note.id,
        patient_id=note.patient_id,
        session_id=note.session_id,
        changes={"quality_rating": request.quality_rating},
    )
    audio_on_signing.after_signing(note, user, http_request, audit)
    return NoteResponse.from_note(note)


def _signing_record(
    note: Note, versions: list[NoteSignature], addenda: list[NoteAddendum]
) -> NoteSigningRecordResponse:
    current = current_signature(note, versions)
    return NoteSigningRecordResponse(
        note_id=note.id,
        finalized_at=note.finalized_at,
        signature=NoteSignatureResponse.from_signature(current) if current else None,
        versions=[NoteSignatureResponse.from_signature(v) for v in versions],
        addenda=[NoteAddendumResponse.from_addendum(a) for a in addenda],
    )


@router.get("/{note_id}/signing")
def get_note_signing(
    note_id: str,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    note_service: NoteService = Depends(get_note_service),
    audit: AuditService = Depends(get_audit_service),
) -> NoteSigningRecordResponse:
    """The note's signature, its signed versions and its addenda."""
    note, versions, addenda = note_service.get_signing_record(note_id, user.id)
    audit.log_note_action(
        action=AuditAction.SESSION_VIEWED,
        user=user,
        request=http_request,
        note_id=note.id,
        patient_id=note.patient_id,
        session_id=note.session_id,
        changes=_restricted_change(note) or None,
    )
    return _signing_record(note, versions, addenda)


@router.post("/{note_id}/sign")
def sign_note(
    note_id: str,
    http_request: Request,
    request: SignNoteRequest,
    user: User = Depends(require_baa_acceptance),
    note_service: NoteService = Depends(get_note_service),
    sessions: TherapySessionRepository = Depends(get_therapy_session_repository),
    audit: AuditService = Depends(get_audit_service),
    audio_on_signing: AudioOnSigning = Depends(get_audio_on_signing),
) -> NoteResponse:
    """Sign and lock a note with the name and credentials entered."""
    writable_note(note_id, user, note_service)
    _refuse_imported(note_id, user, note_service, sessions)
    note, signature = note_service.sign_note(
        note_id,
        signer_name=request.signer_name,
        signer_credentials=request.signer_credentials,
        quality_rating=request.quality_rating,
        quality_rating_reason=request.quality_rating_reason,
        quality_rating_sections=(
            [s.value for s in request.quality_rating_sections]
            if request.quality_rating_sections
            else None
        ),
        user_id=user.id,
    )
    audit.log_note_action(
        action=AuditAction.NOTE_SIGNED,
        user=user,
        request=http_request,
        note_id=note.id,
        patient_id=note.patient_id,
        session_id=note.session_id,
        changes={
            "signature_id": signature.id,
            "version": signature.version,
            **_restricted_change(note),
        },
    )
    audio_on_signing.after_signing(note, user, http_request, audit)
    return NoteResponse.from_note(note)


@router.post("/{note_id}/unlock")
def unlock_note(
    note_id: str,
    http_request: Request,
    request: UnlockNoteRequest,
    user: User = Depends(require_baa_acceptance),
    note_service: NoteService = Depends(get_note_service),
    sessions: TherapySessionRepository = Depends(get_therapy_session_repository),
    audit: AuditService = Depends(get_audit_service),
) -> NoteResponse:
    """Unlock a signed note to correct an error; the reason is required.

    The audit row names the superseded version; the reason itself is kept
    on that version, not in the log.
    """
    writable_note(note_id, user, note_service)
    _refuse_imported(note_id, user, note_service, sessions)
    note, superseded = note_service.unlock_note(note_id, reason=request.reason, user_id=user.id)
    audit.log_note_action(
        action=AuditAction.NOTE_UNLOCKED,
        user=user,
        request=http_request,
        note_id=note.id,
        patient_id=note.patient_id,
        session_id=note.session_id,
        changes={
            "signature_id": superseded.id,
            "version": superseded.version,
            **_restricted_change(note),
        },
    )
    return NoteResponse.from_note(note)


@router.post("/{note_id}/addenda", status_code=status.HTTP_201_CREATED)
def add_note_addendum(
    note_id: str,
    http_request: Request,
    request: CreateNoteAddendumRequest,
    user: User = Depends(require_baa_acceptance),
    note_service: NoteService = Depends(get_note_service),
    sessions: TherapySessionRepository = Depends(get_therapy_session_repository),
    audit: AuditService = Depends(get_audit_service),
    audio_on_signing: AudioOnSigning = Depends(get_audio_on_signing),
) -> NoteAddendumResponse:
    """Add a signed addendum to a locked note.

    ``dictation_id`` names the dictation the addendum was drafted from; the
    dictation then stops offering its draft.
    """
    writable_note(note_id, user, note_service)
    _refuse_imported(note_id, user, note_service, sessions)
    dictation_repo = get_session_dictation_repository() if request.dictation_id else None
    if dictation_repo is not None and request.dictation_id is not None:
        awaiting_addendum(dictation_repo, request.dictation_id, note_id)
    note, addendum = note_service.add_addendum(
        note_id,
        text=request.text,
        signer_name=request.signer_name,
        signer_credentials=request.signer_credentials,
        user_id=user.id,
    )
    if dictation_repo is not None and request.dictation_id is not None:
        dictation_repo.link_addendum(request.dictation_id, addendum.id)
    audit.log_note_action(
        action=AuditAction.NOTE_ADDENDUM_ADDED,
        user=user,
        request=http_request,
        note_id=note.id,
        patient_id=note.patient_id,
        session_id=note.session_id,
        changes={
            "addendum_id": addendum.id,
            **({"dictation_id": request.dictation_id} if request.dictation_id else {}),
            **_restricted_change(note),
        },
    )
    # A clip dictated after signing became this addendum; it goes now too.
    audio_on_signing.after_signing(note, user, http_request, audit)
    return NoteAddendumResponse.from_addendum(addendum)


@patient_notes_router.get(
    "/{patient_id}/notes",
    response_model=PatientNotesListResponse,
)
def list_patient_notes(
    patient_id: str,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    note_service: NoteService = Depends(get_note_service),
    patient_repo: PatientRepository = Depends(get_patient_repository),
    sessions: TherapySessionRepository = Depends(get_therapy_session_repository),
    audit: AuditService = Depends(get_audit_service),
) -> PatientNotesListResponse:
    """List all notes (session-bound + standalone) for a patient."""
    patient = patient_repo.get(patient_id, user.id)
    if patient is None:
        raise NotFoundError("Patient not found", {"patient_id": patient_id})

    notes = note_service.list_notes_for_patient(patient.id, user.id)
    notes.sort(
        key=lambda n: n.finalized_at or n.created_at,
        reverse=True,
    )
    # This endpoint returns the full SOAP body of every note for the patient,
    # so it is a bulk per-record content read. Emit one note-scoped viewed
    # event per note (resource_type=session, the clinical-artifact family) so
    # the audit-of-record is consistent with how single notes are surfaced via
    # the session detail view. The read-coalescing gate keeps repeats cheap;
    # the batch writes the patient's rows in one trip.
    with audit.batched():
        for n in notes:
            audit.log_note_action(
                action=AuditAction.SESSION_VIEWED,
                user=user,
                request=http_request,
                note_id=n.id,
                patient_id=patient.id,
                session_id=n.session_id,
                changes=_restricted_change(n) or None,
            )
    imported = imported_note_ids(notes, sessions, user.id)
    response = PatientNotesListResponse(
        data=[NoteResponse.from_note(n, imported=n.id in imported) for n in notes],
        total=len(notes),
    )
    # Last query done and the response built: give the connection back
    # before serialization rather than holding it idle until teardown.
    release_db_connection()
    return response


@patient_notes_router.post(
    "/{patient_id}/notes",
    status_code=status.HTTP_201_CREATED,
    response_model=NoteResponse,
)
def create_standalone_note(
    patient_id: str,
    http_request: Request,
    http_response: Response,
    request: CreateStandaloneNoteRequest,
    user: User = Depends(require_baa_acceptance),
    note_service: NoteService = Depends(get_note_service),
    patient_repo: PatientRepository = Depends(get_patient_repository),
    registry: NoteTypeRegistry = Depends(get_registry),
    authorizer: NoteTypeAuthorizer = Depends(get_note_type_authorizer),
    scheduling_service: SchedulingService = Depends(get_scheduling_service),
    type_repo: AppointmentTypeRepository = Depends(get_appointment_type_repository),
    problems: ProblemService = Depends(get_problem_service),
    proposal_step: ChartProposalStep = Depends(get_chart_proposal_step),
    audit: AuditService = Depends(get_audit_service),
) -> NoteResponse:
    """Create a patient-owned note with no associated recording session.

    This is the original pa-0nx feature: clinicians may author a note
    without ever recording or transcribing a session. If a dictation
    transcript is provided, the note skeleton is persisted as
    ``processing`` and returned with ``202`` — the same generation
    pipeline used by the session-upload path runs off-request on a Cloud
    Tasks worker (``/api/internal/jobs/generate-standalone-note``); poll
    ``GET /api/notes/{id}`` for ``status``. With no dictation, the note is
    stored (``201``) for the clinician to fill via PATCH: it has no draft, and
    starts as the clinician's copy with the fields a draft prints from the
    chart and the entered values already in them (``_from_chart``).

    If ``appointment_id`` and any billing-code field are supplied, this is
    also where a clinician codes the visit — the primary coding surface,
    since the session duration and clinical picture are both on screen
    here. The codes are written to the appointment, not the note; omitting
    them leaves the visit's codes exactly as they were, except that a visit
    with no diagnosis codes yet takes the active problems' codes.
    """
    if not registry.has(request.note_type):
        raise BadRequestError(
            f"Note type {request.note_type!r} is not registered",
            {"note_type": request.note_type},
            code="UNKNOWN_NOTE_TYPE",
        )

    definition = registry.get(request.note_type)
    if definition.context != "session":
        raise BadRequestError(
            (
                f"Note type {request.note_type!r} has context "
                f"{definition.context!r}; only 'session'-context types "
                "may be created via this endpoint"
            ),
            {"note_type": request.note_type, "context": definition.context},
            code="NOTE_CONTEXT_NOT_ALLOWED",
        )

    if not authorizer.is_allowed(user, request.note_type):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Note type {request.note_type!r} not allowed for this subscription",
        )

    # A restricted type is written by hand. Refused here, before a row
    # exists, so nothing is queued and no model is ever asked.
    if definition.restricted and request.dictation_transcript is not None:
        raise BadRequestError(
            f"Note type {request.note_type!r} is written by hand, not generated",
            {"note_type": request.note_type},
            code="NOTE_TYPE_RESTRICTED",
        )

    patient = patient_repo.get(patient_id, user.id)
    if patient is None:
        raise NotFoundError("Patient not found", {"patient_id": patient_id})

    appointment: Appointment | None = None
    if request.appointment_id is not None:
        try:
            appointment = scheduling_service.get_appointment(request.appointment_id, user.id)
        except AppointmentNotFoundError as exc:
            raise NotFoundError(
                "Appointment not found", {"appointment_id": request.appointment_id}
            ) from exc
        if appointment.patient_id != patient.id:
            raise BadRequestError(
                "Appointment does not belong to this patient",
                {"appointment_id": request.appointment_id},
            )

    try:
        note_inputs = validate_note_inputs(definition, request.note_inputs)
    except ValueError as exc:
        raise BadRequestError(
            str(exc), {"note_type": request.note_type}, code="INVALID_NOTE_INPUTS"
        ) from exc

    content_edited = (
        _from_chart(definition, patient, user.id, note_inputs, problems, proposal_step)
        if request.dictation_transcript is None and request.content_edited is None
        else request.content_edited
    )

    note = note_service.create_standalone_note(
        patient_id=patient.id,
        note_type=request.note_type,
        content=None,
        content_edited=content_edited,
        status="processing" if request.dictation_transcript is not None else "complete",
        user_id=user.id,
        note_type_version=definition.version,
        note_inputs=note_inputs or None,
    )

    audit.log_note_action(
        action=AuditAction.SESSION_CREATED,
        user=user,
        request=http_request,
        note_id=note.id,
        patient_id=note.patient_id,
        session_id=None,
        changes={"note_type": note.note_type, "standalone": True, **_restricted_change(note)},
    )

    if request.dictation_transcript is not None:
        enqueue(
            get_settings().soap_generation_task_queue,
            "/api/internal/jobs/generate-standalone-note",
            {
                "note_id": note.id,
                "user_id": user.id,
                "note_type": note.note_type,
                "transcript": {
                    "format": request.dictation_transcript.format.value,
                    "content": request.dictation_transcript.content,
                },
            },
            dedup_key=note.id,
        )
        http_response.status_code = status.HTTP_202_ACCEPTED

    if appointment is not None:
        visit_codes = _visit_codes(request, appointment, problems)
        if visit_codes:
            _code_the_visit(
                appointment, visit_codes, user, http_request, scheduling_service, type_repo, audit
            )

    return NoteResponse.from_note(note)


def _code_the_visit(
    appointment: Appointment,
    visit_codes: dict[str, Any],
    user: User,
    http_request: Request,
    scheduling_service: SchedulingService,
    type_repo: AppointmentTypeRepository,
    audit: AuditService,
) -> None:
    """Write the codes entered with a note onto the visit it documents.

    A place of service coded here teaches the visit's type, the same as one
    entered on the appointment (``remember_place``).
    """
    coded = scheduling_service.update_appointment(appointment.id, user.id, **visit_codes)
    if "place_of_service" in visit_codes:
        remember_place(type_repo, user.id, coded)
    audit.log_appointment_action(
        AuditAction.APPOINTMENT_UPDATED,
        user,
        http_request,
        appointment.id,
        patient_id=appointment.patient_id,
        changes={"changed_fields": sorted(visit_codes.keys())},
    )


def _from_chart(
    definition: NoteTypeDefinition,
    patient: Patient,
    user_id: str,
    inputs: Mapping[str, str],
    problems: ProblemService,
    proposal_step: ChartProposalStep,
) -> dict[str, Any] | None:
    """What a note written by hand opens with: the fields code writes in a draft.

    Kept as the clinician's copy, not as content, because no draft was written:
    the note still reads as written by hand, and every field stays editable. No
    model is asked. ``None`` when the type prints nothing, or nothing is there.
    """
    if not rendered_fields(definition):
        return None
    chart = proposal_step.chart(patient, user_id, problems.problems(patient.id))
    return compose_from_chart(definition, chart, inputs) or None


def _visit_codes(
    request: CreateStandaloneNoteRequest, appointment: Appointment, problems: ProblemService
) -> dict[str, Any]:
    """The billing-code fields to write to the visit this note documents.

    A visit with no diagnosis codes yet starts from the active problems;
    codes already on the visit, or sent with the note, are the visit's own.
    """
    visit_codes = request.model_dump(
        include={
            "service_code",
            "modifiers",
            "unit_count",
            "place_of_service",
            "diagnosis_codes",
        },
        exclude_none=True,
    )
    if "diagnosis_codes" not in visit_codes and not appointment.diagnosis_codes:
        prefill = problems.visit_codes(appointment.patient_id or "")
        if prefill:
            visit_codes["diagnosis_codes"] = prefill
    return visit_codes


class GenerateStandaloneNoteJob(BaseModel):
    """Cloud Tasks payload for off-request standalone-note generation.

    The dictation transcript travels here because nothing else about the
    note persists it. No tenant schema name (it can identify a tenant);
    the worker re-resolves the schema from ``user_id`` server-side.
    """

    note_id: str
    user_id: str
    note_type: str
    transcript: TranscriptModel


def _is_final_note_generation_attempt(request: Request) -> bool:
    """Whether this is the last Cloud Tasks delivery for a standalone-note job.

    Mirrors ``sessions._is_final_soap_attempt`` — this job runs on the same
    queue (``soap_generation_task_queue``), so it shares that queue's retry
    budget.
    """
    raw = request.headers.get("X-CloudTasks-TaskRetryCount")
    try:
        retry_count = int(raw) if raw is not None else 0
    except ValueError:
        retry_count = 0
    return retry_count >= get_settings().soap_generation_max_attempts - 1


@internal_jobs_router.post(
    "/api/internal/jobs/generate-standalone-note", status_code=status.HTTP_200_OK
)
def generate_standalone_note_job(
    payload: GenerateStandaloneNoteJob,
    http_request: Request,
    _invoker: None = Depends(require_cloud_tasks_invoker),
    note_service: NoteService = Depends(get_worker_note_service),
    patient_repo: PatientRepository = Depends(get_worker_patient_repository),
    problem_repo: PatientProblemRepository = Depends(get_worker_problem_repository),
    medication_repo: MedicationRepository = Depends(get_worker_medication_repository),
    history_repo: ChartHistoryRepository = Depends(get_worker_history_repository),
    proposal_step: ChartProposalStep = Depends(get_worker_proposal_step),
    note_generation_service: NoteGenerationService = Depends(get_note_generation_service),
    user_repo: UserRepository = Depends(get_user_repository),
    audit: AuditService = Depends(get_audit_service),
    registry: NoteTypeRegistry = Depends(get_registry),
) -> dict[str, str]:
    """Worker: generate content for a ``processing`` standalone note.

    Mirrors ``sessions.generate_soap_job``. Invoked only by Cloud Tasks
    (service-account OIDC, enforced by ``require_cloud_tasks_invoker``), so
    it scopes itself to the job's tenant from ``user_id`` before touching
    any tenant-scoped row, and runs the LLM off the create-note request
    thread.

    Answers ``200`` once the job is accounted for — a success, the
    non-retryable outcomes (unknown tenant, vanished note/patient), and a
    recorded *deterministic* generation failure (the note is durably marked
    ``failed``). A *transient* failure (e.g. an LLM 429) instead returns
    ``503`` so the queue retries with backoff, until the final attempt — at
    which point it is recorded as ``failed`` and answered ``200``.
    """
    schema = resolve_tenant_schema_for_user(payload.user_id)
    if schema is None:
        logger.warning(
            "generate-standalone-note job: no active tenant for user %s — dropping (non-retryable)",
            payload.user_id,
        )
        return {"status": "unknown_tenant"}

    db_session = get_db_session()
    set_tenant_schema(db_session, schema)
    arm_current_user_id(db_session, payload.user_id)

    try:
        note = note_service.get_note(payload.note_id, payload.user_id)
    except NoteNotFoundError:
        logger.warning(
            "generate-standalone-note job: note %s not found — dropping (non-retryable)",
            payload.note_id,
        )
        return {"status": "not_found"}

    patient = patient_repo.get(note.patient_id, payload.user_id)
    if patient is None:
        logger.warning(
            "generate-standalone-note job: patient not found for note %s — dropping "
            "(non-retryable)",
            payload.note_id,
        )
        return {"status": "not_found"}

    transcript = Transcript(
        format=payload.transcript.format.value,
        content=payload.transcript.content,
    )
    # Resolved before the release below: a practice-defined type is read
    # from the database. An unknown key is left for generation to raise.
    try:
        definition: NoteTypeDefinition | None = registry.get(payload.note_type)
    except KeyError:
        definition = None
    chart = chart_context_for(
        patient,
        problem_repo.list_by_patient(patient.id),
        medication_repo.list_by_patient(patient.id, payload.user_id),
        history_repo.entries(patient.id),
        person=proposal_step.person(payload.user_id),
    )
    # Release the pooled connection before the multi-second LLM call — same
    # seam ``upload_session`` and the old inline dictation path used.
    release_db_connection()
    try:
        generated = note_generation_service.generate_note(
            payload.note_type,
            transcript,
            patient,
            utc_now(),
            inputs=note.note_inputs,
            definition=definition,
            chart=chart,
        )
    except TransientNoteGenerationError:
        if not _is_final_note_generation_attempt(http_request):
            logger.warning(
                "generate-standalone-note job: transient failure for note %s — retrying via queue",
                payload.note_id,
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Note generation temporarily unavailable; retrying.",
            ) from None
        logger.warning(
            "generate-standalone-note job: transient failure for note %s on the final "
            "attempt; marking failed",
            payload.note_id,
        )
        note_service.fail_generation(payload.note_id, payload.user_id)
        return {"status": "failed"}
    except (ValueError, KeyError):
        logger.exception(
            "generate-standalone-note job: generation failed for note %s", payload.note_id
        )
        note_service.fail_generation(payload.note_id, payload.user_id)
        return {"status": "failed"}

    drafted = proposal_step.draft(note_generation_service, definition, chart, transcript, generated)
    note = note_service.complete_generation(
        payload.note_id,
        generated.content,
        payload.user_id,
        note_type_version=generated.note_type_version,
    )
    proposal_step.store(note, definition, chart, drafted, generated.content)

    owner = user_repo.get(payload.user_id)
    if owner is not None:
        audit.log_note_action(
            action=AuditAction.SESSION_NOTE_GENERATED,
            user=owner,
            request=http_request,
            note_id=note.id,
            patient_id=note.patient_id,
            session_id=None,
        )
    else:
        logger.warning(
            "generate-standalone-note job: owner %s not found for audit on note %s",
            payload.user_id,
            note.id,
        )
    return {"status": "ok"}
