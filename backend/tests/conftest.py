# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Shared test fixtures for Patient API tests."""

import os

# First, before anything imports google.auth: importing this module hides the
# workstation's gcloud credentials from the run, as CI has none. See the module.
import tests.ambient_credentials  # noqa: F401
from tests.placeholder_db import plant_placeholder_database_url

# Set environment to development for all tests
# CRITICAL: This must be set BEFORE importing app to ensure development mode
os.environ["ENVIRONMENT"] = "development"
# Run as a hosted edition so admin/tenant routes are registered for tests
os.environ["PABLO_EDITION"] = "solo"
# Mount the patient-context chat router for tests (THERAPY-bhv). Off by
# default in production; flipping it here so tests can exercise the
# /api/chat surface. The 404-when-disabled behavior is verified by a
# manual smoke step at deploy time, not by a unit test (the app builds
# its router list once at import).
os.environ["ENABLE_PATIENT_CHAT"] = "true"
# The client-facing assistant has its own switch; turned on here so the
# /api/patient/chat suites exercise it.
os.environ["ENABLE_PATIENT_PORTAL_CHAT"] = "true"
# Mount the patient portal sign-in router for tests. Off by default in
# production; flipping it here is what puts those routes in front of the
# guardrail suites that walk the live route table (MFA posture, subscription
# gate), which would otherwise pass by never seeing them.
os.environ["ENABLE_PATIENT_PORTAL"] = "true"
# Disable the audit Cloud Logging dual-write for the whole suite. The
# dual-write builds a google-cloud-logging client, which does GCP
# credential/metadata discovery on first use. Test runners (CI and local)
# have no GCP metadata server, so that discovery blocks on a connect
# timeout — a multi-second-to-minute stall on the first audited request.
# Worse, a runner that *does* have ADC would write test audit entries into
# a real Cloud Logging stream. Tests that specifically exercise the
# dual-write re-enable the flag per-test (see TestCloudLoggingDualWrite).
os.environ["AUDIT_DUAL_WRITE_ENABLED"] = "false"
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, patch

# Provide a placeholder DATABASE_URL so settings validation passes (never
# actually connected to). It also MARKS the value as a stand-in, so the
# integration suite can tell it apart from a real database the caller
# exported — without that marker, running both suites in one pytest
# invocation silently skips every integration module (PABLO-1vep). See
# ``tests/placeholder_db.py``.
#
# Must precede the ``patch("app.db...")`` calls below: those import ``app.db``,
# which reads settings, which validates DATABASE_URL.
plant_placeholder_database_url()

# Patch database engine/session before importing app
_mock_session_instance = MagicMock()
_mock_session_factory = MagicMock(return_value=_mock_session_instance)
_mock_engine = MagicMock()

patch("app.db.get_engine", return_value=_mock_engine).start()
patch("app.db.get_session_factory", return_value=_mock_session_factory).start()
patch("app.db.get_nested_session_factory", return_value=_mock_session_factory).start()

