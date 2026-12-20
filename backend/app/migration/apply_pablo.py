# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Land a previewed Pablo export, through the same services and ledger as any import.

* A client becomes a patient with the export's demographics, or is merged
  into the patient the preview matched (or the practice chose).
* A session's note becomes an imported session dated as the original, with
  a note of the same type whose content is the exported content, key for
  key, plus its provenance under ``__source``. A note written without a
  session lands as a standalone note the same way; a restricted note stays
  restricted. Every note is filed under the importing clinician's account
  and keeps who wrote it and when it was signed as provenance. An unsigned
  draft stays in the export file.
* An appointment, past or upcoming, lands on the importing clinician's
  calendar with its status, linked to its imported session. One that
  overlaps the calendar is reported and left behind.
* A confirmed diagnosis lands on the client's problem list, as a clinician adds one.
* An uploaded file, the statement and the superbill land as chart documents.

A record changed in the source since an earlier import is reported, not
landed again; this version does not update what an import landed.

Undo is :meth:`ArchiveApplier.undo`, unchanged: everything here is in the ledger.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from ..models.enums import SessionSource, SessionStatus, TranscriptFormat
from ..models.note_source import SOURCE_KEY
from ..models.patient import Patient
from ..models.patient_document import DocumentCategory
from ..models.session import TherapySession
from ..models.transcript import Transcript
from ..problems.schemas import AddProblemRequest
from ..problems.service import DuplicateProblemError, ProblemService
from ..repositories import get_patient_problem_repository
from ..scheduling_engine.exceptions import AppointmentConflictError
from ..scheduling_engine.models.appointment import Appointment
from ..utcnow import utc_now
from .apply import ApplyReport, ArchiveApplier, _key, _Run
from .ledger import Landed
from .readers.pablo_export import SOURCE_SYSTEM, read_document

if TYPE_CHECKING:
    from datetime import datetime

    from .readers.pablo_export import (
        PabloAppointment,
        PabloClient,
        PabloDiagnosis,
        PabloDocument,
        PabloExportArchive,
        PabloNote,
    )

PATIENT_ORIGIN = SOURCE_SYSTEM
_RESTRICTED_TYPE = "psychotherapy"
_PabloRun = _Run["PabloExportArchive"]


