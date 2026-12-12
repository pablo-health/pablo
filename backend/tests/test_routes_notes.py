# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""HTTP-level tests for /api/notes (pa-0nx.2 + pa-0nx.3)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import pytest
from app.chart_history.dependencies import get_chart_history_repository
from app.chart_history.service import ChartHistoryService
from app.chart_proposals.dependencies import get_proposal_medication_repository
from app.chart_proposals.step import ChartProposalStep
from app.main import app
from app.medications.schemas import CreateMedicationRequest
from app.medications.service import MedicationService
from app.models import Note, Patient, Transcript, TranscriptModel, User
from app.models.audit import AuditAction
from app.models.enums import TranscriptFormat
from app.notes import (
    NoteTypeAuthorizer,
    NoteTypeDefinition,
    get_default_registry,
    get_note_type_authorizer,
)
from app.notes.chart_context import ChartMedication
from app.problems.schemas import AddProblemRequest
from app.problems.service import ProblemService
from app.repositories import (
    InMemoryChartHistoryRepository,
    InMemoryChartProposalRepository,
    InMemoryMedicationRepository,
    InMemoryNotesRepository,
    InMemoryPatientProblemRepository,
    InMemoryPatientRepository,
)
from app.routes import notes as notes_routes
from app.routes.notes import (
    GenerateStandaloneNoteJob,
    generate_standalone_note_job,
)
from app.routes.notes import (
    get_appointment_type_repository as get_notes_appointment_type_repository,
)
from app.routes.notes import (
    get_notes_repository as get_notes_route_notes_repository,
)
from app.routes.notes import (
    get_scheduling_service as get_notes_scheduling_service,
)
from app.routes.scheduling import (
    get_scheduling_service as get_appointments_scheduling_service,
)
from app.routes.sessions import (
    get_notes_repository as get_sessions_notes_repository,
)
from app.scheduling_engine.models.appointment import Appointment
from app.scheduling_engine.models.appointment_type import AppointmentType
from app.scheduling_engine.repositories.appointment import InMemoryAppointmentRepository
from app.scheduling_engine.repositories.appointment_type import (
    InMemoryAppointmentTypeRepository,
)
from app.scheduling_engine.services.scheduling import SchedulingService
from app.services import (
    GeneratedNote,
    NoteGenerationService,
    NoteService,
    RegistryNoteGenerationService,
)
from app.services.note_generation_service import TransientNoteGenerationError
from fastapi import HTTPException
from fastapi.testclient import TestClient  # noqa: TC002 — runtime fixture type

from tests.patient_seeds import seed_patient

from .conftest import audited_entries

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from app.notes.chart_context import ChartContext
    from app.services import AuditService

_SOAP: dict[str, Any] = {
    "subjective": "S",
    "objective": "O",
    "assessment": "A",
    "plan": "P",
}


def _seed_note(notes_repo: InMemoryNotesRepository, *, finalized: bool = False) -> Note:
    now = datetime.now(UTC)
    note = Note(
        id=str(uuid.uuid4()),
        patient_id="patient-1",
        session_id=str(uuid.uuid4()),
        note_type="soap",
        content=_SOAP,
        created_at=now,
        updated_at=now,
    )
    if finalized:
        note.finalized_at = now
        note.quality_rating = 4
    return notes_repo.add(note)


class TestGetNote:
    def test_returns_note_when_found(
        self, client: TestClient, mock_notes_repo: InMemoryNotesRepository
    ) -> None:
        note = _seed_note(mock_notes_repo)
        response = client.get(f"/api/notes/{note.id}")
        assert response.status_code == 200
        body = response.json()
        assert body["id"] == note.id
        assert body["session_id"] == note.session_id
        assert body["content"] == _SOAP

    def test_returns_404_when_missing(self, client: TestClient) -> None:
        response = client.get("/api/notes/does-not-exist")
        assert response.status_code == 404