import pytest  # noqa: E402
from app import repositories as app_repositories  # noqa: E402
from app.auth.firebase_init import initialize_firebase_app  # noqa: E402
from app.auth.service import (  # noqa: E402
    TenantContext,
    get_current_user,
    get_current_user_id,
    get_current_user_no_mfa,
    get_tenant_context,
    require_active_subscription,
    require_admin,
    require_baa_acceptance,
    require_mfa,
)
from app.away.service import NoAwayAcknowledgment, get_away_acknowledger  # noqa: E402
from app.calendar_providers import pkce_store  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Patient, User  # noqa: E402
from app.models.audit import AuditLogEntry  # noqa: E402
from app.portal import module_gate as portal_module_gate  # noqa: E402
from app.portal import practice_hosts as portal_practice_hosts  # noqa: E402
from app.portal.portal_settings import NOT_OFFERED  # noqa: E402
from app.practice_locations.repository import InMemoryPracticeLocationRepository  # noqa: E402
from app.problems.dependencies import get_problem_repository  # noqa: E402
from app.repositories import (  # noqa: E402
    InMemoryAllowlistRepository,
    InMemoryChatRepository,
    InMemoryClinicianProfileRepository,
    InMemoryEhrPromptRepository,
    InMemoryEhrRouteRepository,
    InMemoryIdentityRepository,
    InMemoryIntakePacketRepository,
    InMemoryLlmUsageRepository,
    InMemoryNotesRepository,
    InMemoryPatientProblemRepository,
    InMemoryPatientRepository,
    InMemoryTherapySessionRepository,
    InMemoryUserRepository,
    get_allowlist_repository,
    get_client_ai_consent_repository,
    get_clinician_profile_repository,
    get_identity_repository,
    get_patient_coverage_repository,
    get_user_repository,
)
from app.repositories.audit import InMemoryAuditRepository  # noqa: E402
from app.repositories.client_ai_consent import InMemoryClientAiConsentRepository  # noqa: E402
from app.repositories.coverage import InMemoryPatientCoverageRepository  # noqa: E402
from app.repositories.external_calendar_event import (  # noqa: E402
    InMemoryExternalCalendarEventRepository,
)
from app.repositories.patient_source_mapping import (  # noqa: E402
    InMemoryPatientSourceMappingRepository,
)
from app.repositories.practice_admin import InMemoryPracticeAdminRepository  # noqa: E402
from app.repositories.session_dictation import (  # noqa: E402
    InMemorySessionDictationRepository,
)
from app.routes.calendar_import import (  # noqa: E402
    get_patient_source_mapping_repository,
)
from app.routes.chat import (  # noqa: E402
    get_chat_repository_dep as get_chat_route_chat_repository,
)
from app.routes.chat import (  # noqa: E402
    get_llm_usage_repository_dep as get_chat_route_llm_usage_repository,
)
from app.routes.chat import (  # noqa: E402
    get_notes_repository_dep as get_chat_route_notes_repository,
)
from app.routes.chat import (  # noqa: E402
    get_patient_repository_dep as get_chat_route_patient_repository,
)
from app.routes.ehr_routes import (  # noqa: E402
    get_ehr_navigation_service,
    get_ehr_prompt_repository,
    get_ehr_route_repository,
)
from app.routes.notes import (  # noqa: E402
    get_notes_repository as get_notes_route_notes_repository,
)
from app.routes.notes import (  # noqa: E402
    get_patient_repository as get_notes_route_patient_repository,
)
from app.routes.patients import (  # noqa: E402
    get_notes_repository as get_patients_notes_repository,
)
from app.routes.patients import (  # noqa: E402
    get_patient_repository,
    get_therapy_session_repository,
)
from app.routes.scheduling import (  # noqa: E402
    get_google_calendar_service,
    get_outside_session_repository,
)
from app.routes.scheduling import (  # noqa: E402
    get_patient_repository as get_scheduling_patient_repository,
)
from app.routes.session_dictations import get_dictation_repository  # noqa: E402
from app.routes.sessions import (  # noqa: E402
    get_notes_repository as get_sessions_notes_repository,
)
from app.routes.sessions import (  # noqa: E402
    get_patient_repository as get_sessions_patient_repository,
)
from app.routes.sessions import (  # noqa: E402
    get_session_repository,
)
from app.routes.users import require_practice_admin  # noqa: E402
from app.scheduling_engine.repositories.appointment import (  # noqa: E402
    InMemoryAppointmentRepository,
)
from app.services import AuditService, MockEhrNavigationService, get_audit_service  # noqa: E402
from app.services.next_visit import NextVisit, get_next_visit  # noqa: E402
from app.services.recording_consent import (  # noqa: E402
    RecordingConsentGate,
    get_recording_consent_gate,
)
from fastapi.testclient import TestClient  # noqa: E402

from tests.audit_fakes import RecordingAudit  # noqa: E402
from tests.calendar_oauth_fakes import FakePkceRedis  # noqa: E402