class PabloExportApplier(ArchiveApplier):
    source_system = SOURCE_SYSTEM

    def apply_export(
        self,
        *,
        run_id: str,
        archive: PabloExportArchive,
        preview: dict[str, Any],
        decisions: dict[str, Any],
    ) -> ApplyReport:
        run: _PabloRun = _Run(
            run_id=run_id,
            archive=archive,
            decisions=decisions,
            providers={},
            landable={
                (r["record_type"], r["source_id"]): r for r in preview["records"] if r["landable"]
            },
            report=ApplyReport(),
        )
        clients = {c.source_id: c for c in archive.clients}
        for client in preview["clients"]:
            self._land_export_client(run, clients[client["card_id"]], client)
        sessions: dict[str, str] = {}
        for note in archive.notes:
            self._land_export_note(run, note, sessions)
        for appointment in archive.appointments:
            self._land_appointment(run, appointment, sessions)
        for diagnosis in archive.diagnoses:
            self._land_diagnosis(run, diagnosis)
        for document in archive.documents:
            self._land_document(run, document)
        return run.report

    def _due(self, run: _PabloRun, record_type: str, source_id: str) -> str | None:
        """The patient a record lands on when it should land now; else ``None``."""
        record = self._landable(run, record_type, source_id)
        if record is None:
            return None
        if record["state"] == "changed":
            run.report.miss(
                record_type,
                _key(record_type, source_id),
                "changed in the source; not updated in this version",
                bucket="conflict",
            )
            return None
        return self._target_for(run, record)

    def _landed(self, run: _PabloRun, landed: Landed) -> None:
        self._ledger(run, landed)
        state = run.landable[(landed.record_type, landed.source_id)]["state"]
        run.report.counts[landed.record_type][state] += 1

    # ------------------------------------------------------------------ clients

    def _land_export_client(
        self, run: _PabloRun, client: PabloClient, previewed: dict[str, Any]
    ) -> None:
        card_id = client.source_id
        existing = previewed.get("existing_patient_id")
        if previewed.get("match_evidence") == "ledger" and existing:
            run.report.patients[card_id] = existing
            bucket = "unchanged" if previewed.get("state") == "unchanged" else "changed_not_updated"
            run.report.counts["contact"][bucket] += 1
            return
        answer = (run.decisions.get("duplicates") or {}).get(card_id) or ""
        if existing is None and previewed.get("possible_duplicates"):
            if not answer:
                run.report.miss("contact", _key("contact", card_id), "duplicate not decided")
                return
            existing = answer.removeprefix("merge:") if answer.startswith("merge:") else None
        if existing:
            run.report.patients[card_id] = existing
            run.report.counts["contact"]["merged"] += 1
            self._ledger(
                run,
                Landed(
                    "contact",
                    card_id,
                    "patients",
                    existing,
                    client.digest,
                    previous_payload={"merged": True},
                ),
            )
            return
        now = utc_now()
        created = self._patients.create(
            Patient(
                id=str(uuid.uuid4()),
                first_name=client.first_name,
                last_name=client.last_name,
                created_at=now,
                updated_at=now,
                email=client.email,
                phone=client.phone,
                date_of_birth=client.birth_date.isoformat() if client.birth_date else None,
                sex=client.sex,
                status=client.status,
                origin=PATIENT_ORIGIN,
                address_line1=client.address_line1,
                address_line2=client.address_line2,
                city=client.city,
                state=client.state,
                postal_code=client.postal_code,
            ),
            self._user_id,
        )
        run.report.patients[card_id] = created.id
        run.report.counts["contact"]["created"] += 1
        self._ledger(run, Landed("contact", card_id, "patients", created.id, client.digest))

    # ------------------------------------------------------------------ notes

    @staticmethod
    def _content(note: PabloNote) -> dict[str, Any]:
        return {
            **note.content,
            SOURCE_KEY: {
                "system": SOURCE_SYSTEM,
                "source_id": note.source_id,
                "kind": note.note_type,
                "title": None,
                "signed_by": note.author_name,
                "signed_at": note.finalized_at.isoformat() if note.finalized_at else None,
                "created_at": note.created_at.isoformat(),
                "diagnoses": [],
                "visit": (
                    {"starts_at": note.session_date.isoformat()} if note.session_date else None
                ),
            },
        }

    def _land_export_note(self, run: _PabloRun, note: PabloNote, sessions: dict[str, str]) -> None:
        patient_id = self._due(run, "note", note.source_id)
        finalized_at = note.finalized_at
        if patient_id is None or finalized_at is None:  # the preview keeps drafts behind
            return
        if note.session_id and note.session_date and not note.restricted:
            session_id = self._land_session(note, patient_id, note.session_date)
            sessions[note.session_id] = session_id
            self._ledger(
                run, Landed("session", note.session_id, "therapy_sessions", session_id, note.digest)
            )
            landed = self._notes.create_or_update_for_session(
                session_id=session_id,
                patient_id=patient_id,
                note_type=note.note_type,
                content=self._content(note),
                user_id=self._user_id,
            )
        elif note.restricted:
            # A restricted note may only start empty; its text is the author's own edit.
            landed = self._notes.create_standalone_note(
                patient_id=patient_id,
                note_type=_RESTRICTED_TYPE,
                content_edited=self._content(note),
                user_id=self._user_id,
            )
        else:
            landed = self._notes.create_standalone_note(
                patient_id=patient_id,
                note_type=note.note_type,
                content=self._content(note),
                user_id=self._user_id,
            )
        self._notes.finalize_note(landed.id, finalized_at=finalized_at, user_id=self._user_id)
        self._landed(run, Landed("note", note.source_id, "notes", landed.id, note.digest))

    def _land_session(self, note: PabloNote, patient_id: str, when: datetime) -> str:
        """An imported session: a visit documented elsewhere, never offered for signing."""
        now = utc_now()
        created = self._sessions.create(
            TherapySession(
                id=str(uuid.uuid4()),
                user_id=self._user_id,
                patient_id=patient_id,
                session_date=when,
                session_number=self._sessions.get_session_number_for_patient(patient_id),
                status=SessionStatus.IMPORTED,
                transcript=Transcript(format=TranscriptFormat.TXT, content=""),
                source=SessionSource.IMPORTED.value,
                source_signer=note.author_name,
                created_at=now,
                processing_started_at=now,
                processing_completed_at=now,
            )
        )
        patient = self._patients.get(patient_id, self._user_id)
        if patient is not None:
            patient.session_count += 1
            if patient.last_session_date is None or when > patient.last_session_date:
                patient.last_session_date = when
            self._patients.update(patient)
        return created.id

    # ------------------------------------------------------------------ appointments

    def _land_appointment(
        self, run: _PabloRun, appointment: PabloAppointment, sessions: dict[str, str]
    ) -> None:
        a = appointment
        patient_id = self._due(run, "appointment", a.source_id)
        if patient_id is None:
            return
        now = utc_now()
        try:
            created = self._appointments.create(
                Appointment(
                    id=str(uuid.uuid4()),
                    user_id=self._user_id,
                    patient_id=patient_id,
                    title=a.appointment_type,
                    start_at=a.start,
                    end_at=a.end,
                    duration_minutes=int((a.end - a.start).total_seconds() // 60),
                    status=a.status,
                    session_type=a.appointment_type,
                    note_type=a.note_type,
                    place_of_service=a.place_of_service,
                    service_code=a.service_code,
                    session_id=sessions.get(a.session_id) if a.session_id else None,
                    created_at=now,
                    updated_at=now,
                )
            )
        except AppointmentConflictError:
            run.report.miss(
                "appointment",
                _key("appointment", a.source_id),
                "the visit overlaps another appointment on the calendar",
                bucket="skipped",
            )
            return
        self._landed(run, Landed("appointment", a.source_id, "appointments", created.id, a.digest))

    # ------------------------------------------------------------------ diagnoses

    def _land_diagnosis(self, run: _PabloRun, diagnosis: PabloDiagnosis) -> None:
        d = diagnosis
        patient_id = self._due(run, "diagnosis", d.source_id)
        if patient_id is None:
            return
        request = AddProblemRequest(
            label=d.description or d.icd10_code or d.instrument,
            icd10_code=d.icd10_code,
            onset_date=d.assessed_at.date(),
        )
        try:
            problem = ProblemService(get_patient_problem_repository()).add(
                patient_id, self._user_id, request
            )
        except DuplicateProblemError:
            run.report.miss(
                "diagnosis",
                _key("diagnosis", d.source_id),
                "already on the client's problem list",
                bucket="skipped",
            )
            return
        self._landed(
            run, Landed("diagnosis", d.source_id, "patient_problems", problem.id, d.digest)
        )

    # ------------------------------------------------------------------ documents

    def _land_document(self, run: _PabloRun, document: PabloDocument) -> None:
        patient_id = self._due(run, "upload", document.source_id)
        if patient_id is None:
            return
        data = read_document(run.archive, document)
        stored = self._store_document(
            patient_id,
            document.filename,
            data,
            document.content_type,
            DocumentCategory(document.category),
        )
        if stored is None:
            run.report.miss(
                "upload",
                _key("upload", document.source_id),
                "no document storage is configured here",
                bucket="skipped",
            )
            return
        self._landed(
            run, Landed("upload", document.source_id, "patient_documents", stored, document.digest)
        )


__all__ = ["PATIENT_ORIGIN", "PabloExportApplier"]
