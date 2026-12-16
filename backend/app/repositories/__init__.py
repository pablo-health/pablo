# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Repository pattern for data access.

Factory functions return the PostgreSQL implementation. Business logic never
imports a concrete repository class directly -- always use these factories.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from ..diagnostics.definition_provider import DbDefinitionProvider
    from ..practice_locations.repository import PracticeLocationRepository
    from ..scheduling_engine.repositories.appointment import AppointmentRepository
    from ..scheduling_engine.repositories.appointment_type import AppointmentTypeRepository
    from ..scheduling_engine.repositories.availability_rule import AvailabilityRuleRepository
    from .claim_receipts import ClaimReceiptRepository
    from .claims import ClaimRepository
    from .client_ai_consent import ClientAiConsentRepository
    from .coverage import PatientCoverageRepository, PayerRepository
    from .diagnostic_assessment import DiagnosticAssessmentRepository
    from .external_calendar_event import ExternalCalendarEventRepository
    from .google_calendar_token import GoogleCalendarTokenRepository
    from .ical_sync_config import ICalSyncConfigRepository
    from .outcome_measure import OutcomeMeasureRepository
    from .patient_payment import PatientPaymentRepository
    from .patient_source_mapping import PatientSourceMappingRepository
    from .postgres.compliance_document import PostgresComplianceDocumentRepository
    from .postgres.supervision import PostgresSupervisionRepository
    from .postgres.task import PostgresComplianceItemRepository, PostgresTaskRepository
    from .postgres.telehealth_connection import PostgresZoomConnectionStore
    from .remittance_hold import RemittanceHoldRepository
    from .session_dictation import SessionDictationRepository

from .allowlist import (
    AllowlistRepository,
    InMemoryAllowlistRepository,
)
from .booking_link import (
    BookingLinkRepository,
    InMemoryBookingLinkRepository,
)
from .chart_history import (
    ChartHistoryRepository,
    InMemoryChartHistoryRepository,
)
from .chart_proposals import (
    ChartProposalRepository,
    InMemoryChartProposalRepository,
)
from .chat import (
    ChatRepository,
    InMemoryChatRepository,
)
from .clinician_profile import (
    ClinicianProfile,
    ClinicianProfileRepository,
    InMemoryClinicianProfileRepository,
)
from .ehr_prompt import (
    EhrPromptRepository,
    InMemoryEhrPromptRepository,
)
from .ehr_route import (
    EhrRouteRepository,
    InMemoryEhrRouteRepository,
)
from .identity import (
    IdentityRepository,
    InMemoryIdentityRepository,
)
from .inbox_item_state import (
    InboxItemStateRepository,
    InMemoryInboxItemStateRepository,
)
from .instrument_license import (
    InMemoryInstrumentLicenseRepository,
    InstrumentLicenseRepository,
)
from .intake_blank_form import (
    InMemoryIntakeBlankFormRepository,
    IntakeBlankFormRepository,
)
from .intake_document import (
    InMemoryIntakeDocumentRepository,
    IntakeDocumentRepository,
)
from .intake_packet import (
    InMemoryIntakePacketRepository,
    IntakePacketRepository,
)
from .llm_usage import (
    InMemoryLlmUsageRepository,
    LlmUsageRepository,
)
from .medication import (
    InMemoryMedicationRepository,
    MedicationRepository,
)
from .note import (
    InMemoryNotesRepository,
    NotesRepository,
)
from .patient import (
    InMemoryPatientRepository,
    PatientRepository,
)
from .patient_document import (
    InMemoryPatientDocumentRepository,
    PatientDocumentRepository,
)
from .patient_intake_artifact import (
    ArtifactSlotTakenError,
    DocumentAlreadyAttachedError,
    InMemoryPatientIntakeArtifactRepository,
    PatientIntakeArtifactRepository,
)
from .patient_intake_assignment import (
    InMemoryPatientIntakeAssignmentRepository,
    PatientIntakeAssignmentRepository,
)
from .patient_intake_signature import (
    InMemoryPatientIntakeSignatureRepository,
    PatientIntakeSignatureRepository,
)
from .patient_intake_submission import (
    InMemoryPatientIntakeSubmissionRepository,
    PatientIntakeSubmissionRepository,
)
from .patient_message import (
    InMemoryPatientMessageRepository,
    PatientMessageAccessDeniedError,
    PatientMessageRepository,
)
from .patient_preference import (
    InMemoryPatientPreferenceRepository,
    PatientPreferenceRepository,
)
from .patient_problem import (
    InMemoryPatientProblemRepository,
    PatientProblemRepository,
)
from .practice_admin import PracticeAdminRepository
from .practice_note_type import (
    InMemoryPracticeNoteTypeRepository,
    PracticeNoteTypeRepository,
    StoredNoteType,
)
from .refill_request import (
    InMemoryRefillRequestRepository,
    RefillRequestRepository,
)
from .session import (
    InMemoryTherapySessionRepository,
    TherapySessionRepository,
)
from .user import (
    InMemoryUserRepository,
    UserRepository,
)


