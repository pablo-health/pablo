# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The email-consent record and the portal's question, over a fake session.

The row policies are proven on Postgres in
``tests_integration/database/test_client_email_consent_rls.py``; these cover
what the service writes and what the two portal routes answer.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

import pytest
from app.api_errors import register_exception_handlers
from app.auth.patient_context import (
    AuthStrength,
    PatientContext,
    PatientCredential,
    PatientResolverRegistry,
    get_patient_resolver_registry,
)
from app.auth.patient_context import __name__ as patient_context_name
from app.db.client_email_consent_models import ClientEmailConsentEventRow
from app.db.models import PatientRow
from app.intake.documents import content_digest
from app.intake.starters import EMAIL_CONSENT
from app.models.audit import AuditAction
from app.repositories.intake_document import InMemoryIntakeDocumentRepository
from app.routes import patient_email_consent
from app.routes.intake_documents import (
    get_patient_document_values,
    get_patient_intake_document_service,
)
from app.services.audit_service import get_audit_service
from app.services.client_email_consent import (
    EmailConsentAnswer,
    NoEmailOnFileError,
    email_consent_wording,
    record_email_consent,
)
from app.services.intake_document_service import IntakeDocumentService
from fastapi import FastAPI
from fastapi.testclient import TestClient

if TYPE_CHECKING:
    from tests.audit_fakes import RecordingAudit

PATIENT_A = "11111111-1111-4111-8111-111111111111"
PATIENT_B = "22222222-2222-4222-8222-222222222222"
STAFF = "33333333-3333-4333-8333-333333333333"
SUBMISSION = "44444444-4444-4444-8444-444444444444"
URL = "/api/patient/email-consent"
PRACTICE_WORDS = "# Email communication consent\n\nOur practice may email you about your care.\n"


class _FakeSession:
    """``get`` / ``add`` / ``flush``: all the service and the routes ask of a session."""

    def __init__(self, *patients: PatientRow) -> None:
        self.patients = {p.id: p for p in patients}
        self.added: list[Any] = []
        self.locked: list[str] = []

    def get(self, _model: type, key: str, *, with_for_update: bool = False) -> PatientRow | None:
        if with_for_update:
            self.locked.append(key)
        return self.patients.get(key)

    def add(self, row: Any) -> None:
        self.added.append(row)

    def flush(self) -> None:
        return None

    def events(self) -> list[ClientEmailConsentEventRow]:
        return [r for r in self.added if isinstance(r, ClientEmailConsentEventRow)]


def _patient(patient_id: str, email: str | None = "client@example.com") -> PatientRow:
    return PatientRow(id=patient_id, email=email, deleted_at=None, phi_email_consent=None)


def _documents(*, published_words: str | None = None) -> IntakeDocumentService:
    service = IntakeDocumentService(InMemoryIntakeDocumentRepository())
    if published_words is not None:
        draft = service.create(title=EMAIL_CONSENT.title, body_markdown=published_words)
        service.publish(str(draft["id"]), STAFF)
    return service


# --- the service --------------------------------------------------------------


class TestTheWording:
    def test_the_built_in_text_when_the_practice_has_none(self) -> None:
        wording = email_consent_wording(_documents())
        assert wording.document_version_id is None
        assert wording.digest == content_digest(EMAIL_CONSENT.body_markdown or "")

    def test_the_practice_published_version_when_there_is_one(self) -> None:
        wording = email_consent_wording(_documents(published_words=PRACTICE_WORDS))
        assert wording.document_version_id is not None
        assert wording.body_markdown == PRACTICE_WORDS
        assert wording.digest == content_digest(PRACTICE_WORDS)

    def test_a_renamed_and_republished_copy_is_still_the_practices(self) -> None:
        documents = _documents(published_words=PRACTICE_WORDS)
        v1 = documents.published_titled(EMAIL_CONSENT.title)
        assert v1 is not None
        draft = documents.new_version(str(v1["id"]))
        documents.update_draft(
            str(draft["id"]), title="Consent to email", body_markdown="New words."
        )
        documents.publish(str(draft["id"]), STAFF)

        wording = email_consent_wording(documents)
        assert (wording.document_version_id, wording.body_markdown) == (draft["id"], "New words.")

    def test_renaming_only_the_draft_keeps_the_published_words(self) -> None:
        documents = _documents(published_words=PRACTICE_WORDS)
        v1 = documents.published_titled(EMAIL_CONSENT.title)
        assert v1 is not None
        draft = documents.new_version(str(v1["id"]))
        documents.update_draft(str(draft["id"]), title="Consent to email")

        assert email_consent_wording(documents).document_version_id == v1["id"]

    def test_adopting_after_a_rename_hands_back_the_copy(self) -> None:
        documents = _documents()
        v1, created = documents.adopt_starter(EMAIL_CONSENT, STAFF)
        assert created
        draft = documents.new_version(str(v1["id"]))
        documents.update_draft(str(draft["id"]), title="Consent to email")
        documents.publish(str(draft["id"]), STAFF)

        again, created = documents.adopt_starter(EMAIL_CONSENT, STAFF)
        assert (again["id"], created) == (draft["id"], False)
        assert len(documents.list_documents()) == 1


