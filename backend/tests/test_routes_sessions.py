# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Access-control (IDOR) tests for the session routes.

Fills the per-route gap the import endpoint surfaced: a session — recorded,
uploaded, or imported — must be invisible to anyone who isn't the owning
clinician (or someone granted access to the patient). Cross-tenant isolation
is structural (schema separation); these cover the intra-tenant, per-user
access check on the session routes (GET / list / finalize), enforced by
``session_repo.get(id, user_id)`` and ``list_by_user``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from app.auth.service import get_current_user_id, require_baa_acceptance
from app.main import app
from app.models import Patient, SessionSource, SessionStatus, TherapySession, Transcript, User
from app.models.audit import AuditAction
from app.models.enums import ClinicianRole
from app.models.note import Note
from app.notes import NoteTypeAuthorizer, get_note_type_authorizer
from app.permissions import clinician_roles
from app.repositories import (
    InMemoryNotesRepository,
    InMemoryPatientRepository,
    InMemoryTherapySessionRepository,
    get_appointment_repository,
)
from app.routes._generate_soap_delivery import is_final_soap_attempt as _is_final_soap_attempt
from app.scheduling_engine.models.appointment import Appointment
from app.scheduling_engine.repositories.appointment import InMemoryAppointmentRepository
from app.services import AuditService  # noqa: TC002 — runtime fixture type
from app.utcnow import utc_now
from fastapi import HTTPException, status
from fastapi.testclient import TestClient  # noqa: TC002 — runtime fixture type

from tests.patient_seeds import seed_patient

from .conftest import audited_entries

# A clinician who is NOT the test's authenticated user (conftest's mock_user).
_OTHER_CLINICIAN = "other-clinician-999"


def _seed_session(
    repo: InMemoryTherapySessionRepository,
    *,
    owner: str,
    status: SessionStatus = SessionStatus.PENDING_REVIEW,
    source: str | None = None,
    scheduled_at: datetime | None = None,
) -> TherapySession:
    """Create a session owned by ``owner``. create() grants access to the
    owner only — no other user can reach it."""
    session = TherapySession(
        id=str(uuid.uuid4()),
        user_id=owner,
        patient_id=str(uuid.uuid4()),
        session_date=datetime(2026, 2, 4, tzinfo=UTC),
        session_number=1,
        status=status,
        transcript=Transcript(format="txt", content="original document text"),
        source=source,
        scheduled_at=scheduled_at,
        created_at=datetime.now(UTC),
    )
    return repo.create(session)