def _get_pg_session() -> Session:
    """Get the request-scoped PostgreSQL session."""
    from ..db import get_db_session

    return get_db_session()


def get_user_repository() -> UserRepository:
    """Get user repository instance."""
    from .postgres.user import PostgresUserRepository

    return PostgresUserRepository(_get_pg_session())


def get_identity_repository() -> IdentityRepository:
    """Get identity repository instance."""
    from .postgres.identity import PostgresIdentityRepository

    return PostgresIdentityRepository(_get_pg_session())


def get_allowlist_repository() -> AllowlistRepository:
    """Get allowlist repository instance."""
    from .postgres.allowlist import PostgresAllowlistRepository

    return PostgresAllowlistRepository(_get_pg_session())


def get_booking_link_repository() -> BookingLinkRepository:
    """Get booking link repository instance."""
    from .postgres.booking_link import PostgresBookingLinkRepository

    return PostgresBookingLinkRepository(_get_pg_session())


def get_patient_repository() -> PatientRepository:
    """Get patient repository instance."""
    from .postgres.patient import PostgresPatientRepository

    return PostgresPatientRepository(_get_pg_session())


def get_patient_payment_repository() -> PatientPaymentRepository:
    """Get card-on-file / charge-ledger repository instance."""
    from .postgres.patient_payment import PostgresPatientPaymentRepository

    return PostgresPatientPaymentRepository(_get_pg_session())


def get_payer_repository() -> PayerRepository:
    """Get the practice payer-list repository instance."""
    from .postgres.coverage import PostgresPayerRepository

    return PostgresPayerRepository(_get_pg_session())


def get_patient_coverage_repository() -> PatientCoverageRepository:
    """Get the per-client coverage repository instance."""
    from .postgres.coverage import PostgresPatientCoverageRepository

    return PostgresPatientCoverageRepository(_get_pg_session())


def get_claim_repository() -> ClaimRepository:
    """Get the claims repository instance."""
    from .postgres.claims import PostgresClaimRepository

    return PostgresClaimRepository(_get_pg_session())


def get_claim_receipt_repository() -> ClaimReceiptRepository:
    """Get the claim receipt (hop ledger) repository instance."""
    from .postgres.claim_receipts import PostgresClaimReceiptRepository

    return PostgresClaimReceiptRepository(_get_pg_session())


def get_remittance_hold_repository() -> RemittanceHoldRepository:
    """Get the remittance-hold repository instance."""
    from .postgres.remittance_hold import PostgresRemittanceHoldRepository

    return PostgresRemittanceHoldRepository(_get_pg_session())


def get_session_repository() -> TherapySessionRepository:
    """Get therapy session repository instance."""
    from .postgres.session import PostgresTherapySessionRepository

    return PostgresTherapySessionRepository(_get_pg_session())