@pytest.fixture(autouse=True)
def fake_pkce_redis(monkeypatch: pytest.MonkeyPatch) -> FakePkceRedis:
    """Give every test a working PKCE verifier store.

    Autouse because a calendar connect spans two requests that have to agree:
    without a store the authorization half cannot keep the verifier it was
    handed, and the exchange half has nothing to present to Google. Tests that
    only touch one half still need it, since either half alone will raise.
    """
    redis = FakePkceRedis()
    monkeypatch.setattr(pkce_store, "get_redis_client", lambda: redis)
    return redis


@pytest.fixture(autouse=True)
def portal_modules_all_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """A practice that has not narrowed its portal: every module on.

    Autouse because every patient route of a portal module asks the practice's
    settings first (``app.portal.module_gate``), and this suite has no
    platform table to ask. The gate itself is proven in
    ``test_portal_module_gate.py``, which replaces this answer.
    """
    monkeypatch.setattr(
        portal_module_gate, "portal_settings_for_schema", lambda _schema: NOT_OFFERED
    )


@pytest.fixture(autouse=True)
def no_practice_portal_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    """A practice with no portal host of its own, so links use the default origin.

    Autouse because every portal link asks for the practice's primary host
    first (``app.portal.factory``), and this suite has no platform table to
    ask. The lookup and the links on a practice's host are proven against
    Postgres in ``tests_integration/database/test_portal_hosts_db.py``.
    """
    monkeypatch.setattr(portal_practice_hosts, "primary_portal_host_for_slug", lambda _slug: None)


@pytest.fixture(autouse=True)
def practice_admins(monkeypatch: pytest.MonkeyPatch) -> InMemoryPracticeAdminRepository:
    """A practice whose owner has made nobody an admin, unless a test grants it.

    Autouse because the owner-or-admin check (``app.routes.users``) asks the
    practice's own schema, and this suite stands a mock in for the session,
    whose every answer would read as a grant. A test that needs an admin takes
    this fixture and grants one. The table itself is proven against Postgres
    in ``tests_integration/api/test_practice_admin_routes.py``.
    """
    repo = InMemoryPracticeAdminRepository()
    monkeypatch.setattr(app_repositories, "get_practice_admin_repository", lambda: repo)
    return repo


@pytest.fixture(autouse=True)
def practice_locations(monkeypatch: pytest.MonkeyPatch) -> InMemoryPracticeLocationRepository:
    """The practice's offices, in memory: the suite's session is a mock.

    Proven against Postgres in ``tests_integration/database/test_practice_locations_db.py``.
    """
    repo = InMemoryPracticeLocationRepository()
    monkeypatch.setattr(app_repositories, "get_practice_location_repository", lambda: repo)
    return repo


@pytest.fixture
def signed_in_as_practice_admin() -> Iterator[None]:
    """Pass the owner-or-admin check on the shared app, as the owner would.

    For suites about what a practice-content write does; who may make it is
    proven in ``test_practice_content_admin_gate.py``.
    """
    app.dependency_overrides[require_practice_admin] = lambda: None
    yield
    app.dependency_overrides.pop(require_practice_admin, None)


@pytest.fixture(autouse=True)
def clinician_is_primary(monkeypatch: pytest.MonkeyPatch) -> None:
    """The caller is primary on every client, owns no practice and may not bill for it.

    The suite's one clinician owns every in-memory client, and the mock session
    holds no grants. The other roles are tested against Postgres in
    ``TestWhatEachRoleMayDo`` (``tests_integration/api/test_patient_clinicians_routes.py``).
    """
    from app.models.enums import ClinicianRole
    from app.permissions import clinician_roles

    monkeypatch.setattr(
        clinician_roles,
        "roles_held",
        lambda _user_id, ids: dict.fromkeys(ids, ClinicianRole.PRIMARY),
    )
    monkeypatch.setattr(clinician_roles, "caller_is_owner_or_admin", lambda _user: False)
    monkeypatch.setattr(clinician_roles, "caller_bills", lambda _user: False)