class TestSessionRouteAccessControl:
    def test_owner_can_get_own_session(
        self,
        client: TestClient,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_user_id: str,
    ) -> None:
        # Positive control: the owner sees their own session, so a 404 below is
        # real isolation rather than a trivially-broken route.
        session = _seed_session(mock_session_repo, owner=mock_user_id)
        resp = client.get(f"/api/sessions/{session.id}")
        assert resp.status_code == 200
        assert resp.json()["id"] == session.id

    def test_get_names_the_visit_the_session_was_recorded_for(
        self,
        client: TestClient,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_user_id: str,
    ) -> None:
        """The session screen charges the card against this visit, so its rules apply."""
        session = _seed_session(mock_session_repo, owner=mock_user_id)
        unlinked = _seed_session(mock_session_repo, owner=mock_user_id)
        appointments = InMemoryAppointmentRepository()
        appointments.grant_access(session.patient_id, mock_user_id)
        appointments.create(
            Appointment(
                id="visit-1",
                user_id=mock_user_id,
                patient_id=session.patient_id,
                title="Session",
                start_at=session.session_date,
                end_at=session.session_date + timedelta(hours=1),
                duration_minutes=60,
                status="completed",
                session_type="individual",
                session_id=session.id,
            )
        )
        app.dependency_overrides[get_appointment_repository] = lambda: appointments
        try:
            linked = client.get(f"/api/sessions/{session.id}").json()
            loose = client.get(f"/api/sessions/{unlinked.id}").json()
        finally:
            app.dependency_overrides.pop(get_appointment_repository, None)

        assert linked["appointment_id"] == "visit-1"
        assert loose["appointment_id"] is None

    def test_get_returns_404_for_another_users_imported_session(
        self,
        client: TestClient,
        mock_session_repo: InMemoryTherapySessionRepository,
    ) -> None:
        # An imported note owned by another clinician must not leak via GET.
        session = _seed_session(
            mock_session_repo,
            owner=_OTHER_CLINICIAN,
            source=SessionSource.IMPORTED.value,
        )
        resp = client.get(f"/api/sessions/{session.id}")
        assert resp.status_code == 404

    def test_finalize_returns_404_for_another_users_session(
        self,
        client: TestClient,
        mock_session_repo: InMemoryTherapySessionRepository,
    ) -> None:
        session = _seed_session(mock_session_repo, owner=_OTHER_CLINICIAN)
        resp = client.patch(f"/api/sessions/{session.id}/finalize", json={})
        assert resp.status_code == 404

    @pytest.mark.parametrize("role", [ClinicianRole.SUPERVISOR, ClinicianRole.CO_TREATING])
    def test_finalize_refuses_a_role_that_may_not_write_the_note(
        self,
        client: TestClient,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_notes_repo: InMemoryNotesRepository,
        mock_user_id: str,
        monkeypatch: pytest.MonkeyPatch,
        role: ClinicianRole,
    ) -> None:
        session = _seed_session(mock_session_repo, owner=mock_user_id)
        now = datetime.now(UTC)
        note = mock_notes_repo.add(
            Note(
                id=str(uuid.uuid4()),
                patient_id=session.patient_id,
                session_id=session.id,
                note_type="soap",
                content={"subjective": "S", "objective": "O", "assessment": "A", "plan": "P"},
                author_user_id=_OTHER_CLINICIAN,
                created_at=now,
                updated_at=now,
            )
        )
        monkeypatch.setattr(clinician_roles, "roles_held", lambda _u, ids: dict.fromkeys(ids, role))

        resp = client.patch(
            f"/api/sessions/{session.id}/finalize",
            json={
                "soap_note_edited": {
                    "subjective": "x",
                    "objective": "x",
                    "assessment": "x",
                    "plan": "x",
                },
                "signature": {"signer_name": "Someone Else"},
            },
        )

        assert resp.status_code == 403, resp.text
        kept = mock_notes_repo.get(note.id, mock_user_id)
        assert kept is not None
        assert kept.finalized_at is None
        assert kept.content_edited is None

    def test_list_excludes_other_users_sessions(
        self,
        client: TestClient,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_user_id: str,
    ) -> None:
        mine = _seed_session(mock_session_repo, owner=mock_user_id)
        other = _seed_session(
            mock_session_repo,
            owner=_OTHER_CLINICIAN,
            source=SessionSource.IMPORTED.value,
        )
        resp = client.get("/api/sessions")
        assert resp.status_code == 200
        ids = {s["id"] for s in resp.json()["data"]}
        assert mine.id in ids
        assert other.id not in ids


class TestSessionListAudit:
    """Each list row names a client and a visit, so the list audits a
    ``session_viewed`` for each session it returns, kept affordable by
    read-coalescing.
    """

    def test_list_writes_a_chart_read_per_session(
        self,
        client: TestClient,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_audit_service: AuditService,
        mock_user_id: str,
    ) -> None:
        first = _seed_session(mock_session_repo, owner=mock_user_id)
        second = _seed_session(mock_session_repo, owner=mock_user_id)

        resp = client.get("/api/sessions")
        assert resp.status_code == 200

        entries = audited_entries(mock_audit_service)
        viewed = {
            (e.resource_id, e.via) for e in entries if e.action == AuditAction.SESSION_VIEWED.value
        }
        assert viewed == {(first.id, "record"), (second.id, "record")}
        assert not [e for e in entries if e.action == AuditAction.SESSION_LISTED.value]

    def test_recently_deleted_list_writes_a_chart_read_per_session(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_audit_service: AuditService,
        mock_user_id: str,
    ) -> None:
        _patient, first = _seed_patient_session(mock_repo, mock_session_repo, mock_user_id)
        _other, second = _seed_patient_session(mock_repo, mock_session_repo, mock_user_id)
        mock_session_repo.delete(first.id, mock_user_id)
        mock_session_repo.delete(second.id, mock_user_id)

        resp = client.get("/api/sessions?include_deleted=recent")
        assert resp.status_code == 200
        assert len(resp.json()["data"]) == 2

        viewed = {
            (e.resource_id, e.via)
            for e in audited_entries(mock_audit_service)
            if e.action == AuditAction.SESSION_VIEWED.value
        }
        assert viewed == {(first.id, "record"), (second.id, "record")}