def get_notes_repository() -> NotesRepository:
    """Get notes repository instance."""
    from .postgres.note import PostgresNotesRepository

    return PostgresNotesRepository(_get_pg_session())


def get_patient_document_repository() -> PatientDocumentRepository:
    """Get patient-document repository instance."""
    from .postgres.patient_document import PostgresPatientDocumentRepository

    return PostgresPatientDocumentRepository(_get_pg_session())


def get_ehr_prompt_repository() -> EhrPromptRepository:
    """Get EHR prompt repository instance."""
    from .postgres.ehr_prompt import PostgresEhrPromptRepository

    return PostgresEhrPromptRepository(_get_pg_session())


def get_ehr_route_repository() -> EhrRouteRepository:
    """Get EHR route repository instance."""
    from .postgres.ehr_route import PostgresEhrRouteRepository

    return PostgresEhrRouteRepository(_get_pg_session())


def get_appointment_repository() -> AppointmentRepository:
    """Get appointment repository instance."""
    from .postgres.appointment import PostgresAppointmentRepository

    return PostgresAppointmentRepository(_get_pg_session())


def get_availability_rule_repository() -> AvailabilityRuleRepository:
    """Get availability rule repository instance."""
    from .postgres.availability_rule import PostgresAvailabilityRuleRepository

    return PostgresAvailabilityRuleRepository(_get_pg_session())


def get_appointment_type_repository() -> AppointmentTypeRepository:
    """Get appointment type repository instance."""
    from .postgres.appointment_type import PostgresAppointmentTypeRepository

    return PostgresAppointmentTypeRepository(_get_pg_session())


def get_practice_location_repository() -> PracticeLocationRepository:
    """Get the practice's office repository."""
    from ..practice_locations.postgres import PostgresPracticeLocationRepository

    return PostgresPracticeLocationRepository(_get_pg_session())


def get_google_calendar_token_repository() -> GoogleCalendarTokenRepository:
    """Get Google Calendar token repository instance."""
    from .postgres.google_calendar_token import (
        PostgresGoogleCalendarTokenRepository,
    )

    return PostgresGoogleCalendarTokenRepository(_get_pg_session())


def get_zoom_connection_store() -> PostgresZoomConnectionStore:
    """Get the Zoom half of the telehealth connection store."""
    from .postgres.telehealth_connection import PostgresZoomConnectionStore

    return PostgresZoomConnectionStore(_get_pg_session())


def get_patient_source_mapping_repository() -> PatientSourceMappingRepository:
    """Get the remembered source-identifier-to-patient repository instance."""
    from .postgres.patient_source_mapping import PostgresPatientSourceMappingRepository

    return PostgresPatientSourceMappingRepository(_get_pg_session())


def get_external_calendar_event_repository() -> ExternalCalendarEventRepository:
    """Get the followed-calendar-event repository instance."""
    from .postgres.external_calendar_event import PostgresExternalCalendarEventRepository

    return PostgresExternalCalendarEventRepository(_get_pg_session())


# Former name, kept so existing callers keep working; remove once none remain.
get_ical_client_mapping_repository = get_patient_source_mapping_repository


def get_ical_sync_config_repository() -> ICalSyncConfigRepository:
    """Get iCal sync config repository instance."""
    from .postgres.ical_sync_config import PostgresICalSyncConfigRepository

    return PostgresICalSyncConfigRepository(_get_pg_session())


def get_clinician_profile_repository() -> ClinicianProfileRepository:
    """Get clinician profile repository instance (postgres only)."""
    from .postgres.clinician_profile import PostgresClinicianProfileRepository

    return PostgresClinicianProfileRepository(_get_pg_session())


def get_task_repository() -> PostgresTaskRepository:
    """Get task repository instance (postgres only)."""
    from .postgres.task import PostgresTaskRepository

    return PostgresTaskRepository(_get_pg_session())