@pytest.fixture(autouse=True)
def members_are_clinicians(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody is staff and nobody holds a role: the mock session would read every member as staff.

    Staff members are tested against Postgres
    (``tests_integration/api/test_practice_roles_routes.py``).
    """
    from app.permissions import practice_roles

    monkeypatch.setattr(practice_roles, "is_staff", lambda _session, _user_id: False)
    monkeypatch.setattr(practice_roles, "is_staff_here", lambda _user_id: False)
    monkeypatch.setattr(practice_roles, "holds_role_here", lambda _user_id, _role: False)


@pytest.fixture(autouse=True)
def no_client_merges(monkeypatch: pytest.MonkeyPatch) -> None:
    """No chart was merged away: the mock session holds no merge rows.

    Merges are tested against Postgres (``tests_integration/api/test_client_merge_routes.py``).
    """
    monkeypatch.setattr("app.routes.client_merge.merged_into", lambda _patient_id: None)


@pytest.fixture(autouse=True)
def mock_firebase_init() -> Any:
    """Prevent Firebase Admin SDK from making real network calls in tests.

    Patches at the source module AND at the import location in service.py
    so both direct and re-exported references are covered. Also clears
    the lru_cache to avoid stale state between tests.
    """
    initialize_firebase_app.cache_clear()

    with (
        patch("app.auth.firebase_init.initialize_firebase_app") as mock_init,
        patch("app.auth.service.initialize_firebase_app", mock_init),
    ):
        mock_init.return_value = MagicMock()
        yield mock_init


@pytest.fixture
def mock_consent_repo() -> InMemoryClientAiConsentRepository:
    """Clients' AI-notes answers, none on file unless a test records one."""
    return InMemoryClientAiConsentRepository()


@pytest.fixture
def mock_session_repo() -> InMemoryTherapySessionRepository:
    """Create a fresh in-memory session repository for each test."""
    return InMemoryTherapySessionRepository()


@pytest.fixture
def mock_appointment_repo() -> InMemoryAppointmentRepository:
    """The calendar the chart's next visit is read from."""
    return InMemoryAppointmentRepository()


@pytest.fixture
def mock_repo(mock_session_repo: InMemoryTherapySessionRepository) -> InMemoryPatientRepository:
    """Create a fresh in-memory repository for each test."""
    return InMemoryPatientRepository(session_repo=mock_session_repo)


@pytest.fixture
def mock_mapping_repo() -> InMemoryPatientSourceMappingRepository:
    """Remembered source identifiers, fresh for each test."""
    return InMemoryPatientSourceMappingRepository()


@pytest.fixture
def mock_problem_repo() -> InMemoryPatientProblemRepository:
    """Fresh in-memory problem list for each test."""
    return InMemoryPatientProblemRepository()


@pytest.fixture
def mock_coverage_repo() -> InMemoryPatientCoverageRepository:
    """No client has coverage on file unless a test puts one there."""
    return InMemoryPatientCoverageRepository()


@pytest.fixture
def mock_notes_repo(mock_session_repo: InMemoryTherapySessionRepository) -> InMemoryNotesRepository:
    """Create a fresh in-memory notes repository for each test.

    Pre-grants universal access so legacy tests that pre-date the
    patient_clinicians model keep working unchanged. Tests that
    specifically exercise access control should use a
    ``InMemoryNotesRepository()`` constructed inline (or
    :meth:`InMemoryNotesRepository.grant_access` with specific
    ``(patient_id, user_id)`` pairs) — the IDOR regression test in
    ``test_routes_notes.py`` does this.
    """
    repo = InMemoryNotesRepository(session_repo=mock_session_repo)
    repo.grant_all_access()
    return repo


@pytest.fixture
def mock_dictation_repo() -> InMemorySessionDictationRepository:
    """A fresh in-memory session dictation repository for each test."""
    return InMemorySessionDictationRepository()


@pytest.fixture
def mock_chat_repo() -> InMemoryChatRepository:
    """Create a fresh in-memory chat repository for each test (THERAPY-bhv).

    Pre-grants universal access so existing chat tests that pre-date
    the patient_clinicians model keep working unchanged. Tests that
    specifically exercise access control should use a fresh
    ``InMemoryChatRepository()`` constructed inline (or
    :meth:`InMemoryChatRepository.grant_access` with specific
    ``(patient_id, user_id)`` pairs) — the IDOR regression tests in
    ``test_routes_chat.py`` do this.
    """
    repo = InMemoryChatRepository()
    repo.grant_all_access()
    return repo


@pytest.fixture
def mock_llm_usage_repo() -> InMemoryLlmUsageRepository:
    """Create a fresh in-memory LLM usage repository for each test (THERAPY-f6eg)."""
    return InMemoryLlmUsageRepository()


@pytest.fixture
def mock_user_id() -> str:
    """Default test user ID."""
    return "test-user-123"


@pytest.fixture
def mock_user(mock_user_id: str) -> User:
    """Create a test user with BAA accepted."""
    return User(
        id=mock_user_id,
        email="test@example.com",
        name="Test Therapist",
        created_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_accepted_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_version="2024-01-01",
    )


@pytest.fixture
def mock_user_repo() -> InMemoryUserRepository:
    """Create a fresh in-memory user repository for each test."""
    return InMemoryUserRepository()


@pytest.fixture
def mock_clinician_profile_repo() -> InMemoryClinicianProfileRepository:
    """Create a fresh in-memory clinician profile repository for each test."""
    return InMemoryClinicianProfileRepository()


@pytest.fixture
def mock_allowlist_repo() -> InMemoryAllowlistRepository:
    """Create a fresh in-memory allowlist repository for each test."""
    return InMemoryAllowlistRepository()


@pytest.fixture
def mock_identity_repo(mock_user_id: str) -> InMemoryIdentityRepository:
    """Identity repo pre-linked so mock_user.id resolves to a Firebase uid.

    The default test user is treated as a legacy-backfill record:
    ``(firebase, mock_user_id) -> mock_user_id``. Tests that need a
    post-indirection user (Pablo uuid distinct from Firebase uid) can
    re-link by clearing ``_mappings`` and calling ``link`` directly.
    """
    repo = InMemoryIdentityRepository()
    repo.link("firebase", mock_user_id, mock_user_id)
    return repo


@pytest.fixture
def mock_ehr_route_repo() -> InMemoryEhrRouteRepository:
    """Create a fresh in-memory EHR route repository for each test."""
    return InMemoryEhrRouteRepository()


@pytest.fixture
def mock_ehr_prompt_repo() -> InMemoryEhrPromptRepository:
    """Create a fresh in-memory EHR prompt repository for each test."""
    return InMemoryEhrPromptRepository()


@pytest.fixture
def mock_ehr_navigation_service() -> MockEhrNavigationService:
    """Create a mock EHR navigation service for testing."""
    return MockEhrNavigationService()


@pytest.fixture
def recording_audit() -> RecordingAudit:
    """An audit service that keeps what it was asked to record."""
    return RecordingAudit()


@pytest.fixture
def mock_audit_service() -> AuditService:
    """Create a mock audit service for testing."""
    mock_db = MagicMock()
    mock_db.collection.return_value.document.return_value.set = MagicMock()
    return AuditService(mock_db)


def audited_entries(service: AuditService) -> list[AuditLogEntry]:
    """Every entry ``mock_audit_service`` persisted, in order.

    A list view writes its rows through ``append_many`` (one trip per page);
    everything else goes through ``append``. A test asserting on what was
    audited should not care which, so read both.
    """
    repo = service._repo
    entries: list[AuditLogEntry] = [call.args[0] for call in repo.append.call_args_list]
    for call in repo.append_many.call_args_list:
        entries.extend(call.args[0])
    return entries


@pytest.fixture
def audit_repo() -> InMemoryAuditRepository:
    """In-memory audit storage, for a test that reads back what was audited."""
    return InMemoryAuditRepository()


@pytest.fixture
def packets() -> InMemoryIntakePacketRepository:
    return InMemoryIntakePacketRepository()


@pytest.fixture
def admin_user() -> User:
    """Create a test admin user."""
    return User(
        id="admin-user-123",
        email="admin@example.com",
        name="Admin User",
        created_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_accepted_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        baa_version="2024-01-01",
        is_platform_admin=True,
    )


@pytest.fixture
def mock_session_data() -> dict[str, Any]:
    """Create a mock session document for admin export tests."""
    return {
        "id": "session-123",
        "user_id": "user-123",
        "patient_id": "patient-123",
        "session_date": "2024-01-15T14:30:00Z",
        "session_number": 1,
        "status": "finalized",
        "quality_rating": 2,
        "finalized_at": "2024-01-15T14:45:00Z",
        "created_at": "2024-01-15T14:30:00Z",
        "transcript": {"format": "text", "content": "Session transcript content."},
        "redacted_transcript": "Patient <PERSON_1> discussed anxiety.",
        "redacted_soap_note": {
            "subjective": "<PERSON_1> reports anxiety.",
            "objective": "Patient appeared calm.",
            "assessment": "Anxiety improving.",
            "plan": "Continue therapy.",
        },
    }


@pytest.fixture
def client(
    mock_repo: InMemoryPatientRepository,
    mock_session_repo: InMemoryTherapySessionRepository,
    mock_notes_repo: InMemoryNotesRepository,
    mock_chat_repo: InMemoryChatRepository,
    mock_llm_usage_repo: InMemoryLlmUsageRepository,
    mock_user_id: str,
    mock_user: User,
    mock_user_repo: InMemoryUserRepository,
    mock_clinician_profile_repo: InMemoryClinicianProfileRepository,
    mock_allowlist_repo: InMemoryAllowlistRepository,
    mock_identity_repo: InMemoryIdentityRepository,
    mock_audit_service: AuditService,
    mock_ehr_route_repo: InMemoryEhrRouteRepository,
    mock_ehr_prompt_repo: InMemoryEhrPromptRepository,
    mock_ehr_navigation_service: MockEhrNavigationService,
    mock_mapping_repo: InMemoryPatientSourceMappingRepository,
    mock_problem_repo: InMemoryPatientProblemRepository,
    mock_dictation_repo: InMemorySessionDictationRepository,
    mock_coverage_repo: InMemoryPatientCoverageRepository,
    mock_appointment_repo: InMemoryAppointmentRepository,
    mock_consent_repo: InMemoryClientAiConsentRepository,
) -> Any:
    """Create a TestClient with mocked dependencies."""
    # Override dependencies
    app.dependency_overrides[get_patient_repository] = lambda: mock_repo
    app.dependency_overrides[get_patient_coverage_repository] = lambda: mock_coverage_repo
    app.dependency_overrides[get_problem_repository] = lambda: mock_problem_repo
    app.dependency_overrides[get_sessions_patient_repository] = lambda: mock_repo
    app.dependency_overrides[get_therapy_session_repository] = lambda: mock_session_repo
    app.dependency_overrides[get_next_visit] = lambda: NextVisit(
        mock_session_repo, mock_appointment_repo
    )
    app.dependency_overrides[get_session_repository] = lambda: mock_session_repo
    app.dependency_overrides[get_sessions_notes_repository] = lambda: mock_notes_repo
    app.dependency_overrides[get_dictation_repository] = lambda: mock_dictation_repo
    app.dependency_overrides[get_patients_notes_repository] = lambda: mock_notes_repo
    app.dependency_overrides[get_notes_route_notes_repository] = lambda: mock_notes_repo
    app.dependency_overrides[get_notes_route_patient_repository] = lambda: mock_repo
    app.dependency_overrides[get_chat_route_chat_repository] = lambda: mock_chat_repo
    app.dependency_overrides[get_chat_route_llm_usage_repository] = lambda: mock_llm_usage_repo
    app.dependency_overrides[get_chat_route_notes_repository] = lambda: mock_notes_repo
    app.dependency_overrides[get_chat_route_patient_repository] = lambda: mock_repo
    app.dependency_overrides[get_current_user_id] = lambda: mock_user_id
    app.dependency_overrides[require_mfa] = lambda: {"uid": mock_user_id, "firebase": {}}
    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_current_user_no_mfa] = lambda: mock_user
    app.dependency_overrides[require_baa_acceptance] = lambda: mock_user
    app.dependency_overrides[require_admin] = lambda: mock_user
    # Routes that touch tenant-scoped tables (chat, notes, patients, ...)
    # depend on ``get_tenant_context`` so the GUC/RLS contract holds in
    # prod. Unit tests use in-memory repos that don't run SQL, so the
    # GUC isn't load-bearing here — just hand back a populated
    # TenantContext so the dep resolves.
    app.dependency_overrides[get_tenant_context] = lambda: TenantContext(
        user_id=mock_user_id,
        practice_id="test-practice",
        practice_schema="practice_test",
    )
    app.dependency_overrides[require_active_subscription] = lambda: mock_user
    app.dependency_overrides[get_user_repository] = lambda: mock_user_repo
    app.dependency_overrides[get_clinician_profile_repository] = lambda: mock_clinician_profile_repo
    app.dependency_overrides[get_allowlist_repository] = lambda: mock_allowlist_repo
    app.dependency_overrides[get_identity_repository] = lambda: mock_identity_repo
    app.dependency_overrides[get_audit_service] = lambda: mock_audit_service
    # Nobody is away unless a test says so: the real acknowledger reads the
    # database, which these tests do not have.
    app.dependency_overrides[get_away_acknowledger] = NoAwayAcknowledgment
    app.dependency_overrides[get_ehr_route_repository] = lambda: mock_ehr_route_repo
    app.dependency_overrides[get_ehr_prompt_repository] = lambda: mock_ehr_prompt_repo
    app.dependency_overrides[get_ehr_navigation_service] = lambda: mock_ehr_navigation_service
    app.dependency_overrides[get_patient_source_mapping_repository] = lambda: mock_mapping_repo
    # Default to "no Google Calendar connected" so scheduling-route tests
    # that don't care about Google sync stay deterministic and DB-free.
    # Tests exercising the sync behavior override this per-test.
    mock_gcal_service = MagicMock()
    mock_gcal_service.push_appointment.return_value = None
    mock_gcal_service.delete_event.return_value = False
    # No busy grant, and no outside sessions: slot lists come from rules
    # and appointments alone unless a test says otherwise.
    mock_gcal_service.busy_calendars.return_value = None
    app.dependency_overrides[get_google_calendar_service] = lambda: mock_gcal_service
    app.dependency_overrides[get_outside_session_repository] = (
        InMemoryExternalCalendarEventRepository
    )
    # The practice setting lives on the platform practice row, which these
    # tests have no database for. Off unless a test turns it on.
    app.dependency_overrides[get_recording_consent_gate] = lambda: RecordingConsentGate(
        asks_clients=False, accepts_verbal=True
    )
    app.dependency_overrides[get_client_ai_consent_repository] = lambda: mock_consent_repo

    # Create client
    test_client = TestClient(app)

    yield test_client

    # Cleanup
    app.dependency_overrides.clear()


@pytest.fixture
def scheduling_patients(
    client: TestClient, mock_repo: InMemoryPatientRepository, mock_user_id: str
) -> None:
    """``patient-1`` and ``patient-2`` on the caller's list, for tests that book them."""
    for patient_id in ("patient-1", "patient-2"):
        now = datetime(2026, 1, 1, tzinfo=UTC)
        mock_repo.create(
            Patient(
                id=patient_id,
                first_name="Test",
                last_name="Client",
                created_at=now,
                updated_at=now,
                session_count=0,
            ),
            mock_user_id,
        )
    app.dependency_overrides[get_scheduling_patient_repository] = lambda: mock_repo


@pytest.fixture
def sample_patient_data() -> dict[str, Any]:
    """Sample valid patient data for testing."""
    return {
        "first_name": "John",
        "last_name": "Doe",
        "email": "john.doe@example.com",
        "phone": "(555) 123-4567",
        "status": "active",
        "date_of_birth": "1980-05-15T00:00:00Z",
    }