class TestTodaySessionsAudit:
    """GET /api/sessions/today discloses names and free-text session notes,
    so it writes one row naming every session it returns."""

    def test_today_writes_one_row_naming_every_session(
        self,
        client: TestClient,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_audit_service: AuditService,
        mock_user_id: str,
    ) -> None:
        now = datetime.now(UTC)
        first = _seed_session(mock_session_repo, owner=mock_user_id, scheduled_at=now)
        second = _seed_session(mock_session_repo, owner=mock_user_id, scheduled_at=now)

        resp = client.get("/api/sessions/today")
        assert resp.status_code == 200

        listed = [
            e
            for e in audited_entries(mock_audit_service)
            if e.action == AuditAction.SESSION_LISTED.value
        ]
        assert [(e.changes["screen"], set(e.changes["ids"])) for e in listed] == [
            ("today_sessions", {first.id, second.id})
        ]


class TestPatchSessionStatus:
    """PATCH /api/sessions/{id}/status — the in_progress -> scheduled revert
    a therapist needs when a recording never actually started."""

    def test_patch_status_scheduled_reverts_an_in_progress_session(
        self,
        client: TestClient,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_repo: InMemoryPatientRepository,
        mock_audit_service: AuditService,
        mock_user_id: str,
    ) -> None:
        session = _seed_session(
            mock_session_repo, owner=mock_user_id, status=SessionStatus.IN_PROGRESS
        )
        now = datetime.now(UTC)
        patient = Patient(
            id=session.patient_id,
            first_name="Jane",
            last_name="Smith",
            created_at=now,
            updated_at=now,
        )
        mock_repo.create(patient, mock_user_id)

        resp = client.patch(
            f"/api/sessions/{session.id}/status",
            json={"status": "scheduled"},
        )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "scheduled"
        assert body["started_at"] is None

        changes = {
            call.args[0].resource_id: call.args[0].changes
            for call in mock_audit_service._repo.append.call_args_list
        }
        assert changes[session.id] == {"status": "scheduled"}


class TestUploadTranscriptAsync:
    """POST /api/sessions/{id}/transcript persists the transcript and returns
    202, handing generation to the worker rather than generating inline
    (THERAPY-jonc)."""

    def test_returns_202_and_marks_processing(
        self,
        client: TestClient,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_user_id: str,
    ) -> None:
        session = _seed_session(
            mock_session_repo, owner=mock_user_id, status=SessionStatus.RECORDING_COMPLETE
        )

        resp = client.post(
            f"/api/sessions/{session.id}/transcript",
            json={"format": "txt", "content": "[00:00] Hello."},
        )

        assert resp.status_code == 202, resp.text
        body = resp.json()
        assert body["id"] == session.id
        assert body["status"] == SessionStatus.PROCESSING.value
        # Persisted as PROCESSING with the new transcript; the note is produced
        # off-request by the worker, so none is generated inline here.
        updated = mock_session_repo.get(session.id, mock_user_id)
        assert updated is not None
        assert updated.status == SessionStatus.PROCESSING
        assert updated.transcript.content == "[00:00] Hello."

    def test_rejects_session_in_wrong_status(
        self,
        client: TestClient,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_user_id: str,
    ) -> None:
        session = _seed_session(
            mock_session_repo, owner=mock_user_id, status=SessionStatus.PENDING_REVIEW
        )

        resp = client.post(
            f"/api/sessions/{session.id}/transcript",
            json={"format": "txt", "content": "x"},
        )

        assert resp.status_code == 400, resp.text