class TestUpdateNote:
    def test_persists_edit_roundtrip(
        self, client: TestClient, mock_notes_repo: InMemoryNotesRepository
    ) -> None:
        note = _seed_note(mock_notes_repo)
        edited = {**_SOAP, "subjective": "edited"}

        response = client.patch(
            f"/api/notes/{note.id}",
            json={"content_edited": edited},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["content_edited"] == edited

        # And it's persisted on the next read.
        followup = client.get(f"/api/notes/{note.id}")
        assert followup.status_code == 200
        assert followup.json()["content_edited"] == edited

    def test_returns_404_when_missing(self, client: TestClient) -> None:
        response = client.patch("/api/notes/missing", json={"content_edited": _SOAP})
        assert response.status_code == 404


class TestFinalizeNote:
    def test_finalizes_with_quality_rating(
        self, client: TestClient, mock_notes_repo: InMemoryNotesRepository
    ) -> None:
        note = _seed_note(mock_notes_repo)
        response = client.post(
            f"/api/notes/{note.id}/finalize",
            json={"quality_rating": 4, "quality_rating_reason": "Good"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["quality_rating"] == 4
        assert body["finalized_at"] is not None

    def test_returns_409_on_double_finalize(
        self, client: TestClient, mock_notes_repo: InMemoryNotesRepository
    ) -> None:
        note = _seed_note(mock_notes_repo, finalized=True)
        response = client.post(
            f"/api/notes/{note.id}/finalize",
            json={"quality_rating": 4},
        )
        assert response.status_code == 409

    def test_finalizes_manual_note_without_quality_rating(
        self, client: TestClient, mock_notes_repo: InMemoryNotesRepository
    ) -> None:
        # Manual standalone notes (no AI draft, no recording) have
        # nothing for the clinician to score, so the rating is optional.
        note = _seed_note(mock_notes_repo)
        response = client.post(f"/api/notes/{note.id}/finalize", json={})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["quality_rating"] is None
        assert body["finalized_at"] is not None


def _proposal_step() -> ChartProposalStep:
    return ChartProposalStep(InMemoryChartProposalRepository(), InMemoryChartHistoryRepository())


class _StubGenerator(NoteGenerationService):
    """Deterministic stub that records its call args."""

    def __init__(self, content: dict[str, Any]) -> None:
        self.content = content
        self.last_call: dict[str, Any] | None = None

    def generate_note(
        self,
        note_type: str,
        transcript: Transcript,
        patient: Patient,
        session_date: datetime,
        inputs: Mapping[str, str] | None = None,
        definition: NoteTypeDefinition | None = None,
        client_present_end_seconds: float | None = None,
        chart: ChartContext | None = None,
    ) -> GeneratedNote:
        self.last_call = {
            "note_type": note_type,
            "transcript": transcript,
            "patient": patient,
            "session_date": session_date,
            "inputs": inputs,
            "chart": chart,
        }
        return GeneratedNote(note_type=note_type, content=self.content)


class TestCreateStandaloneNote:
    def test_creates_note_without_dictation(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_notes_repo: InMemoryNotesRepository,
        mock_user_id: str,
    ) -> None:
        patient = seed_patient(mock_repo, mock_user_id)

        response = client.post(
            f"/api/patients/{patient.id}/notes",
            json={"note_type": "soap"},
        )

        assert response.status_code == 201
        body = response.json()
        assert body["patient_id"] == patient.id
        assert body["session_id"] is None
        assert body["note_type"] == "soap"
        assert body["content"] is None
        assert body["content_edited"] is None

        stored = mock_notes_repo.list_by_patient(patient.id)
        assert len(stored) == 1
        assert stored[0].session_id is None
        assert stored[0].content is None

    def test_creates_note_with_dictation_returns_202_processing_and_enqueues(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_notes_repo: InMemoryNotesRepository,
        mock_user_id: str,
    ) -> None:
        patient = seed_patient(mock_repo, mock_user_id)

        with patch("app.routes.notes.enqueue") as mock_enqueue:
            response = client.post(
                f"/api/patients/{patient.id}/notes",
                json={
                    "note_type": "narrative",
                    "dictation_transcript": {
                        "format": "txt",
                        "content": "Client reported...",
                    },
                },
            )

        assert response.status_code == 202, response.text
        body = response.json()
        assert body["status"] == "processing"
        assert body["content"] is None
        assert body["session_id"] is None

        stored = mock_notes_repo.list_by_patient(patient.id)
        assert len(stored) == 1
        assert stored[0].status == "processing"
        assert stored[0].content is None

        mock_enqueue.assert_called_once_with(
            "pablo-soap-generation",
            "/api/internal/jobs/generate-standalone-note",
            {
                "note_id": body["id"],
                "user_id": mock_user_id,
                "note_type": "narrative",
                "transcript": {"format": "txt", "content": "Client reported..."},
            },
            dedup_key=body["id"],
        )

    def test_creates_note_without_dictation_enqueues_nothing(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_user_id: str,
    ) -> None:
        patient = seed_patient(mock_repo, mock_user_id)

        with patch("app.routes.notes.enqueue") as mock_enqueue:
            response = client.post(
                f"/api/patients/{patient.id}/notes",
                json={"note_type": "soap"},
            )

        assert response.status_code == 201
        assert response.json()["status"] == "complete"
        mock_enqueue.assert_not_called()

    def test_psychotherapy_note_is_created_empty_restricted_and_authored(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_notes_repo: InMemoryNotesRepository,
        mock_user_id: str,
    ) -> None:
        patient = seed_patient(mock_repo, mock_user_id)

        response = client.post(
            f"/api/patients/{patient.id}/notes",
            json={"note_type": "psychotherapy"},
        )

        assert response.status_code == 201, response.text
        body = response.json()
        assert body["restricted"] is True
        assert body["author_user_id"] == mock_user_id
        assert body["session_id"] is None
        assert body["status"] == "complete"

    def test_dictating_into_a_psychotherapy_note_is_refused_before_anything_runs(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_notes_repo: InMemoryNotesRepository,
        mock_user_id: str,
    ) -> None:
        """A restricted note is written by hand: no row, no queue entry, and
        nothing for a model to be asked."""
        patient = seed_patient(mock_repo, mock_user_id)
        gateway = MagicMock()

        with (
            patch("app.routes.notes.enqueue") as mock_enqueue,
            patch(
                "app.routes.notes.get_note_generation_service",
                return_value=gateway,
            ),
        ):
            response = client.post(
                f"/api/patients/{patient.id}/notes",
                json={
                    "note_type": "psychotherapy",
                    "dictation_transcript": {"format": "txt", "content": "Client reported..."},
                },
            )

        assert response.status_code == 400, response.text
        assert response.json()["error"]["code"] == "NOTE_TYPE_RESTRICTED"
        mock_enqueue.assert_not_called()
        gateway.generate_note.assert_not_called()
        assert mock_notes_repo.list_by_patient(patient.id) == []

    def test_unknown_note_type_returns_400(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_user_id: str,
    ) -> None:
        patient = seed_patient(mock_repo, mock_user_id)

        response = client.post(
            f"/api/patients/{patient.id}/notes",
            json={"note_type": "not_a_note_type"},
        )

        assert response.status_code == 400
        assert response.json()["error"]["code"] == "UNKNOWN_NOTE_TYPE"

    def test_authorizer_rejection_returns_403(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_user_id: str,
    ) -> None:
        patient = seed_patient(mock_repo, mock_user_id)

        class _Deny(NoteTypeAuthorizer):
            def is_allowed(self, user, note_type):  # type: ignore[no-untyped-def]
                return False

        deny_instance = _Deny()
        app.dependency_overrides[get_note_type_authorizer] = lambda: deny_instance
        try:
            response = client.post(
                f"/api/patients/{patient.id}/notes",
                json={"note_type": "soap"},
            )
        finally:
            app.dependency_overrides.pop(get_note_type_authorizer, None)

        assert response.status_code == 403

    def test_unknown_patient_returns_404(self, client: TestClient) -> None:
        response = client.post(
            "/api/patients/does-not-exist/notes",
            json={"note_type": "soap"},
        )
        assert response.status_code == 404

    def test_accepts_initial_content_edited(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_user_id: str,
    ) -> None:
        patient = seed_patient(mock_repo, mock_user_id)
        edited = {"narrative": {"body": "Clinician started here"}}

        response = client.post(
            f"/api/patients/{patient.id}/notes",
            json={"note_type": "narrative", "content_edited": edited},
        )

        assert response.status_code == 201
        body = response.json()
        assert body["content_edited"] == edited
        assert body["content"] is None


def _job_request(retry_count: int | None = None) -> Any:
    """Fake Cloud Tasks delivery — real dict headers, since AuditService and
    ``_is_final_note_generation_attempt`` both read through ``.headers.get``
    (a MagicMock's ``.headers`` isn't dict-like and breaks both)."""
    headers = {}
    if retry_count is not None:
        headers["X-CloudTasks-TaskRetryCount"] = str(retry_count)
    return SimpleNamespace(headers=headers, client=None)


class TestGenerateStandaloneNoteJob:
    """Worker: POST /api/internal/jobs/generate-standalone-note.

    Calls the handler directly rather than through ``TestClient`` — like
    ``test_routes_passkey.TestAuthenticateFinish``, this stubs the tenant-
    resolution plumbing (``resolve_tenant_schema_for_user`` + the db arming
    calls) so the unit test stays in-memory instead of standing up a real
    platform schema. The invoker-required posture itself (401/403 without a
    Cloud Tasks OIDC token) is covered generically for every
    ``require_cloud_tasks_invoker`` route by ``test_dpop_route_coverage`` /
    ``test_route_mfa_guardrails``.
    """

    @staticmethod
    def _patch_tenant(monkeypatch: pytest.MonkeyPatch, *, schema: str | None) -> None:
        monkeypatch.setattr(notes_routes, "resolve_tenant_schema_for_user", lambda _u: schema)
        monkeypatch.setattr(notes_routes, "get_db_session", MagicMock)
        monkeypatch.setattr(notes_routes, "set_tenant_schema", lambda *_a, **_k: None)
        monkeypatch.setattr(notes_routes, "arm_current_user_id", lambda *_a, **_k: None)

    def test_completes_note_and_audits_generation(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mock_repo: InMemoryPatientRepository,
        mock_notes_repo: InMemoryNotesRepository,
        mock_user_repo: Any,
        mock_user: User,
        mock_user_id: str,
    ) -> None:
        self._patch_tenant(monkeypatch, schema="practice_x")
        mock_user_repo.update(mock_user)
        patient = seed_patient(mock_repo, mock_user_id)
        note_service = NoteService(mock_notes_repo)
        note = note_service.create_standalone_note(
            patient_id=patient.id,
            note_type="narrative",
            status="processing",
            user_id=mock_user_id,
        )
        generated_content = {"subjective": {"chief_complaint": "Generated content"}}
        stub = _StubGenerator(generated_content)
        audit = MagicMock()
        problems = InMemoryPatientProblemRepository()
        ProblemService(problems).add(
            patient.id,
            mock_user_id,
            AddProblemRequest(label="Generalized anxiety disorder", icd10_code="F41.1"),
        )
        history = InMemoryChartHistoryRepository()
        ChartHistoryService(history).set(
            patient.id, "trauma_history", mock_user_id, "Denies a history of trauma."
        )
        medications = InMemoryMedicationRepository()
        medications.grant_access(patient.id, mock_user_id)
        medication_service = MedicationService(medications)
        medication_service.create(
            patient.id,
            mock_user_id,
            CreateMedicationRequest(
                drug_name="Sertraline", dose="100 mg", frequency="every morning"
            ),
        )
        medication_service.create(
            patient.id,
            mock_user_id,
            CreateMedicationRequest(drug_name="Hydroxyzine", dose="25 mg", status="discontinued"),
        )

        result = generate_standalone_note_job(
            GenerateStandaloneNoteJob(
                note_id=note.id,
                user_id=mock_user_id,
                note_type="narrative",
                transcript=TranscriptModel(
                    format=TranscriptFormat.TXT, content="Client reported..."
                ),
            ),
            _job_request(),
            note_service=note_service,
            patient_repo=mock_repo,
            problem_repo=problems,
            medication_repo=medications,
            history_repo=history,
            proposal_step=_proposal_step(),
            note_generation_service=stub,
            user_repo=mock_user_repo,
            audit=audit,
            registry=get_default_registry(),
        )

        assert result == {"status": "ok"}
        stored = note_service.get_note(note.id, mock_user_id)
        assert stored.status == "complete"
        assert stored.content == generated_content
        assert stub.last_call is not None
        assert stub.last_call["note_type"] == "narrative"
        assert stub.last_call["transcript"].content == "Client reported..."
        # The draft is written against the chart, read before generation.
        chart = stub.last_call["chart"]
        assert [(p.label, p.icd10_code) for p in chart.problems] == [
            ("Generalized anxiety disorder", "F41.1")
        ]
        assert chart.allergy_status == "not_recorded"
        # Only what the client takes now: a stopped medication is not current.
        assert chart.medications == (
            ChartMedication(name="Sertraline", dose="100 mg", frequency="every morning"),
        )
        assert [(h.key, h.text) for h in chart.history] == [
            ("trauma_history", "Denies a history of trauma.")
        ]
        audit.log_note_action.assert_called_once()
        assert audit.log_note_action.call_args.kwargs["note_id"] == note.id

    def test_deterministic_failure_marks_note_failed(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mock_repo: InMemoryPatientRepository,
        mock_notes_repo: InMemoryNotesRepository,
        mock_user_repo: Any,
        mock_user_id: str,
    ) -> None:
        self._patch_tenant(monkeypatch, schema="practice_x")
        patient = seed_patient(mock_repo, mock_user_id)
        note_service = NoteService(mock_notes_repo)
        note = note_service.create_standalone_note(
            patient_id=patient.id,
            note_type="narrative",
            status="processing",
            user_id=mock_user_id,
        )

        class _FailingGenerator(NoteGenerationService):
            def generate_note(self, note_type, transcript, patient, session_date, **_kwargs):  # type: ignore[no-untyped-def]
                raise ValueError("bad output")

        result = generate_standalone_note_job(
            GenerateStandaloneNoteJob(
                note_id=note.id,
                user_id=mock_user_id,
                note_type="narrative",
                transcript=TranscriptModel(format=TranscriptFormat.TXT, content="x"),
            ),
            _job_request(),
            note_service=note_service,
            patient_repo=mock_repo,
            problem_repo=InMemoryPatientProblemRepository(),
            medication_repo=InMemoryMedicationRepository(),
            history_repo=InMemoryChartHistoryRepository(),
            proposal_step=_proposal_step(),
            note_generation_service=_FailingGenerator(),
            user_repo=mock_user_repo,
            audit=MagicMock(),
            registry=get_default_registry(),
        )

        assert result == {"status": "failed"}
        stored = note_service.get_note(note.id, mock_user_id)
        assert stored.status == "failed"
        assert stored.content is None

    def test_transient_failure_retries_until_final_attempt(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mock_repo: InMemoryPatientRepository,
        mock_notes_repo: InMemoryNotesRepository,
        mock_user_repo: Any,
        mock_user_id: str,
    ) -> None:
        self._patch_tenant(monkeypatch, schema="practice_x")
        patient = seed_patient(mock_repo, mock_user_id)
        note_service = NoteService(mock_notes_repo)
        note = note_service.create_standalone_note(
            patient_id=patient.id,
            note_type="narrative",
            status="processing",
            user_id=mock_user_id,
        )

        class _TransientGenerator(NoteGenerationService):
            def generate_note(self, note_type, transcript, patient, session_date, **_kwargs):  # type: ignore[no-untyped-def]
                raise TransientNoteGenerationError("rate limited")

        job = GenerateStandaloneNoteJob(
            note_id=note.id,
            user_id=mock_user_id,
            note_type="narrative",
            transcript=TranscriptModel(format=TranscriptFormat.TXT, content="x"),
        )

        with pytest.raises(HTTPException) as exc:
            generate_standalone_note_job(
                job,
                _job_request(retry_count=0),
                note_service=note_service,
                patient_repo=mock_repo,
                problem_repo=InMemoryPatientProblemRepository(),
                medication_repo=InMemoryMedicationRepository(),
                history_repo=InMemoryChartHistoryRepository(),
                proposal_step=_proposal_step(),
                note_generation_service=_TransientGenerator(),
                user_repo=mock_user_repo,
                audit=MagicMock(),
                registry=get_default_registry(),
            )
        assert exc.value.status_code == 503
        assert note_service.get_note(note.id, mock_user_id).status == "processing"

        final_result = generate_standalone_note_job(
            job,
            _job_request(retry_count=99),
            note_service=note_service,
            patient_repo=mock_repo,
            problem_repo=InMemoryPatientProblemRepository(),
            medication_repo=InMemoryMedicationRepository(),
            history_repo=InMemoryChartHistoryRepository(),
            proposal_step=_proposal_step(),
            note_generation_service=_TransientGenerator(),
            user_repo=mock_user_repo,
            audit=MagicMock(),
            registry=get_default_registry(),
        )
        assert final_result == {"status": "failed"}
        assert note_service.get_note(note.id, mock_user_id).status == "failed"

    def test_unknown_tenant_is_dropped_non_retryably(
        self, monkeypatch: pytest.MonkeyPatch, mock_user_id: str
    ) -> None:
        self._patch_tenant(monkeypatch, schema=None)

        result = generate_standalone_note_job(
            GenerateStandaloneNoteJob(
                note_id="missing-note",
                user_id=mock_user_id,
                note_type="narrative",
                transcript=TranscriptModel(format=TranscriptFormat.TXT, content="x"),
            ),
            _job_request(),
            note_service=NoteService(InMemoryNotesRepository()),
            patient_repo=InMemoryPatientRepository(),
            note_generation_service=_StubGenerator({}),
            user_repo=MagicMock(),
            audit=MagicMock(),
            registry=get_default_registry(),
        )

        assert result == {"status": "unknown_tenant"}


class TestRequiresAuth:
    """All /api/notes endpoints require BAA acceptance.

    The conftest fixture overrides ``require_baa_acceptance`` so a logged-in
    user is implied; this test just smoke-checks that the dependency is
    wired (a 401 would surface as a different status).
    """

    def test_get_does_not_500(
        self, client: TestClient, mock_notes_repo: InMemoryNotesRepository
    ) -> None:
        note = _seed_note(mock_notes_repo)
        response = client.get(f"/api/notes/{note.id}")
        assert response.status_code != 500


class TestIDOR:
    """Regression tests for the cross-clinician note IDOR that motivated
    the patient_clinicians model.

    In the multi-clinician "Practice" edition (and in any tenant where
    two clinicians ever land in the same Postgres schema), clinician A
    must not be able to read, edit, finalize, or queue-for-export any
    note that belongs to clinician B's patient — even if A guesses or
    leaks B's note UUID. The conftest's ``mock_user`` is always the
    requesting user; we put the note under a *different* clinician's
    patient and assert each verb returns 404 (not 200, not 403 — 403
    would leak an existence oracle).

    These tests skip the conftest's grant_all_access shortcut by
    constructing a fresh ``InMemoryNotesRepository`` and granting only
    the foreign clinician access to the foreign patient.
    """

    @staticmethod
    def _override_notes_repo(repo: InMemoryNotesRepository) -> None:
        app.dependency_overrides[get_sessions_notes_repository] = lambda: repo
        app.dependency_overrides[get_notes_route_notes_repository] = lambda: repo

    @staticmethod
    def _cleanup_overrides() -> None:
        app.dependency_overrides.pop(get_sessions_notes_repository, None)
        app.dependency_overrides.pop(get_notes_route_notes_repository, None)

    @staticmethod
    def _seed_foreign_note(
        repo: InMemoryNotesRepository,
        *,
        finalized: bool,
    ) -> Note:
        """Add a note belonging to 'other-clinician' and grant only them access."""
        now = datetime.now(UTC)
        other_patient = "foreign-patient"
        other_clinician = "other-clinician"
        repo.grant_access(other_patient, other_clinician)

        note = Note(
            id=str(uuid.uuid4()),
            patient_id=other_patient,
            session_id=str(uuid.uuid4()),
            note_type="soap",
            content=_SOAP,
            created_at=now,
            updated_at=now,
        )
        if finalized:
            note.finalized_at = now
            note.quality_rating = 4
        return repo.add(note, other_clinician)

    def test_get_other_clinicians_note_returns_404(self, client: TestClient) -> None:
        repo = InMemoryNotesRepository()
        self._override_notes_repo(repo)
        try:
            note = self._seed_foreign_note(repo, finalized=False)
            response = client.get(f"/api/notes/{note.id}")
            # 404, not 403 — denial is indistinguishable from absence,
            # so the requester can't enumerate existing note IDs.
            assert response.status_code == 404
        finally:
            self._cleanup_overrides()

    def test_patch_other_clinicians_note_returns_404(self, client: TestClient) -> None:
        repo = InMemoryNotesRepository()
        self._override_notes_repo(repo)
        try:
            note = self._seed_foreign_note(repo, finalized=False)
            response = client.patch(
                f"/api/notes/{note.id}",
                json={"content_edited": {**_SOAP, "subjective": "forged"}},
            )
            assert response.status_code == 404
            # Defense-in-depth: confirm the underlying note was NOT mutated.
            stored = repo._notes[note.id]  # type: ignore[attr-defined]  # private read for assertion
            assert stored.content_edited is None
        finally:
            self._cleanup_overrides()

    def test_finalize_other_clinicians_note_returns_404(self, client: TestClient) -> None:
        repo = InMemoryNotesRepository()
        self._override_notes_repo(repo)
        try:
            note = self._seed_foreign_note(repo, finalized=False)
            response = client.post(
                f"/api/notes/{note.id}/finalize",
                json={"quality_rating": 5},
            )
            assert response.status_code == 404
            stored = repo._notes[note.id]  # type: ignore[attr-defined]
            assert stored.finalized_at is None
            assert stored.quality_rating is None
        finally:
            self._cleanup_overrides()


class TestListPatientNotesAudit:
    """The patient-notes list returns every note's full SOAP body, so it must
    audit a per-note view (resource_type=session, the clinical-artifact family)
    for each note returned — the same audit-of-record as the single-note read,
    kept affordable by read-coalescing.
    """

    def test_list_emits_per_note_view_audit(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_notes_repo: InMemoryNotesRepository,
        mock_audit_service: AuditService,
        mock_user_id: str,
    ) -> None:
        patient = seed_patient(mock_repo, mock_user_id, patient_id="patient-1")
        first = _seed_note(mock_notes_repo)
        second = _seed_note(mock_notes_repo)

        response = client.get(f"/api/patients/{patient.id}/notes")
        assert response.status_code == 200
        assert response.json()["total"] == 2

        viewed = {
            entry.resource_id
            for entry in audited_entries(mock_audit_service)
            if entry.action == AuditAction.SESSION_VIEWED.value
        }
        assert viewed == {first.id, second.id}


def _seed_appointment(
    appt_repo: InMemoryAppointmentRepository,
    *,
    user_id: str,
    patient_id: str,
    appt_id: str = "appt-1",
    appointment_type_id: str | None = None,
    place_of_service: str | None = None,
) -> Appointment:
    now = datetime.now(UTC)
    appt = Appointment(
        id=appt_id,
        appointment_type_id=appointment_type_id,
        place_of_service=place_of_service,
        user_id=user_id,
        patient_id=patient_id,
        title="Weekly check-in",
        start_at=now,
        end_at=now,
        duration_minutes=50,
        status="confirmed",
        session_type="individual",
    )
    return appt_repo.create(appt)


class TestVisitCodingAtNoteCreation:
    """Billing codes live on the appointment, not the note — see PABLO-85r.

    Both coding surfaces (note creation and the standalone appointment
    edit) go through the same ``SchedulingService.update_appointment``,
    so these tests wire both routers to one shared in-memory repository
    to prove they converge on a single stored record.
    """

    def test_note_creation_writes_codes_onto_the_appointment(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_user_id: str,
    ) -> None:
        patient = seed_patient(mock_repo, mock_user_id)
        appt_repo = InMemoryAppointmentRepository()
        _seed_appointment(appt_repo, user_id=mock_user_id, patient_id=patient.id)
        app.dependency_overrides[get_notes_scheduling_service] = lambda: SchedulingService(
            appt_repo
        )

        response = client.post(
            f"/api/patients/{patient.id}/notes",
            json={
                "note_type": "soap",
                "appointment_id": "appt-1",
                "service_code": "90837",
                "modifiers": ["95"],
                "unit_count": 1,
                "place_of_service": "02",
                "diagnosis_codes": ["F41.1", "F32.9"],
            },
        )

        assert response.status_code == 201, response.text
        stored = appt_repo.get("appt-1", mock_user_id)
        assert stored is not None
        assert stored.service_code == "90837"
        assert stored.modifiers == ["95"]
        assert stored.unit_count == 1
        assert stored.place_of_service == "02"
        assert stored.diagnosis_codes == ["F41.1", "F32.9"]

    def test_a_supervisor_cannot_code_the_visit_with_a_note(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_notes_repo: InMemoryNotesRepository,
        mock_user_id: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Refused before the note is written, so a 403 leaves neither a note nor a code."""
        from app.models.enums import ClinicianRole
        from app.permissions import clinician_roles

        patient = seed_patient(mock_repo, mock_user_id)
        appt_repo = InMemoryAppointmentRepository()
        _seed_appointment(appt_repo, user_id=mock_user_id, patient_id=patient.id)
        app.dependency_overrides[get_notes_scheduling_service] = lambda: SchedulingService(
            appt_repo
        )
        supervisor = ClinicianRole.SUPERVISOR
        monkeypatch.setattr(
            clinician_roles, "roles_held", lambda _u, ids: dict.fromkeys(ids, supervisor)
        )

        response = client.post(
            f"/api/patients/{patient.id}/notes",
            json={"note_type": "soap", "appointment_id": "appt-1", "service_code": "90837"},
        )

        assert response.status_code == 403, response.text
        stored = appt_repo.get("appt-1", mock_user_id)
        assert stored is not None
        assert stored.service_code is None
        assert mock_notes_repo._notes == {}

    def test_note_creation_without_codes_leaves_visit_unset(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_user_id: str,
    ) -> None:
        """Creating a note on a visit never infers a billing code — omitting
        the fields leaves the appointment exactly as it was."""
        patient = seed_patient(mock_repo, mock_user_id)
        appt_repo = InMemoryAppointmentRepository()
        _seed_appointment(appt_repo, user_id=mock_user_id, patient_id=patient.id)
        app.dependency_overrides[get_notes_scheduling_service] = lambda: SchedulingService(
            appt_repo
        )

        response = client.post(
            f"/api/patients/{patient.id}/notes",
            json={"note_type": "soap", "appointment_id": "appt-1"},
        )

        assert response.status_code == 201, response.text
        stored = appt_repo.get("appt-1", mock_user_id)
        assert stored is not None
        assert stored.service_code is None
        assert stored.diagnosis_codes is None

    def test_note_creation_and_standalone_edit_converge_on_one_record(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_user_id: str,
    ) -> None:
        """Codes set at note creation are visible through the standalone
        appointment-edit surface, and vice versa — one store, not two."""
        patient = seed_patient(mock_repo, mock_user_id)
        appt_repo = InMemoryAppointmentRepository()
        _seed_appointment(appt_repo, user_id=mock_user_id, patient_id=patient.id)
        shared_service = SchedulingService(appt_repo)
        app.dependency_overrides[get_notes_scheduling_service] = lambda: shared_service
        app.dependency_overrides[get_appointments_scheduling_service] = lambda: shared_service

        note_response = client.post(
            f"/api/patients/{patient.id}/notes",
            json={
                "note_type": "soap",
                "appointment_id": "appt-1",
                "service_code": "90837",
                "diagnosis_codes": ["F41.1"],
            },
        )
        assert note_response.status_code == 201, note_response.text

        # Read through the *other* surface — the standalone appointment GET.
        appt_response = client.get("/api/appointments/appt-1")
        assert appt_response.status_code == 200, appt_response.text
        assert appt_response.json()["service_code"] == "90837"
        assert appt_response.json()["diagnosis_codes"] == ["F41.1"]

        # Now correct it via the standalone edit surface...
        patch_response = client.patch(
            "/api/appointments/appt-1",
            json={"service_code": "90834"},
        )
        assert patch_response.status_code == 200, patch_response.text

        # ...and the change is visible back through the same record.
        assert appt_repo.get("appt-1", mock_user_id).service_code == "90834"


class TestCodingThePlaceWithTheNoteTeachesTheType:
    """A place of service coded with the note teaches the visit's type.

    The note is where a clinician mostly enters it, so the type learns there
    the same way it learns from a booking: the exact code (PABLO-en9h.4, F2
    of Tom's round 1 on pablo#1928).
    """

    def _wire(
        self, mock_repo: InMemoryPatientRepository, user_id: str, **visit: str | None
    ) -> tuple[str, InMemoryAppointmentTypeRepository]:
        patient = seed_patient(mock_repo, user_id)
        appt_repo = InMemoryAppointmentRepository()
        types = InMemoryAppointmentTypeRepository()
        types.create(AppointmentType(id="type-1", user_id=user_id, name="Session"))
        _seed_appointment(
            appt_repo, user_id=user_id, patient_id=patient.id, appointment_type_id="type-1", **visit
        )
        app.dependency_overrides[get_notes_scheduling_service] = lambda: SchedulingService(
            appt_repo
        )
        app.dependency_overrides[get_notes_appointment_type_repository] = lambda: types
        return patient.id, types

    def test_a_place_coded_with_the_note_is_remembered_on_the_type(
        self, client: TestClient, mock_repo: InMemoryPatientRepository, mock_user_id: str
    ) -> None:
        patient_id, types = self._wire(mock_repo, mock_user_id)

        response = client.post(
            f"/api/patients/{patient_id}/notes",
            json={"note_type": "soap", "appointment_id": "appt-1", "place_of_service": "10"},
        )

        assert response.status_code == 201, response.text
        remembered = types.get("type-1", mock_user_id)
        assert remembered is not None
        assert remembered.last_place_of_service == "10"

    def test_a_note_that_codes_something_else_teaches_nothing(
        self, client: TestClient, mock_repo: InMemoryPatientRepository, mock_user_id: str
    ) -> None:
        """The visit's old place is not a fresh choice, so it does not re-teach."""
        patient_id, types = self._wire(mock_repo, mock_user_id, place_of_service="11")
        types.record_place("type-1", mock_user_id, "10")

        response = client.post(
            f"/api/patients/{patient_id}/notes",
            json={"note_type": "soap", "appointment_id": "appt-1", "service_code": "90837"},
        )

        assert response.status_code == 201, response.text
        remembered = types.get("type-1", mock_user_id)
        assert remembered is not None
        assert remembered.last_place_of_service == "10"


def _list_problems(repo: InMemoryPatientProblemRepository, patient_id: str, user_id: str) -> None:
    """Active F41.1 then F33.1, a resolved F43.10, and an uncoded active problem."""
    service = ProblemService(repo)
    service.add(
        patient_id,
        user_id,
        AddProblemRequest(label="Generalized anxiety disorder", icd10_code="F41.1"),
    )
    service.add(
        patient_id,
        user_id,
        AddProblemRequest(label="Major depressive disorder, recurrent", icd10_code="F33.1"),
    )
    service.add(
        patient_id,
        user_id,
        AddProblemRequest(label="PTSD", icd10_code="F43.10", status="resolved"),
    )
    service.add(patient_id, user_id, AddProblemRequest(label="Insomnia"))


def _stored_codes(appt_repo: InMemoryAppointmentRepository, user_id: str) -> list[str] | None:
    stored = appt_repo.get("appt-1", user_id)
    assert stored is not None
    return stored.diagnosis_codes


class TestVisitCodesPrefillFromProblemList:
    """A visit's diagnosis codes start from the active problems and stay the visit's own."""

    def test_note_on_an_uncoded_visit_prefills_active_codes_in_list_order(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_problem_repo: InMemoryPatientProblemRepository,
        mock_user_id: str,
    ) -> None:
        patient = seed_patient(mock_repo, mock_user_id)
        _list_problems(mock_problem_repo, patient.id, mock_user_id)
        appt_repo = InMemoryAppointmentRepository()
        _seed_appointment(appt_repo, user_id=mock_user_id, patient_id=patient.id)
        app.dependency_overrides[get_notes_scheduling_service] = lambda: SchedulingService(
            appt_repo
        )

        response = client.post(
            f"/api/patients/{patient.id}/notes",
            json={"note_type": "soap", "appointment_id": "appt-1"},
        )

        assert response.status_code == 201, response.text
        # Resolved and uncoded problems contribute nothing.
        assert _stored_codes(appt_repo, mock_user_id) == ["F41.1", "F33.1"]

    def test_codes_sent_with_the_note_win_and_stay_editable(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_problem_repo: InMemoryPatientProblemRepository,
        mock_user_id: str,
    ) -> None:
        patient = seed_patient(mock_repo, mock_user_id)
        _list_problems(mock_problem_repo, patient.id, mock_user_id)
        appt_repo = InMemoryAppointmentRepository()
        _seed_appointment(appt_repo, user_id=mock_user_id, patient_id=patient.id)
        shared_service = SchedulingService(appt_repo)
        app.dependency_overrides[get_notes_scheduling_service] = lambda: shared_service
        app.dependency_overrides[get_appointments_scheduling_service] = lambda: shared_service

        response = client.post(
            f"/api/patients/{patient.id}/notes",
            json={"note_type": "soap", "appointment_id": "appt-1", "diagnosis_codes": ["F32.9"]},
        )
        assert response.status_code == 201, response.text
        assert _stored_codes(appt_repo, mock_user_id) == ["F32.9"]

        patch_response = client.patch(
            "/api/appointments/appt-1", json={"diagnosis_codes": ["F33.1", "F41.1"]}
        )
        assert patch_response.status_code == 200, patch_response.text
        assert _stored_codes(appt_repo, mock_user_id) == ["F33.1", "F41.1"]

    def test_a_visit_already_coded_is_left_alone(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_problem_repo: InMemoryPatientProblemRepository,
        mock_user_id: str,
    ) -> None:
        patient = seed_patient(mock_repo, mock_user_id)
        _list_problems(mock_problem_repo, patient.id, mock_user_id)
        appt_repo = InMemoryAppointmentRepository()
        appt = _seed_appointment(appt_repo, user_id=mock_user_id, patient_id=patient.id)
        appt.diagnosis_codes = ["F43.10"]
        appt_repo.update(appt)
        app.dependency_overrides[get_notes_scheduling_service] = lambda: SchedulingService(
            appt_repo
        )

        response = client.post(
            f"/api/patients/{patient.id}/notes",
            json={"note_type": "soap", "appointment_id": "appt-1"},
        )

        assert response.status_code == 201, response.text
        assert _stored_codes(appt_repo, mock_user_id) == ["F43.10"]


FOLLOW_UP = "psychiatric_follow_up"
_DRAFTED_BY_THE_VISIT = ("subjective", "risk", "mse", "measures", "mdm", "plan", "psychotherapy")


@pytest.fixture
def chart_repos() -> Iterator[tuple[InMemoryChartHistoryRepository, InMemoryMedicationRepository]]:
    history = InMemoryChartHistoryRepository()
    medications = InMemoryMedicationRepository()
    app.dependency_overrides[get_chart_history_repository] = lambda: history
    app.dependency_overrides[get_proposal_medication_repository] = lambda: medications
    yield history, medications
    app.dependency_overrides.pop(get_chart_history_repository, None)
    app.dependency_overrides.pop(get_proposal_medication_repository, None)


@pytest.fixture
def no_model() -> Iterator[dict[str, MagicMock]]:
    """Every way the create path could reach a model, each one failing the test if asked."""
    with (
        patch("app.routes.notes.enqueue") as enqueue,
        patch.object(RegistryNoteGenerationService, "generate_note") as generate,
        patch("app.services.note_generation_service.extract_statements") as extract,
    ):
        yield {"enqueue": enqueue, "generate": generate, "extract": extract}
    enqueue.assert_not_called()
    generate.assert_not_called()
    extract.assert_not_called()


class TestBlankNoteStartsFromTheChart:
    """A note written by hand opens with what a draft prints from the chart, and no more."""

    def test_chart_and_place_of_service_fill_their_fields_and_nothing_else(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_problem_repo: InMemoryPatientProblemRepository,
        mock_notes_repo: InMemoryNotesRepository,
        mock_user_id: str,
        chart_repos: tuple[InMemoryChartHistoryRepository, InMemoryMedicationRepository],
        no_model: dict[str, MagicMock],
    ) -> None:
        history, medications = chart_repos
        patient = seed_patient(mock_repo, mock_user_id)
        patient.allergy_status = "recorded"
        patient.allergies = [{"substance": "Penicillin", "reaction": "Hives"}]
        mock_repo.update(patient)
        ProblemService(mock_problem_repo).add(
            patient.id,
            mock_user_id,
            AddProblemRequest(label="Generalized anxiety disorder", icd10_code="F41.1"),
        )
        chart_history = ChartHistoryService(history)
        chart_history.set(patient.id, "prior_diagnoses", mock_user_id, "ADHD diagnosed at 12.")
        chart_history.set(patient.id, "alcohol", mock_user_id, "Two drinks on weekends.")
        medications.grant_access(patient.id, mock_user_id)
        MedicationService(medications).create(
            patient.id,
            mock_user_id,
            CreateMedicationRequest(
                drug_name="Sertraline",
                dose="100 mg",
                frequency="every morning",
                category="psychiatric",
            ),
        )

        response = client.post(
            f"/api/patients/{patient.id}/notes",
            json={"note_type": FOLLOW_UP, "note_inputs": {"place_of_service": "Telehealth"}},
        )

        assert response.status_code == 201, response.text
        body = response.json()
        # No draft was written: the chart's part is the clinician's copy.
        assert body["content"] is None
        edited = body["content_edited"]
        assert edited["encounter"] == {
            "place_of_service": (
                "Visit conducted by synchronous audio and video telehealth on a "
                "HIPAA-compliant platform. The client's location was not entered; the "
                "provider's location was not entered. The client consented to receive "
                "care by telehealth."
            )
        }
        assert edited["medications"] == {
            "current_medications": ["Psychiatric: Sertraline 100 mg, every morning"],
            "allergies": "Penicillin (Hives)",
        }
        assert edited["psychiatric_history"] == {"prior_diagnoses": "ADHD diagnosed at 12."}
        # The baseline alone: nothing was heard, so no screen mark about this visit.
        assert edited["substance_use"] == {"alcohol": "Two drinks on weekends."}
        assert edited["assessment"] == {
            "diagnoses": [
                {"label": "Generalized anxiety disorder", "code": "F41.1", "status": None}
            ]
        }
        for section in _DRAFTED_BY_THE_VISIT:
            assert section not in edited
        [stored] = mock_notes_repo.list_by_patient(patient.id)
        assert stored.content_edited == edited

    def test_an_empty_chart_leaves_its_fields_empty(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_user_id: str,
        chart_repos: tuple[InMemoryChartHistoryRepository, InMemoryMedicationRepository],
        no_model: dict[str, MagicMock],
    ) -> None:
        patient = seed_patient(mock_repo, mock_user_id)

        response = client.post(
            f"/api/patients/{patient.id}/notes",
            json={"note_type": FOLLOW_UP, "note_inputs": {"place_of_service": "In office"}},
        )

        assert response.status_code == 201, response.text
        body = response.json()
        assert body["content"] is None
        # Never "Not recorded", "None recorded" or "(not asked this visit)".
        assert body["content_edited"] == {"encounter": {"place_of_service": "In-office visit."}}

    def test_a_soap_note_still_starts_empty(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_user_id: str,
        chart_repos: tuple[InMemoryChartHistoryRepository, InMemoryMedicationRepository],
        no_model: dict[str, MagicMock],
    ) -> None:
        history, _ = chart_repos
        patient = seed_patient(mock_repo, mock_user_id)
        ChartHistoryService(history).set(
            patient.id, "prior_diagnoses", mock_user_id, "ADHD diagnosed at 12."
        )

        response = client.post(f"/api/patients/{patient.id}/notes", json={"note_type": "soap"})

        assert response.status_code == 201, response.text
        assert response.json()["content_edited"] is None


# Avoid unused-fixture warnings.
_ = pytest