def get_compliance_item_repository() -> PostgresComplianceItemRepository:
    """The compliance view of the task table: its list is compliance tasks only."""
    from .postgres.task import PostgresComplianceItemRepository

    return PostgresComplianceItemRepository(_get_pg_session())


def get_compliance_document_repository() -> PostgresComplianceDocumentRepository:
    """Get compliance-document repository instance (postgres only)."""
    from .postgres.compliance_document import PostgresComplianceDocumentRepository

    return PostgresComplianceDocumentRepository(_get_pg_session())


def get_chat_repository() -> ChatRepository:
    """Get chat repository instance."""
    from .postgres.chat import PostgresChatRepository

    return PostgresChatRepository(_get_pg_session())


def get_instrument_license_repository() -> InstrumentLicenseRepository:
    """Get instrument licence attestation repository instance."""
    from .postgres.instrument_license import PostgresInstrumentLicenseRepository

    return PostgresInstrumentLicenseRepository(_get_pg_session())


def get_practice_admin_repository() -> PracticeAdminRepository:
    """Get practice admin grant repository instance."""
    from .postgres.practice_admin import PostgresPracticeAdminRepository

    return PostgresPracticeAdminRepository(_get_pg_session())


def get_practice_note_type_repository() -> PracticeNoteTypeRepository:
    """Get practice note-type repository instance."""
    from .postgres.practice_note_type import PostgresPracticeNoteTypeRepository

    return PostgresPracticeNoteTypeRepository(_get_pg_session())


def get_intake_blank_form_repository() -> IntakeBlankFormRepository:
    """Get intake blank-form repository instance."""
    from .postgres.intake_blank_form import PostgresIntakeBlankFormRepository

    return PostgresIntakeBlankFormRepository(_get_pg_session())


def get_intake_document_repository() -> IntakeDocumentRepository:
    """Get intake consent-document repository instance."""
    from .postgres.intake_document import PostgresIntakeDocumentRepository

    return PostgresIntakeDocumentRepository(_get_pg_session())


def get_intake_packet_repository() -> IntakePacketRepository:
    """Get intake packet repository instance."""
    from .postgres.intake_packet import PostgresIntakePacketRepository

    return PostgresIntakePacketRepository(_get_pg_session())


def get_llm_usage_repository() -> LlmUsageRepository:
    """Get LLM usage repository instance."""
    from .postgres.llm_usage import PostgresLlmUsageRepository

    return PostgresLlmUsageRepository(_get_pg_session())


def get_outcome_measure_repository() -> OutcomeMeasureRepository:
    """Get outcome measure repository instance."""
    from .postgres.outcome_measure import PostgresOutcomeMeasureRepository

    return PostgresOutcomeMeasureRepository(_get_pg_session())


def get_patient_intake_assignment_repository() -> PatientIntakeAssignmentRepository:
    """Get intake assignment repository instance."""
    from .postgres.patient_intake_assignment import (
        PostgresPatientIntakeAssignmentRepository,
    )

    return PostgresPatientIntakeAssignmentRepository(_get_pg_session())


def get_patient_intake_artifact_repository() -> PatientIntakeArtifactRepository:
    """Get intake artifact repository instance."""
    from .postgres.patient_intake_artifact import (
        PostgresPatientIntakeArtifactRepository,
    )

    return PostgresPatientIntakeArtifactRepository(_get_pg_session())


def get_patient_intake_signature_repository() -> PatientIntakeSignatureRepository:
    """Get intake signature repository instance."""
    from .postgres.patient_intake_signature import (
        PostgresPatientIntakeSignatureRepository,
    )

    return PostgresPatientIntakeSignatureRepository(_get_pg_session())