class TestUploadAudioRateLimit:
    def test_rate_limit_exceeded_returns_429(
        self,
        client: TestClient,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_user_id: str,
    ) -> None:
        """A caller over the per-user burst limit gets 429 before transcription."""
        session = _seed_session(
            mock_session_repo, owner=mock_user_id, status=SessionStatus.RECORDING_COMPLETE
        )

        def raise_429(key: str) -> None:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please try again later.",
            )

        with patch("app.routes.sessions.get_audio_upload_limiter") as mock_limiter:
            mock_limiter.return_value.check.side_effect = raise_429
            resp = client.post(
                f"/api/sessions/{session.id}/upload-audio",
                files={
                    "therapist_audio": ("t.wav", b"RIFFdata", "audio/wav"),
                    "client_audio": ("c.wav", b"RIFFdata", "audio/wav"),
                },
            )

        assert resp.status_code == 429


class TestIsFinalSoapAttempt:
    """The Cloud Tasks retry-count gate that decides whether a transient SOAP
    failure gets one more retry or is recorded as terminal."""

    @staticmethod
    def _request(retry_count: str | None) -> object:
        headers = {} if retry_count is None else {"X-CloudTasks-TaskRetryCount": retry_count}
        return SimpleNamespace(headers=headers)

    def test_early_attempts_are_not_final(self) -> None:
        # Default soap_generation_max_attempts is 5 → final at retry_count >= 4.
        assert not _is_final_soap_attempt(self._request("0"))
        assert not _is_final_soap_attempt(self._request("3"))

    def test_last_attempt_is_final(self) -> None:
        assert _is_final_soap_attempt(self._request("4"))
        assert _is_final_soap_attempt(self._request("5"))

    def test_missing_or_garbage_header_defaults_to_first_attempt(self) -> None:
        assert not _is_final_soap_attempt(self._request(None))
        assert not _is_final_soap_attempt(self._request("not-a-number"))


class _DenyAllNoteTypes(NoteTypeAuthorizer):
    """Deployment-style authorizer that locks every note type."""

    def is_allowed(self, user: object, note_type: str) -> bool:
        return False


class TestScheduleSession:
    """POST /api/sessions/schedule — note_type plumbing at the route layer.

    The service-level wiring (default, persistence, unknown-type rejection)
    is covered in test_start_session_from_appointment.TestNoteTypeWiring;
    these pin the HTTP contract: the 400 error shape for an unknown type
    and the authorizer 403 for a type the caller's deployment has locked
    (the same gate /api/appointments/{id}/start-session applies).
    """

    @staticmethod
    def _payload(patient_id: str, **extra: object) -> dict[str, object]:
        return {
            "patient_id": patient_id,
            "scheduled_at": "2026-02-04T10:00:00Z",
            **extra,
        }

    def test_schedule_with_note_type_pre_creates_note(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_notes_repo: InMemoryNotesRepository,
        mock_user_id: str,
    ) -> None:
        patient = seed_patient(mock_repo, mock_user_id)

        resp = client.post(
            "/api/sessions/schedule",
            json=self._payload(patient.id, note_type="narrative"),
        )

        assert resp.status_code == 201, resp.text
        note = mock_notes_repo.get_by_session_id(resp.json()["id"])
        assert note is not None
        assert note.note_type == "narrative"

    def test_schedule_without_note_type_defaults_to_soap(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_notes_repo: InMemoryNotesRepository,
        mock_user_id: str,
    ) -> None:
        patient = seed_patient(mock_repo, mock_user_id)

        resp = client.post("/api/sessions/schedule", json=self._payload(patient.id))

        assert resp.status_code == 201, resp.text
        note = mock_notes_repo.get_by_session_id(resp.json()["id"])
        assert note is not None
        assert note.note_type == "soap"

    def test_schedule_unknown_note_type_returns_400(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_user_id: str,
    ) -> None:
        patient = seed_patient(mock_repo, mock_user_id)

        resp = client.post(
            "/api/sessions/schedule",
            json=self._payload(patient.id, note_type="not-a-real-type"),
        )

        assert resp.status_code == 400, resp.text
        assert "INVALID_NOTE_TYPE" in resp.text

    def test_schedule_locked_note_type_returns_403(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_user_id: str,
    ) -> None:
        """A deployment-injected authorizer that locks the requested type
        must reject at the route (403), mirroring the appointment
        start-session gate — before any session or note is created."""
        patient = seed_patient(mock_repo, mock_user_id)
        app.dependency_overrides[get_note_type_authorizer] = _DenyAllNoteTypes
        try:
            resp = client.post(
                "/api/sessions/schedule",
                json=self._payload(patient.id, note_type="narrative"),
            )
        finally:
            app.dependency_overrides.pop(get_note_type_authorizer, None)

        assert resp.status_code == 403, resp.text

    def test_schedule_omitted_note_type_bypasses_authorizer(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_user_id: str,
    ) -> None:
        """No explicit note_type → the default applies without an authorizer
        check (parity with the appointment route's rule that falling back
        to the default is always allowed)."""
        patient = seed_patient(mock_repo, mock_user_id)
        app.dependency_overrides[get_note_type_authorizer] = _DenyAllNoteTypes
        try:
            resp = client.post("/api/sessions/schedule", json=self._payload(patient.id))
        finally:
            app.dependency_overrides.pop(get_note_type_authorizer, None)

        assert resp.status_code == 201, resp.text


