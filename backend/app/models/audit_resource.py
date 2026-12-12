# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What an audit row is about. Import it from ``app.models.audit``, which re-exports it."""

from enum import StrEnum


class ResourceType(StrEnum):
    """Resource types for audit logging."""

    PATIENT = "patient"
    SESSION = "session"
    APPOINTMENT = "appointment"
    EHR_ROUTE = "ehr_route"
    SELF = "self"
    TENANT_EXPORT = "tenant_export"
    IMPORT_RUN = "import_run"
    CHAT_CONVERSATION = "chat_conversation"
    PATIENT_DOCUMENT = "patient_document"
    PATIENT_INTAKE_SUBMISSION = "patient_intake_submission"
    INTAKE_PACKET_VERSION = "intake_packet_version"
    INTAKE_DOCUMENT = "intake_document"
    INSTRUMENT_LICENSE_ATTESTATION = "instrument_license_attestation"
    PATIENT_INTAKE_ASSIGNMENT = "patient_intake_assignment"
    PATIENT_COVERAGE = "patient_coverage"
    PATIENT_MESSAGE_THREAD = "patient_message_thread"
    REFILL_REQUEST = "refill_request"
    AWAY_PERIOD = "away_period"
    HOMEWORK_ASSIGNMENT = "homework_assignment"
    WAITLIST_ENTRY = "waitlist_entry"
    INBOX_ITEM = "inbox_item"
    INVITATION = "invitation"
    PRACTICE_PORTAL = "practice_portal"
    PRACTICE = "practice"
    NOTE_TYPE = "note_type"
    CLAIM = "claim"
    CLAIM_EXPORT = "claim_export"
    GROUP = "group"
    BILLING_PERIOD_EXPORT = "billing_period_export"
    BILLING_REPORT = "billing_report"
    CREDENTIAL_RECORD = "credential_record"
    PAYER_PARTICIPATION = "payer_participation"
    COVERAGE_UPLOAD = "coverage_upload"