def get_patient_intake_submission_repository() -> PatientIntakeSubmissionRepository:
    """Get patient intake submission repository instance."""
    from .postgres.patient_intake_submission import (
        PostgresPatientIntakeSubmissionRepository,
    )

    return PostgresPatientIntakeSubmissionRepository(_get_pg_session())


def get_patient_message_repository() -> PatientMessageRepository:
    """Get secure patient messaging repository instance."""
    from .postgres.patient_message import PostgresPatientMessageRepository

    return PostgresPatientMessageRepository(_get_pg_session())


def get_refill_request_repository() -> RefillRequestRepository:
    """Get refill request repository instance."""
    from .postgres.refill_request import PostgresRefillRequestRepository

    return PostgresRefillRequestRepository(_get_pg_session())


def get_diagnostic_assessment_repository() -> DiagnosticAssessmentRepository:
    """Get diagnostic assessment repository instance."""
    from .postgres.diagnostic_assessment import PostgresDiagnosticAssessmentRepository

    return PostgresDiagnosticAssessmentRepository(_get_pg_session())


def get_diagnostic_definition_provider() -> DbDefinitionProvider:
    """Get a DB-backed diagnostic definition provider (platform schema)."""
    from ..diagnostics.definition_provider import DbDefinitionProvider

    return DbDefinitionProvider(_get_pg_session())


def get_client_ai_consent_repository() -> ClientAiConsentRepository:
    """Get the client AI-notes consent repository instance."""
    from .postgres.client_ai_consent import PostgresClientAiConsentRepository

    return PostgresClientAiConsentRepository(_get_pg_session())


def get_session_dictation_repository() -> SessionDictationRepository:
    """Get the session dictation repository instance."""
    from .postgres.session_dictation import PostgresSessionDictationRepository

    return PostgresSessionDictationRepository(_get_pg_session())


def get_medication_repository() -> MedicationRepository:
    from .postgres.medication import PostgresMedicationRepository

    return PostgresMedicationRepository(_get_pg_session())


def get_chart_history_repository() -> ChartHistoryRepository:
    from .postgres.chart_history import PostgresChartHistoryRepository

    return PostgresChartHistoryRepository(_get_pg_session())


def get_chart_proposal_repository() -> ChartProposalRepository:
    from .postgres.chart_proposals import PostgresChartProposalRepository

    return PostgresChartProposalRepository(_get_pg_session())


def get_patient_preference_repository() -> PatientPreferenceRepository:
    from .postgres.patient_preference import PostgresPatientPreferenceRepository

    return PostgresPatientPreferenceRepository(_get_pg_session())


def get_patient_problem_repository() -> PatientProblemRepository:
    from .postgres.patient_problem import PostgresPatientProblemRepository

    return PostgresPatientProblemRepository(_get_pg_session())


def get_inbox_item_state_repository() -> InboxItemStateRepository:
    """Get the Inbox item state repository instance."""
    from .postgres.inbox_item_state import PostgresInboxItemStateRepository

    return PostgresInboxItemStateRepository(_get_pg_session())


def get_supervision_repository() -> PostgresSupervisionRepository:
    """Get supervision-relationship repository instance (postgres only)."""
    from .postgres.supervision import PostgresSupervisionRepository

    return PostgresSupervisionRepository(_get_pg_session())