# --- Restore a session soft-deleted on its own (PABLO-ocvu) ------------------


def _seed_patient_session(
    patient_repo: InMemoryPatientRepository,
    session_repo: InMemoryTherapySessionRepository,
    owner: str,
) -> tuple[Patient, TherapySession]:
    """A patient owned by ``owner`` with one finalized session on the chart."""
    patient = seed_patient(patient_repo, owner)
    session = TherapySession(
        id=str(uuid.uuid4()),
        user_id=owner,
        patient_id=patient.id,
        session_date=datetime(2026, 2, 4, tzinfo=UTC),
        session_number=1,
        status=SessionStatus.FINALIZED,
        transcript=Transcript(format="txt", content="session text"),
        created_at=datetime.now(UTC),
    )
    session_repo.create(session)
    return patient, session


class TestSessionRestore:
    """``POST /api/sessions/{id}/restore`` mirrors ``restore_patient``: inside
    the 30-day window the session comes back and an audit row is written;
    outside it, for someone else's session, or for a live session the route
    answers 404; and a session whose patient is still deleted is refused
    with 409 ``PATIENT_DELETED`` so the clinician restores the patient first.
    """

    def test_restore_inside_window_brings_session_back_and_audits(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_audit_service: AuditService,
        mock_user_id: str,
    ) -> None:
        patient, session = _seed_patient_session(mock_repo, mock_session_repo, mock_user_id)
        assert mock_session_repo.delete(session.id, mock_user_id) is True
        # Positive control: the tombstone hides the session from live reads.
        assert client.get(f"/api/sessions/{session.id}").status_code == 404

        resp = client.post(f"/api/sessions/{session.id}/restore")
        assert resp.status_code == 200
        body = resp.json()
        assert body["id"] == session.id
        assert body["patient_id"] == patient.id
        assert body["session_number"] == 1
        # Live response: the tombstone fields are only on the deleted listing.
        assert body["deleted_at"] is None
        assert body["restore_deadline"] is None

        assert client.get(f"/api/sessions/{session.id}").status_code == 200
        listed = client.get("/api/sessions").json()["data"]
        assert [s["id"] for s in listed] == [session.id]

        restored_rows = [
            entry
            for entry in audited_entries(mock_audit_service)
            if entry.action == AuditAction.SESSION_RESTORED.value
        ]
        assert [entry.resource_id for entry in restored_rows] == [session.id]

    def test_recently_deleted_listing_shows_session_with_deadline(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_user_id: str,
    ) -> None:
        patient, session = _seed_patient_session(mock_repo, mock_session_repo, mock_user_id)
        _other_patient, live = _seed_patient_session(mock_repo, mock_session_repo, mock_user_id)
        mock_session_repo.delete(session.id, mock_user_id)

        # Default listing hides the tombstone.
        assert [s["id"] for s in client.get("/api/sessions").json()["data"]] == [live.id]

        resp = client.get(f"/api/sessions?include_deleted=recent&patient_id={patient.id}")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        (row,) = body["data"]
        assert row["id"] == session.id
        assert row["patient_name"] == patient.display_name
        assert row["deleted_at"] is not None
        deadline = datetime.fromisoformat(row["restore_deadline"].replace("Z", "+00:00"))
        stamp = datetime.fromisoformat(row["deleted_at"].replace("Z", "+00:00"))
        assert deadline - stamp == timedelta(days=30)

        # The other chart has nothing recently deleted.
        other = client.get(f"/api/sessions?include_deleted=recent&patient_id={_other_patient.id}")
        assert other.json()["data"] == []

    def test_restore_past_window_returns_404_and_drops_off_listing(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_user_id: str,
    ) -> None:
        _patient, session = _seed_patient_session(mock_repo, mock_session_repo, mock_user_id)
        mock_session_repo.delete(session.id, mock_user_id)
        # Backdate the tombstone past the window, as the patient tests do.
        tombstoned, _stamp = mock_session_repo._deleted[session.id]
        mock_session_repo._deleted[session.id] = (tombstoned, utc_now() - timedelta(days=31))

        resp = client.post(f"/api/sessions/{session.id}/restore")
        assert resp.status_code == 404
        assert client.get("/api/sessions?include_deleted=recent").json()["data"] == []
        # Untouched: still awaiting the purge, not revived.
        assert session.id in mock_session_repo._deleted

    def test_restore_with_patient_still_deleted_returns_409(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_user_id: str,
    ) -> None:
        patient, session = _seed_patient_session(mock_repo, mock_session_repo, mock_user_id)
        mock_session_repo.delete(session.id, mock_user_id)
        # Tombstone the patient directly (the in-memory cascade would drop
        # live sessions, and this one is already tombstoned on its own).
        mock_repo._deleted_at[patient.id] = utc_now()

        resp = client.post(f"/api/sessions/{session.id}/restore")
        assert resp.status_code == 409
        error = resp.json()["error"]
        assert error["code"] == "PATIENT_DELETED"
        assert error["details"]["patient_id"] == patient.id
        # Refused, not restored.
        assert session.id in mock_session_repo._deleted

        # Once the patient is back, the session restores normally.
        assert client.post(f"/api/patients/{patient.id}/restore").status_code == 200
        assert client.post(f"/api/sessions/{session.id}/restore").status_code == 200

    def test_restore_live_or_unknown_session_returns_404(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_user_id: str,
    ) -> None:
        _patient, session = _seed_patient_session(mock_repo, mock_session_repo, mock_user_id)
        assert client.post(f"/api/sessions/{session.id}/restore").status_code == 404
        assert client.post("/api/sessions/does-not-exist/restore").status_code == 404

    def test_other_user_cannot_see_or_restore_the_session(
        self,
        client: TestClient,
        mock_repo: InMemoryPatientRepository,
        mock_session_repo: InMemoryTherapySessionRepository,
        mock_user_id: str,
    ) -> None:
        _patient, session = _seed_patient_session(mock_repo, mock_session_repo, mock_user_id)
        mock_session_repo.delete(session.id, mock_user_id)

        user2 = User(
            id=_OTHER_CLINICIAN,
            email="other@example.com",
            name="Other Clinician",
            created_at=datetime(2024, 1, 1, tzinfo=UTC),
            baa_accepted_at=datetime(2024, 1, 1, tzinfo=UTC),
            baa_version="2024-01-01",
        )
        app.dependency_overrides[get_current_user_id] = lambda: _OTHER_CLINICIAN
        app.dependency_overrides[require_baa_acceptance] = lambda: user2

        assert client.get("/api/sessions?include_deleted=recent").json()["data"] == []
        assert client.post(f"/api/sessions/{session.id}/restore").status_code == 404
        assert session.id in mock_session_repo._deleted