class TestRecording:
    @pytest.mark.parametrize(("decision", "flag"), [("granted", True), ("declined", False)])
    def test_a_portal_answer_is_appended_and_synced(self, decision: Any, flag: bool) -> None:
        patient = _patient(PATIENT_A)
        session = _FakeSession(patient)
        wording = email_consent_wording(_documents())

        event = record_email_consent(
            session,  # type: ignore[arg-type]
            PATIENT_A,
            EmailConsentAnswer(decision=decision, source="portal", wording=wording),
        )

        assert session.events() == [event]
        assert (event.decision, event.source, event.wording_digest) == (
            decision,
            "portal",
            wording.digest,
        )
        assert event.recorded_by_user_id is None
        assert patient.phi_email_consent is flag
        assert patient.phi_email_consent_at == event.recorded_at
        assert patient.phi_email_consent_by == "client"
        assert patient.phi_email_consent_source == "portal"
        assert patient.phi_email_consent_doc == f"sha256:{wording.digest}"

    def test_a_staff_answer_names_the_staff_member_and_the_document_version(self) -> None:
        patient = _patient(PATIENT_A)
        session = _FakeSession(patient)
        wording = email_consent_wording(_documents(published_words=PRACTICE_WORDS))

        event = record_email_consent(
            session,  # type: ignore[arg-type]
            PATIENT_A,
            EmailConsentAnswer(
                decision="granted", source="staff", wording=wording, recorded_by_user_id=STAFF
            ),
        )

        assert event.recorded_by_user_id == STAFF
        assert event.wording_document_version_id == wording.document_version_id
        assert patient.phi_email_consent_by == STAFF
        assert patient.phi_email_consent_source == "staff"
        assert patient.phi_email_consent_doc == f"intake_document:{wording.document_version_id}"

    def test_an_intake_answer_names_its_submission(self) -> None:
        patient = _patient(PATIENT_A)
        session = _FakeSession(patient)
        answer = EmailConsentAnswer(
            decision="declined",
            source="intake_form",
            wording=email_consent_wording(_documents()),
            intake_submission_id=SUBMISSION,
        )

        event = record_email_consent(session, PATIENT_A, answer)  # type: ignore[arg-type]

        assert event.intake_submission_id == SUBMISSION
        assert patient.phi_email_consent_by == "client"
        assert patient.phi_email_consent_source == "intake_form"

    @pytest.mark.parametrize("email", [None, "", "   "])
    def test_a_grant_with_no_email_on_file_is_refused(self, email: str | None) -> None:
        patient = _patient(PATIENT_A, email=email)
        session = _FakeSession(patient)
        answer = EmailConsentAnswer(
            decision="granted", source="portal", wording=email_consent_wording(_documents())
        )

        with pytest.raises(NoEmailOnFileError):
            record_email_consent(session, PATIENT_A, answer)  # type: ignore[arg-type]

        assert session.added == []
        assert patient.phi_email_consent is None

    def test_a_decline_with_no_email_on_file_is_recorded(self) -> None:
        patient = _patient(PATIENT_A, email=None)
        session = _FakeSession(patient)
        answer = EmailConsentAnswer(
            decision="declined", source="portal", wording=email_consent_wording(_documents())
        )

        record_email_consent(session, PATIENT_A, answer)  # type: ignore[arg-type]

        assert patient.phi_email_consent is False

    def test_a_missing_chart_is_a_lookup_error(self) -> None:
        answer = EmailConsentAnswer(
            decision="declined", source="portal", wording=email_consent_wording(_documents())
        )
        with pytest.raises(LookupError):
            record_email_consent(_FakeSession(), PATIENT_A, answer)  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        ("source", "by", "submission"),
        [("staff", None, None), ("intake_form", None, None), ("portal", None, SUBMISSION)],
    )
    def test_a_malformed_entry_is_a_programming_error(
        self, source: Any, by: str | None, submission: str | None
    ) -> None:
        answer = EmailConsentAnswer(
            decision="declined",
            source=source,
            wording=email_consent_wording(_documents()),
            recorded_by_user_id=by,
            intake_submission_id=submission,
        )
        with pytest.raises(ValueError, match="entry"):
            record_email_consent(_FakeSession(_patient(PATIENT_A)), PATIENT_A, answer)  # type: ignore[arg-type]