__all__ = [
    "AllowlistRepository",
    "ArtifactSlotTakenError",
    "BookingLinkRepository",
    "ChartHistoryRepository",
    "ChartProposalRepository",
    "ChatRepository",
    "ClinicianProfile",
    "ClinicianProfileRepository",
    "DocumentAlreadyAttachedError",
    "EhrPromptRepository",
    "EhrRouteRepository",
    "IdentityRepository",
    "InMemoryAllowlistRepository",
    "InMemoryBookingLinkRepository",
    "InMemoryChartHistoryRepository",
    "InMemoryChartProposalRepository",
    "InMemoryChatRepository",
    "InMemoryClinicianProfileRepository",
    "InMemoryEhrPromptRepository",
    "InMemoryEhrRouteRepository",
    "InMemoryIdentityRepository",
    "InMemoryInboxItemStateRepository",
    "InMemoryInstrumentLicenseRepository",
    "InMemoryIntakeBlankFormRepository",
    "InMemoryIntakeDocumentRepository",
    "InMemoryIntakePacketRepository",
    "InMemoryLlmUsageRepository",
    "InMemoryMedicationRepository",
    "InMemoryNotesRepository",
    "InMemoryPatientDocumentRepository",
    "InMemoryPatientIntakeArtifactRepository",
    "InMemoryPatientIntakeAssignmentRepository",
    "InMemoryPatientIntakeSignatureRepository",
    "InMemoryPatientIntakeSubmissionRepository",
    "InMemoryPatientMessageRepository",
    "InMemoryPatientPreferenceRepository",
    "InMemoryPatientProblemRepository",
    "InMemoryPatientRepository",
    "InMemoryPracticeNoteTypeRepository",
    "InMemoryRefillRequestRepository",
    "InMemoryTherapySessionRepository",
    "InMemoryUserRepository",
    "InboxItemStateRepository",
    "InstrumentLicenseRepository",
    "IntakeBlankFormRepository",
    "IntakeDocumentRepository",
    "IntakePacketRepository",
    "LlmUsageRepository",
    "MedicationRepository",
    "NotesRepository",
    "PatientDocumentRepository",
    "PatientIntakeArtifactRepository",
    "PatientIntakeAssignmentRepository",
    "PatientIntakeSignatureRepository",
    "PatientIntakeSubmissionRepository",
    "PatientMessageAccessDeniedError",
    "PatientMessageRepository",
    "PatientPreferenceRepository",
    "PatientProblemRepository",
    "PatientRepository",
    "PracticeAdminRepository",
    "PracticeNoteTypeRepository",
    "RefillRequestRepository",
    "StoredNoteType",
    "TherapySessionRepository",
    "UserRepository",
    "get_allowlist_repository",
    "get_appointment_repository",
    "get_appointment_type_repository",
    "get_availability_rule_repository",
    "get_booking_link_repository",
    "get_chart_history_repository",
    "get_chart_proposal_repository",
    "get_chat_repository",
    "get_claim_receipt_repository",
    "get_claim_repository",
    "get_client_ai_consent_repository",
    "get_clinician_profile_repository",
    "get_compliance_document_repository",
    "get_compliance_item_repository",
    "get_diagnostic_assessment_repository",
    "get_diagnostic_definition_provider",
    "get_ehr_prompt_repository",
    "get_ehr_route_repository",
    "get_external_calendar_event_repository",
    "get_google_calendar_token_repository",
    "get_ical_client_mapping_repository",
    "get_ical_sync_config_repository",
    "get_identity_repository",
    "get_inbox_item_state_repository",
    "get_instrument_license_repository",
    "get_intake_blank_form_repository",
    "get_intake_document_repository",
    "get_intake_packet_repository",
    "get_llm_usage_repository",
    "get_medication_repository",
    "get_notes_repository",
    "get_outcome_measure_repository",
    "get_patient_coverage_repository",
    "get_patient_document_repository",
    "get_patient_intake_artifact_repository",
    "get_patient_intake_assignment_repository",
    "get_patient_intake_signature_repository",
    "get_patient_intake_submission_repository",
    "get_patient_message_repository",
    "get_patient_payment_repository",
    "get_patient_preference_repository",
    "get_patient_problem_repository",
    "get_patient_repository",
    "get_patient_source_mapping_repository",
    "get_payer_repository",
    "get_practice_location_repository",
    "get_practice_note_type_repository",
    "get_refill_request_repository",
    "get_session_dictation_repository",
    "get_session_repository",
    "get_supervision_repository",
    "get_task_repository",
    "get_user_repository",
    "get_zoom_connection_store",
]