# --- the portal routes --------------------------------------------------------

_TOKENS: dict[str, tuple[str, AuthStrength]] = {
    "a": (PATIENT_A, AuthStrength.STEPPED_UP),
    "a-weak": (PATIENT_A, AuthStrength.SINGLE_FACTOR),
    "b": (PATIENT_B, AuthStrength.STEPPED_UP),
}


class _StubResolver:
    credential_kind = "bearer"

    def resolve(self, credential: PatientCredential) -> PatientContext | None:
        found = _TOKENS.get(credential.value)
        if found is None:
            return None
        return PatientContext(
            patient_id=found[0],
            practice_schema="practice_abc123",
            credential_kind="portal_session",
            auth_strength=found[1],
            session_id="session-handle",
        )


@pytest.fixture
def session() -> _FakeSession:
    return _FakeSession(_patient(PATIENT_A), _patient(PATIENT_B, email=None))


@pytest.fixture
def documents() -> IntakeDocumentService:
    return _documents(published_words=PRACTICE_WORDS)


@pytest.fixture
def client(
    session: _FakeSession,
    documents: IntakeDocumentService,
    recording_audit: RecordingAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> TestClient:
    application = FastAPI()
    register_exception_handlers(application)
    application.include_router(patient_email_consent.router)

    registry = PatientResolverRegistry()
    registry.register(_StubResolver())
    overrides = application.dependency_overrides
    overrides[get_patient_resolver_registry] = lambda: registry
    overrides[get_audit_service] = lambda: recording_audit
    overrides[get_patient_intake_document_service] = lambda: documents
    overrides[get_patient_document_values] = lambda: {}

    module = sys.modules[patient_context_name]
    monkeypatch.setattr(module, "get_db_session", object)
    monkeypatch.setattr(module, "set_tenant_schema", lambda _s, _schema: None)
    monkeypatch.setattr(module, "arm_current_patient_id", lambda _s, _p: None)
    monkeypatch.setattr(patient_email_consent, "get_db_session", lambda: session)
    return TestClient(application)


#: The request headers for each stub credential.
AUTH = {token: {"Authorization": f"Bearer {token}"} for token in _TOKENS}


def _answer(client: TestClient, decision: str, digest: str, who: str = "a") -> Any:
    return client.post(
        URL, json={"decision": decision, "wording_digest": digest}, headers=AUTH[who]
    )


class TestTheAsk:
    def test_a_client_with_an_email_and_no_answer_is_asked_in_the_practice_words(
        self, client: TestClient
    ) -> None:
        body = client.get(URL, headers=AUTH["a"]).json()

        assert body["ask"] is True
        assert body["wording"]["title"] == EMAIL_CONSENT.title
        assert "Our practice may email you about your care." in body["wording"]["rendered_html"]
        assert body["wording"]["digest"] == content_digest(PRACTICE_WORDS)

    def test_a_client_with_no_email_is_not_asked(self, client: TestClient) -> None:
        assert client.get(URL, headers=AUTH["b"]).json() == {"ask": False, "wording": None}

    @pytest.mark.parametrize("value", [True, False])
    def test_a_client_with_any_answer_on_file_is_not_asked(
        self, client: TestClient, session: _FakeSession, value: bool
    ) -> None:
        session.patients[PATIENT_A].phi_email_consent = value
        assert client.get(URL, headers=AUTH["a"]).json()["ask"] is False

    def test_a_single_factor_session_is_refused(self, client: TestClient) -> None:
        response = client.get(URL, headers=AUTH["a-weak"])
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "STEP_UP_REQUIRED"


class TestTheAnswer:
    def test_yes_records_a_portal_grant_and_audits_without_the_wording(
        self, client: TestClient, session: _FakeSession, recording_audit: RecordingAudit
    ) -> None:
        digest = client.get(URL, headers=AUTH["a"]).json()["wording"]["digest"]

        response = _answer(client, "granted", digest)

        assert response.status_code == 200
        [event] = session.events()
        assert (event.patient_id, event.decision, event.source) == (PATIENT_A, "granted", "portal")
        assert event.wording_digest == digest
        assert session.patients[PATIENT_A].phi_email_consent is True
        assert recording_audit.changes_for(AuditAction.PATIENT_EMAIL_CONSENT_RECORDED) == [
            {"decision": "granted", "source": "portal"}
        ]
        assert "practice may email" not in str(recording_audit.changes)

    def test_no_records_a_decline_and_the_ask_goes_away(
        self, client: TestClient, session: _FakeSession
    ) -> None:
        digest = client.get(URL, headers=AUTH["a"]).json()["wording"]["digest"]

        assert _answer(client, "declined", digest).status_code == 200

        assert session.patients[PATIENT_A].phi_email_consent is False
        assert client.get(URL, headers=AUTH["a"]).json()["ask"] is False

    def test_decide_later_records_nothing_and_asks_again(
        self, client: TestClient, session: _FakeSession, recording_audit: RecordingAudit
    ) -> None:
        """Deciding later is the screen not posting: two reads, nothing written."""
        client.get(URL, headers=AUTH["a"])
        assert client.get(URL, headers=AUTH["a"]).json()["ask"] is True
        assert session.added == []
        assert recording_audit.changes_for(AuditAction.PATIENT_EMAIL_CONSENT_RECORDED) == []

    def test_a_stale_wording_is_a_conflict(self, client: TestClient, session: _FakeSession) -> None:
        stale = content_digest(EMAIL_CONSENT.body_markdown or "")

        response = _answer(client, "granted", stale)

        assert response.status_code == 409
        assert session.added == []
        assert session.patients[PATIENT_A].phi_email_consent is None

    def test_a_second_answer_is_a_conflict(self, client: TestClient, session: _FakeSession) -> None:
        digest = client.get(URL, headers=AUTH["a"]).json()["wording"]["digest"]
        assert _answer(client, "granted", digest).status_code == 200

        response = _answer(client, "declined", digest)

        assert response.status_code == 409
        assert len(session.events()) == 1
        assert session.patients[PATIENT_A].phi_email_consent is True

    def test_the_answer_locks_the_chart_before_it_checks(
        self, client: TestClient, session: _FakeSession
    ) -> None:
        digest = client.get(URL, headers=AUTH["a"]).json()["wording"]["digest"]
        assert session.locked == []

        assert _answer(client, "granted", digest).status_code == 200

        assert session.locked == [PATIENT_A]

    def test_a_client_with_no_email_cannot_answer(
        self, client: TestClient, session: _FakeSession
    ) -> None:
        digest = content_digest(PRACTICE_WORDS)
        assert _answer(client, "declined", digest, who="b").status_code == 409
        assert session.added == []

    def test_a_single_factor_session_cannot_answer(
        self, client: TestClient, session: _FakeSession
    ) -> None:
        response = _answer(client, "granted", content_digest(PRACTICE_WORDS), "a-weak")
        assert response.status_code == 403
        assert session.added == []

    def test_the_body_takes_no_patient_id(self, client: TestClient) -> None:
        response = client.post(
            URL,
            json={
                "decision": "granted",
                "wording_digest": content_digest(PRACTICE_WORDS),
                "patient_id": PATIENT_B,
            },
            headers=AUTH["a"],
        )
        assert response.status_code == 422
