# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Audit logging models for HIPAA compliance."""

import base64
import binascii
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from ..utcnow import utc_now_iso
from .audit_resource import ResourceType  # noqa: F401 — re-exported; callers import it from here


class AuditAction(StrEnum):
    """Actions tracked in audit log for HIPAA compliance."""

    # Patient operations
    PATIENT_CREATED = "patient_created"
    PATIENT_LISTED = "patient_listed"
    PATIENT_VIEWED = "patient_viewed"
    PATIENT_UPDATED = "patient_updated"
    PATIENT_DELETED = "patient_deleted"
    PATIENT_RESTORED = "patient_restored"
    PATIENT_EXPORTED = "patient_exported"
    PATIENT_PURGED = "patient_purged"
    # Two records of one client: compared, merged into one, and the merge undone.
    CLIENT_MERGE_PREVIEWED = "client_merge_previewed"
    CLIENT_MERGED = "client_merged"
    CLIENT_MERGE_UNDONE = "client_merge_undone"
    # The practice owner read who acted on this patient's record, and when.
    # Reading the trail is itself an access to it, so it lands in the trail.
    PATIENT_ACTIVITY_VIEWED = "patient_activity_viewed"
    # Chart closure (THERAPY-hek). Orthogonal to soft-delete: closing a
    # chart marks the clinical/administrative care episode as ended, but
    # the row stays live and the day-30 hard-purge clock (THERAPY-cgy)
    # is not advanced.
    CHART_CLOSED = "chart_closed"
    CHART_REOPENED = "chart_reopened"

    # Session operations
    SESSION_CREATED = "session_created"
    SESSION_LISTED = "session_listed"
    SESSION_VIEWED = "session_viewed"
    SESSION_UPDATED = "session_updated"
    # A session soft-deleted on its own brought back inside the undo window
    # (PABLO-ocvu), with the note that was tombstoned alongside it. Mirrors
    # PATIENT_RESTORED; a session that came back with its patient is covered
    # by that row, not this one.
    SESSION_RESTORED = "session_restored"
    SESSION_FINALIZED = "session_finalized"
    SESSION_RATING_UPDATED = "session_rating_updated"
    SESSION_TRANSCRIPT_UPLOADED = "session_transcript_uploaded"
    SESSION_AUDIO_UPLOADED = "session_audio_uploaded"
    # The SOAP note (clinical PHI) is written by the off-request generation
    # worker, not on the upload request — so the note's creation is audited
    # there, at the point the PHI actually comes into existence.
    SESSION_NOTE_GENERATED = "session_note_generated"
    # Signing and locking a note, adding to it after, and unlocking it to
    # correct an error. ``changes`` names the version or addendum by id; the
    # unlock reason is the clinician's words about the note and lives on the
    # signed version it superseded, never in the audit row.
    NOTE_SIGNED = "note_signed"
    NOTE_ADDENDUM_ADDED = "note_addendum_added"
    NOTE_UNLOCKED = "note_unlocked"
    # A session's note sent to be drafted again (new inputs, or more from the
    # clinician). The new draft is audited where it is written, as
    # SESSION_NOTE_GENERATED with ``redraft`` in ``changes``.
    NOTE_REDRAFT_REQUESTED = "note_redraft_requested"
    # A clip the clinician dictated about a session after its recording
    # stopped (``changes`` names it by id and length, never what it said), and
    # a read of what was dictated.
    SESSION_DICTATION_ADDED = "session_dictation_added"
    SESSION_DICTATIONS_VIEWED = "session_dictations_viewed"
    # Recorded session audio deleted by the per-practice audio retention
    # cron (THERAPY-ab7). The action value is defined here so audit-log
    # readers and dashboards render it consistently regardless of which
    # job entrypoint emitted the row.
    AUDIO_PURGED = "audio_purged"

    # iCal sync / EHR client import operations
    CLIENT_RESOLVED = "client_resolved"
    CLIENTS_IMPORTED = "clients_imported"
    # A sync run that surfaces unmatched external calendar events — each
    # carries a client_identifier (an external client name), so the read is
    # PHI-adjacent. The `changes` payload stays PHI-free (counts only); the
    # identifiers themselves are never recorded.
    ICAL_CALENDAR_SYNCED = "ical_calendar_synced"
    # One pass over everything a clinician's calendars can bring in — feeds,
    # the Google calendar Pablo writes to, the one it follows — run on
    # request rather than by the schedule. Counts only, as above.
    CALENDAR_SYNCED = "calendar_synced"
    # A therapist attesting that the Google account they connected is
    # covered by an agreement their own practice holds, which is what
    # permits a patient's name to be written onto that calendar. Recorded
    # as evidence rather than as a preference: it says who attested, when,
    # and which calendar account it covered, and it outlives the
    # connection it was made about.
    CALENDAR_NAME_DISCLOSURE_ATTESTED = "calendar_name_disclosure_attested"
    # Google Calendar disconnected: the grant revoked, the tokens and what
    # Pablo read from the calendar deleted. Counts of what went, nothing else.
    GOOGLE_CALENDAR_DISCONNECTED = "google_calendar_disconnected"

    # Appointment operations
    APPOINTMENT_CREATED = "appointment_created"
    APPOINTMENT_LISTED = "appointment_listed"
    APPOINTMENT_VIEWED = "appointment_viewed"
    APPOINTMENT_UPDATED = "appointment_updated"
    APPOINTMENT_CANCELLED = "appointment_cancelled"
    APPOINTMENT_SERIES_CREATED = "appointment_series_created"
    APPOINTMENT_SERIES_UPDATED = "appointment_series_updated"
    APPOINTMENT_SERIES_CANCELLED = "appointment_series_cancelled"
    # A client's own cancellation freed a slot and the open-slot event was
    # raised for it (scheduling_engine/services/open_slots.py). Written by the
    # system into the clinician's trail; the payload is the type id and the
    # derived modality, never anything about the client.
    APPOINTMENT_SLOT_OPENED = "appointment_slot_opened"

    # Admin operations
    EXPORT_QUEUE_VIEWED = "export_queue_viewed"
    EXPORT_ACTION_TAKEN = "export_action_taken"
    TENANT_EXPORTED = "tenant_exported"
    # The practice's Google Drive connected for its weekly copy (with the
    # attestation's version and wording), and disconnected.
    DRIVE_COPY_CONNECTED = "drive_copy_connected"
    DRIVE_COPY_DISCONNECTED = "drive_copy_disconnected"

    # Tenant management
    TENANT_LISTED = "tenant_listed"
    TENANT_VIEWED = "tenant_viewed"
    TENANT_DISABLED = "tenant_disabled"
    TENANT_ENABLED = "tenant_enabled"
    TENANT_DELETED = "tenant_deleted"
    # Offboarding scheduled but tenant is still active during the grace
    # window. Distinct from TENANT_DISABLED (which implies access cut)
    # and TENANT_DELETED (which implies the schema is gone).
    TENANT_OFFBOARD_SCHEDULED = "tenant_offboard_scheduled"

    # Tenant invitations — minted by platform admins to onboard a new
    # owner without a marketing-checkout round-trip. Lives in OSS so
    # a downstream deployment's overlay can log via the type-safe
    # AuditService API rather than persisting raw strings.
    INVITATION_CREATED = "invitation_created"
    INVITATION_REISSUED = "invitation_reissued"
    INVITATION_REVOKED = "invitation_revoked"
    INVITATION_ACCEPTED = "invitation_accepted"
    INVITATION_EMAIL_SWITCHED = "invitation_email_switched"

    # Practice/tenant configuration writes. Used for retention-policy
    # changes (e.g. per-practice audio retention slider — THERAPY-6k7)
    # and any future configurable retention surfaces. The `changes`
    # payload carries {field, previous, new} so audit readers can
    # reconstruct what was modified without storing PHI.
    RETENTION_UPDATED = "retention_updated"

    # EHR navigation
    EHR_NAVIGATE = "ehr_navigate"
    EHR_ROUTE_STEP_UPDATED = "ehr_route_step_updated"

    # User reading their own audit trail (meta-audit).
    SELF_AUDIT_VIEWED = "self_audit_viewed"

    # Per-user opt-in for chat quality review (THERAPY-8biz / opt-in
    # content capture). Recorded on every state change so the user can
    # see their own consent history. Payload carries no PHI — the
    # `changes` dict is the bare new state, e.g. ``{"opt_in": true}``.
    CHAT_QUALITY_REVIEW_OPT_IN = "chat_quality_review_opt_in"
    CHAT_QUALITY_REVIEW_OPT_OUT = "chat_quality_review_opt_out"
    CHAT_QUALITY_REVIEW_PURGE_REQUESTED = "chat_quality_review_purge_requested"

    # Per-user opt-in for quality review of session-derived notes
    # (session transcript + generated note text). Separate from the chat
    # consent above because session-derived content is a distinct surface;
    # recorded on every state change. Same no-PHI payload rule — `changes`
    # carries the bare new state, e.g. ``{"opt_in": true}``.
    SESSION_NOTES_QUALITY_REVIEW_OPT_IN = "session_notes_quality_review_opt_in"
    SESSION_NOTES_QUALITY_REVIEW_OPT_OUT = "session_notes_quality_review_opt_out"
    SESSION_NOTES_QUALITY_REVIEW_PURGE_REQUESTED = "session_notes_quality_review_purge_requested"

    # Per-user opt-in for quality review of email-reply drafting (the inbound
    # message plus the AI-drafted reply the clinician then edits). Separate from
    # chat and session-notes above because email correspondence is a distinct
    # surface a clinician may allow independently. Same no-PHI payload rule —
    # `changes` carries the bare new state, e.g. ``{"opt_in": true}``.
    INBOX_QUALITY_REVIEW_OPT_IN = "inbox_quality_review_opt_in"
    INBOX_QUALITY_REVIEW_OPT_OUT = "inbox_quality_review_opt_out"
    INBOX_QUALITY_REVIEW_PURGE_REQUESTED = "inbox_quality_review_purge_requested"

    # Onboarding milestones. Recorded regardless of whether PHI has been
    # touched — these are compliance events (BAA is a legal agreement, MFA
    # is a security control, security guide is a HIPAA § 164.308(a)(5)
    # training acknowledgment). Useful for detecting onboarding abandonment
    # (any user with onboarding_started but no baa_accepted row is stalled).
    ONBOARDING_STARTED = "onboarding_started"
    ONBOARDING_BAA_ACCEPTED = "onboarding_baa_accepted"
    ONBOARDING_MFA_ENROLLED = "onboarding_mfa_enrolled"
    ONBOARDING_SECURITY_GUIDE_ACKNOWLEDGED = "onboarding_security_guide_acknowledged"
    # A clinician who does not own the practice was shown that its agreement is in force.
    ONBOARDING_PRACTICE_AGREEMENT_NOTICE_SEEN = "onboarding_practice_agreement_notice_seen"
    ONBOARDING_COMPLETED = "onboarding_completed"

    # The practice owner changing the practice's display name, and choosing to
    # sign the current BAA again outside onboarding (typically after a rename,
    # so the agreement names the practice as it is now called). Neither touches
    # PHI; ``changes`` carries the old/new name or the BAA version.
    PRACTICE_RENAMED = "practice_renamed"
    BAA_RESIGNED = "baa_resigned"

    # The owner making a clinician a practice admin, or taking that away; the clinician's id only.
    PRACTICE_ADMIN_GRANTED = "practice_admin_granted"
    PRACTICE_ADMIN_REVOKED = "practice_admin_revoked"
    # A per-practice role granted or revoked, or a member made staff or a
    # clinician (app.routes.practice_roles). Ids, the role and the kinds only.
    PRACTICE_ROLE_GRANTED = "practice_role_granted"
    PRACTICE_ROLE_REVOKED = "practice_role_revoked"
    PRACTICE_MEMBER_KIND_CHANGED = "practice_member_kind_changed"
    # Joining and leaving (app.services.practice_invites, app.routes.practice_members). Ids only.
    PRACTICE_INVITE_CREATED = "practice_invite_created"
    PRACTICE_INVITE_REVOKED = "practice_invite_revoked"
    PRACTICE_INVITE_REDEEMED = "practice_invite_redeemed"
    PRACTICE_MEMBER_CLIENTS_VIEWED = "practice_member_clients_viewed"
    PRACTICE_MEMBER_REMOVED = "practice_member_removed"
    PRACTICE_OVERVIEW_VIEWED = "practice_overview_viewed"  # app.routes.practice_overview

    # A practice admin asking the host to install the latest release. No PHI;
    # ``changes`` carries the running and the requested version.
    SOFTWARE_UPDATE_REQUESTED = "software_update_requested"

    # The authorisation letting Pablo apply to insurance panels on a
    # clinician's behalf: sign her name to a payer's form, and ring the payer
    # to chase it. Not a HIPAA event — no PHI is involved — but the moment
    # Pablo acquires authority to act for someone with a third party, which is
    # exactly the kind of thing that has to be answerable for afterwards. The
    # revocation is recorded for the same reason and with the same weight: when
    # the authority ENDED is the half a complaint usually turns on.
    PAYER_AUTHORIZATION_SIGNED = "payer_authorization_signed"
    PAYER_AUTHORIZATION_REVOKED = "payer_authorization_revoked"

    # Account-recovery / authentication security events (HIPAA
    # § 164.308(a)(5)(ii)(C) login monitoring, § 164.312(b) audit controls).
    # A one-time backup code redeemed as the second factor is the highest-value
    # recovery path in the system — it mints an MFA-satisfied session, so the
    # event needs a durable, queryable record, not just an app log line.
    RECOVERY_CODE_REDEEMED = "recovery_code_redeemed"
    # A passwordless passkey assertion that minted a session. The primary
    # passwordless sign-in event, audited alongside recovery so login
    # monitoring covers the whole authenticator surface.
    PASSKEY_AUTHENTICATED = "passkey_authenticated"
    # The desktop recording app exchanged its one-time code for a session:
    # the app was opened and signed in. Written whether or not the device
    # enrolled, so "has this clinician ever used the recording app" has an
    # answer in their own audit trail. The payload is the enrollment outcome
    # and platform only.
    COMPANION_SIGNED_IN = "companion_signed_in"
    # That sign-in bound a device key to the account, or the clinician revoked
    # one. Device facts only (install id, platform, key storage), never a client.
    COMPANION_DEVICE_ENROLLED = "companion_device_enrolled"
    COMPANION_DEVICE_REVOKED = "companion_device_revoked"
    # One row per sign-in, whatever the method: written when the identity
    # provider's sign-in hook asks the backend whether the account may sign
    # in, which happens after every factor has been verified. The
    # factor-specific events above still record HOW; this records THAT.
    SIGNED_IN = "signed_in"
    # The account was signed out on every device: its own sign-out, or a
    # passkey added or removed. ``changes`` says which.
    SIGNED_OUT_EVERYWHERE = "signed_out_everywhere"

    # Patient-context chat (THERAPY-bhv). Two-tier audit policy per
    # docs/architecture/patient-context-chat-oss.md §10: lifecycle events
    # land in the audit log; per-turn detail lives on chat_messages rows.
    CHAT_CONVERSATION_CREATED = "chat_conversation_created"
    # Read-access event for the conversation-detail endpoint, which returns
    # full message bodies. Mirrors PATIENT_VIEWED / SESSION_VIEWED so chat
    # reads are audited like every other PHI-read content surface — record-level
    # ("which conversation").
    CHAT_CONVERSATION_VIEWED = "chat_conversation_viewed"
    # Read-access event for the conversation-LIST endpoint. The list surfaces no
    # message bodies, but each item carries a title that defaults to
    # "Chat about {patient_display_name}" — an identifier disclosure. So the list
    # is audited patient-scoped ("that the patient's chat index was viewed",
    # resource_id = patient_id), one row per patient per window, NOT one per
    # conversation: granularity matches what was disclosed (titles), not bodies.
    CHAT_CONVERSATION_LIST_VIEWED = "chat_conversation_list_viewed"
    CHAT_CONVERSATION_ARCHIVED = "chat_conversation_archived"
    CHAT_CONVERSATION_PURGED = "chat_conversation_purged"
    CHAT_CHART_PROMOTION = "chat_chart_promotion"
    CHAT_TURN_BLOCKED = "chat_turn_blocked"
    # One row PER TURN, and deliberately exempt from the read-coalescing
    # that collapses repeated clinician reads. The clinician surface
    # audits lifecycle only, because a clinician reading their own
    # patient's chart is the expected case and the per-turn detail lives
    # on the chat_messages rows. On the patient-principal surface the
    # actor is the subject, there is no clinician in the room to be
    # accountable, and "how often did this person talk to it, and when"
    # is itself the reviewable fact — so each turn gets its own row.
    # Metadata only: conversation id and turn sequence, never content.
    CHAT_TURN = "chat_turn"

    # Patient document upload (THERAPY-ak6m.2). UPLOAD_INITIATED fires
    # when a signed PUT URL is minted and the placeholder row inserted;
    # UPLOADED fires after the finalize step verifies the GCS object,
    # validates size/mime, and runs PyMuPDF text extraction. VIEWED,
    # DOWNLOADED, DELETED cover the read-side lifecycle. Payloads carry
    # ids + size + mime + category only — never filename or
    # extracted_text content.
    #
    # *_RESTRICTED variants fire for documents in the therapist_private
    # or psychotherapy_notes categories — both uploader-only, both
    # outside the standard patient-record release path. Splitting the
    # action lets compliance dashboards report on sensitive-document
    # access independently of the chart traffic, and gives us a hook
    # for category-specific retention policies later.
    PATIENT_DOCUMENT_UPLOAD_INITIATED = "patient_document_upload_initiated"
    PATIENT_DOCUMENT_UPLOADED = "patient_document_uploaded"
    PATIENT_DOCUMENT_VIEWED = "patient_document_viewed"
    PATIENT_DOCUMENT_VIEWED_RESTRICTED = "patient_document_viewed_restricted"
    PATIENT_DOCUMENT_DOWNLOADED = "patient_document_downloaded"
    PATIENT_DOCUMENT_DOWNLOADED_RESTRICTED = "patient_document_downloaded_restricted"
    PATIENT_DOCUMENT_DELETED = "patient_document_deleted"
    PATIENT_DOCUMENT_OCR_INVOKED = "patient_document_ocr_invoked"

    # Patient portal sign-in (``app.portal``). Two actors across three
    # events, which is why the names say what happened rather than who did
    # it: a clinician issues and withdraws an invitation, and the patient
    # redeems one.
    #
    # Redemption is an authentication event, the same shape as
    # RECOVERY_CODE_REDEEMED on the clinician side, and the one this path
    # cannot afford to be missing: a completed authentication that nothing
    # recorded is the § 164.312(b) gap.
    #
    # Payloads carry a random token handle and counts. Never the token, the
    # link, the code, the email address or the phone number — a handle
    # unlocks nothing on its own, and the rest are credentials or contact
    # details that belong in exactly one place each.
    PATIENT_PORTAL_INVITE_ISSUED = "patient_portal_invite_issued"
    PATIENT_PORTAL_INVITE_REVOKED = "patient_portal_invite_revoked"
    # The invitation as it would be sent — the client's first name and email
    # address rendered into the practice's wording — shown to the clinician
    # before sending. A read of contact details, so it goes on the record.
    PATIENT_PORTAL_INVITE_PREVIEWED = "patient_portal_invite_previewed"
    # A note drafted from a pasted transcript to show what a note type
    # produces, and returned without being saved. The transcript may be a
    # real visit, so the processing goes on the record; the row names the
    # note type, never the transcript or the draft.
    NOTE_TYPE_DRAFT_PREVIEWED = "note_type_draft_previewed"
    # A note type proposed from sample notes. The samples may be real
    # clients' notes, so the processing goes on the record; the row counts
    # the samples and names the reference compared against, never any text.
    NOTE_TYPE_DERIVED = "note_type_derived"
    PATIENT_PORTAL_SESSION_REDEEMED = "patient_portal_session_redeemed"

    # A clinician's messages badge asked how many conversations have
    # something unread. One number across every patient they can see; no
    # patient is named, so the row is about the clinician, not a chart.
    PATIENT_MESSAGE_UNREAD_COUNTED = "patient_message_unread_counted"

    # A practice turned its client portal on or off. Turning it off ends
    # every client's access at once, so when that happened, and who did it,
    # belongs on the record beside the invitations. The payload is the old
    # and new setting and nothing else.
    PRACTICE_PORTAL_OFFERING_CHANGED = "practice_portal_offering_changed"
    # The practice owner changed who client email is from or where clients'
    # replies go. Where replies land is where a client's words end up, so the
    # change belongs on the record. The payload is the three settings as
    # saved: a name, a mailbox name and a staff address.
    PRACTICE_EMAIL_SENDER_CHANGED = "practice_email_sender_changed"

    # The practice's own domains: one added, one chosen as primary, one
    # removed. The primary portal host is where clients' links lead, so who
    # changed it, and when, belongs on the record. The payload is hostnames
    # and the purpose they serve.
    PRACTICE_DOMAIN_ADDED = "practice_domain_added"
    PRACTICE_DOMAIN_MADE_PRIMARY = "practice_domain_made_primary"
    PRACTICE_DOMAIN_REMOVED = "practice_domain_removed"
    # A DNS check found a domain's ownership record. The payload is the
    # domains, nothing else.
    PRACTICE_DOMAIN_OWNERSHIP_CONFIRMED = "practice_domain_ownership_confirmed"
    # Every record a host needs has been in place for longer than the
    # deployment allows and the host is still not active. Recorded once per
    # such wait. The payload is the host, nothing else.
    PRACTICE_DOMAIN_STUCK = "practice_domain_stuck"
    # The domain reconciler job serving the hosts: a host's status moved
    # (payload: the host, its status before and after), a removed host's
    # serving was taken down and its row deleted (payload: the host), and a
    # domain's email sending identity changed state (payload: the domain and
    # the state). Recorded with the system as the actor.
    PRACTICE_DOMAIN_STATUS_CHANGED = "practice_domain_status_changed"
    PRACTICE_DOMAIN_RELEASED = "practice_domain_released"
    PRACTICE_DOMAIN_EMAIL_IDENTITY_CHANGED = "practice_domain_email_identity_changed"
    # One-click DNS setup: signed links to a domain's DNS provider were
    # handed out, and the practice came back from one. The payload is the
    # domains, nothing else.
    PRACTICE_DOMAIN_CONNECT_LINK_ISSUED = "practice_domain_connect_link_issued"
    PRACTICE_DOMAIN_CONNECT_RETURNED = "practice_domain_connect_returned"
    # The practice's website: a draft uploaded, a version published, and a
    # version put back live. The payload is the version, how many files and
    # how many bytes; never the files themselves.
    PRACTICE_SITE_DRAFT_SAVED = "practice_site_draft_saved"
    PRACTICE_SITE_PUBLISHED = "practice_site_published"
    PRACTICE_SITE_ROLLED_BACK = "practice_site_rolled_back"
    PRACTICE_SITE_SEARCH_VISIBILITY_CHANGED = "practice_site_search_visibility_changed"
    # The practice's "Book a session" link: where it goes and where it shows.
    # The payload is the booking link's id, whether an outside address is
    # set, and the two switches; never the address itself.
    PRACTICE_BOOKING_BUTTON_CHANGED = "practice_booking_button_changed"

    # A patient signed themselves out. The mirror image of
    # PATIENT_PORTAL_SESSION_REDEEMED and recorded for the same reason:
    # when a credential stopped working is as much a part of the access
    # record as when it started. The payload says how many sessions were
    # retired and whether this was one device or all of them; the token
    # handle is the most identifying thing in it.
    PATIENT_SESSION_REVOKED = "patient_session_revoked"

    # A patient asked for a fresh sign-in link without a clinician.
    #
    # Written ONLY when the request actually matched a patient with live
    # portal access, which is the one place this enum's usual "name what
    # happened" rule bends: a row for every attempt would make the audit
    # log the enumeration oracle the route refuses to be, since a row
    # scoped to a patient id says that patient exists. Requests that match
    # nothing leave a hashed handle in the application log and nothing
    # patient-scoped anywhere.
    PATIENT_ACCESS_RECOVERY_REQUESTED = "patient_access_recovery_requested"

    # A patient changed their own contact details or preferred name. The
    # payload is the list of FIELD NAMES that changed and nothing they were
    # set to — an address is PHI-adjacent and belongs on the chart row, not
    # in an audit payload.
    PATIENT_PROFILE_UPDATED = "patient_profile_updated"

    # The subset of that change which moved a DELIVERY CHANNEL: the address
    # an invite link is emailed to, or the number a step-up code is texted
    # to. Its own action because it is its own security event — whoever
    # controls the new address controls the next recovery — and the
    # clinician should see it on the chart's activity without having to
    # diff two profile writes. Old and new travel as salted hashes, so the
    # row proves a change happened and lets one value be tested against it,
    # without the log becoming a second copy of the patient's contact book.
    PATIENT_PROFILE_CONTACT_CHANGED = "patient_profile_contact_changed"

    # An answer about email was recorded; the payload is decision and source, never the wording.
    PATIENT_EMAIL_CONSENT_RECORDED = "patient_email_consent_recorded"

    # A patient submitted their intake form. The actor is the patient
    # themselves, so this is a write by the subject rather than a
    # clinician disclosure; the payload carries the submission id and the
    # patient id, never any answer.
    PATIENT_INTAKE_SUBMITTED = "patient_intake_submitted"

    # A clinician read a patient's intake submissions. The form carries
    # free text the patient wrote — what brings them in, and anything they
    # said was wrong about their name or date of birth — so opening it is a
    # disclosure of patient-authored content, audited like a chat read
    # rather than like a score. Patient-scoped: ``resource_id`` is the
    # patient id and the payload carries how many submissions came back,
    # never any of their words.
    PATIENT_INTAKE_SUBMISSION_VIEWED = "patient_intake_submission_viewed"

    # A clinician published a version of an intake form. Not a disclosure —
    # a form is the practice's own paperwork and holds nobody's answers — but
    # it is what every submission afterwards will be read against, so which
    # version went live and when is worth having on the record. The payload
    # carries the template and version ids and the number of items, never the
    # questions.
    INTAKE_TEMPLATE_PUBLISHED = "intake_template_published"

    # A clinician published a version of a consent document. Not a
    # disclosure — the text is the practice's own paperwork and names
    # nobody — but it is the exact wording every signature taken from then
    # on will be read back against, so which text went live and when is the
    # record that makes a signature mean something. The payload carries the
    # document key, the version number and the digest: the digest is how a
    # signed record names its text, so it is the identifier worth keeping,
    # and it is not the text itself.
    INTAKE_DOCUMENT_PUBLISHED = "intake_document_published"

    # A clinician recorded, or withdrew, the practice's permission to use a
    # use-restricted instrument. Not a disclosure — an instrument's rights
    # are a fact about the instrument and name nobody — but it is what
    # decided which measures a form published afterwards was allowed to ask,
    # so the pair is worth having in order. The payload carries the
    # instrument code and nothing else: the licence reference is the
    # practice's own note and stays on the row.
    INSTRUMENT_LICENSE_ATTESTED = "instrument_license_attested"
    INSTRUMENT_LICENSE_REVOKED = "instrument_license_revoked"

    # A clinician asked a patient to fill in a version of a form, or took
    # the request back. Both are writes ABOUT a patient rather than
    # disclosures to one, and the payload carries which version was asked
    # for — never a question and never an answer. Withdrawing is recorded
    # as well as sending, because "we stopped asking" is the fact a later
    # question about an unfinished form turns on.
    PATIENT_INTAKE_ASSIGNED = "patient_intake_assigned"
    PATIENT_INTAKE_WITHDRAWN = "patient_intake_withdrawn"

    # A patient saved an answer on a form they were asked to fill in. The
    # actor is the patient, so this is a write by the subject rather than a
    # disclosure, and the payload carries the id of the question answered —
    # never the answer.
    #
    # Coalesced per assignment: somebody works through a form a question at
    # a time, and a row per saved question would bury the events that carry
    # forensic weight. One row per visit, where a visit is a save that
    # follows a gap — see ``IntakeAssignmentService.save_answer``.
    PATIENT_INTAKE_DRAFT_SAVED = "patient_intake_draft_saved"

    # A patient typed their name against a consent document. The actor is
    # the patient, so this is a write by the subject rather than a
    # disclosure — and unlike a saved answer it is never coalesced: signing
    # is the event the whole record exists for, and two signatures minutes
    # apart are two agreements, not one sitting.
    #
    # The payload carries the document version that was signed and the role
    # it was signed in, and nothing else. Not the typed name: that is the
    # signature itself, it lives on the row, and copying it here would put a
    # person's name in a second place for no question it helps answer.
    PATIENT_CONSENT_SIGNED = "patient_consent_signed"

    # A client's answer about AI-assisted notes (recording, transcription and
    # drafting), recorded on the chart and read back. Separate from
    # PATIENT_CONSENT_SIGNED: there the patient signs a document themselves;
    # here somebody puts an answer on the record. The `changes` payload
    # carries the event id, the decision, the day it took effect and where it
    # came from — never free text.
    PATIENT_AI_CONSENT_RECORDED = "patient_ai_consent_recorded"
    PATIENT_AI_CONSENT_VIEWED = "patient_ai_consent_viewed"

    # A patient attached a file to a question that asked for one — a photo
    # of an insurance card, a form the practice asked them to send back.
    # The actor is the patient, so this is a write by the subject rather
    # than a disclosure.
    #
    # The payload carries the document's id and, for a card, which side it
    # is. Never the filename: people name files after what is in them, and
    # this is the six-year record. Removing one before the form is handed
    # in is recorded too — a file that arrived and then did not is a fact
    # somebody may later need to see.
    PATIENT_INTAKE_ARTIFACT_UPLOADED = "patient_intake_artifact_uploaded"
    PATIENT_INTAKE_ARTIFACT_REMOVED = "patient_intake_artifact_removed"

    # A clinician read the files a form collected: what each one is called,
    # how big it is, and which question it answers. A disclosure, so it is
    # recorded — but a narrow one beside the submission read, which carries
    # the patient's own words, so it is its own action rather than a second
    # ``PATIENT_INTAKE_SUBMISSION_VIEWED``.
    #
    # The payload carries how many files came back and nothing about any of
    # them. Never a filename: people name files after what is in them, and
    # this log is not the place to keep that. Coalesced, like the submission
    # read beside it — the card on the chart fires this on every visit and
    # every refetch, and the disclosure has whole-form granularity anyway.
    PATIENT_INTAKE_ARTIFACTS_VIEWED = "patient_intake_artifacts_viewed"

    # The review cycle: what a clinician did with a form after reading it.
    # None of these is a disclosure — they are writes ABOUT a patient — and
    # every payload carries item ids and nothing else. Never the note the
    # clinician typed, and never the value they entered: the note is the
    # practice's own words on a row the patient reads, the value is a
    # clinical answer, and the compliance log is not a second copy of
    # either.
    #
    # ``INTAKE_CLINICIAN_ENTRY`` is the one worth reading twice. It records
    # that an answer on a patient's form was not the patient's — which is
    # the fact a later reader of that chart most needs and least expects.
    INTAKE_CORRECTION_REQUESTED = "intake_correction_requested"
    INTAKE_ACCEPTED = "intake_accepted"
    INTAKE_CLINICIAN_ENTRY = "intake_clinician_entry"

    # An accepted form's answers proposed chart updates, and a clinician
    # decided one. The first carries how many were proposed and whether the
    # written answers were read; the second the field and the decision. Never
    # an answer or a proposed text.
    INTAKE_CHART_UPDATES_PROPOSED = "intake_chart_updates_proposed"
    INTAKE_CHART_UPDATE_DECIDED = "intake_chart_update_decided"

    # A clinician opened the review of a form: every answer on it, the
    # earlier answers each one replaced, and what was asked for and by
    # whom. Wider than the submission read beside it, which is why it is
    # its own action rather than a reuse of
    # ``PATIENT_INTAKE_SUBMISSION_VIEWED``. A disclosure, and audited like
    # one; the payload carries how many answers came back and not one of
    # them.
    INTAKE_REVIEW_VIEWED = "intake_review_viewed"

    # A clinician took a form out of the product as a file: every answer,
    # the answers each one replaced, the evidence behind every signature,
    # and the log. Wider than the review read and, unlike it, the content
    # leaves — so it is recorded as its own disclosure rather than folded
    # into ``INTAKE_REVIEW_VIEWED``, and a later question about where a
    # form went has a row to answer from. The payload carries which version
    # was exported and nothing that was on it.
    INTAKE_PACKET_EXPORTED = "intake_packet_exported"

    # A patient handed a reopened form back in. The actor is the patient,
    # so this is a write by the subject; it sits beside the ordinary
    # ``PATIENT_INTAKE_SUBMITTED`` rather than replacing it, because the two
    # say different things — one that a form arrived, the other that what
    # the practice asked for was done. The payload carries the ids of the
    # questions that were redone.
    PATIENT_INTAKE_CORRECTED = "patient_intake_corrected"

    # Secure patient messaging. Both principals write these: a patient
    # starting a thread or sending into one, and a clinician replying. The
    # actor is what ``actor_type`` separates, so the action names say what
    # happened rather than who did it.
    #
    # Payloads carry the thread id, the message id and counts — never the
    # subject a patient typed and never a word of a body. The whole point of
    # the store is that the words live in one place; copying them into the
    # compliance record would put them in two.
    #
    # There is no VIEWED event on the patient's own side, and that is
    # settled rather than missing: a patient reading their own record is not
    # a disclosure to audit. THREAD_VIEWED below is the clinician opening a
    # thread, which is — the same reason ``CHAT_CONVERSATION_VIEWED`` exists.
    PATIENT_MESSAGE_THREAD_CREATED = "patient_message_thread_created"
    PATIENT_MESSAGE_SENT = "patient_message_sent"
    # The patient marking what the practice sent them as read. Audited for
    # non-repudiation: "this was delivered and opened" is the fact a later
    # dispute turns on, and nothing else in the system records it.
    PATIENT_MESSAGE_THREAD_READ = "patient_message_thread_read"
    # A clinician opening a thread — a PHI disclosure, at the granularity of
    # which thread was opened.
    PATIENT_MESSAGE_THREAD_VIEWED = "patient_message_thread_viewed"
    # The lifecycle, all clinician-side. Closing and reopening say when a
    # practice considered a conversation finished and when it started again,
    # which is what somebody reconstructing the correspondence needs.
    # REOPENED is also written when a reply lands in a closed thread, because
    # from the record's point of view that is the same event.
    PATIENT_MESSAGE_THREAD_CLOSED = "patient_message_thread_closed"
    PATIENT_MESSAGE_THREAD_REOPENED = "patient_message_thread_reopened"
    # Who a practice pointed a thread at. Routing, not access — the payload
    # carries the assignee's user id so a later reader can see who was asked
    # to answer.
    PATIENT_MESSAGE_THREAD_ASSIGNED = "patient_message_thread_assigned"
    # A whole conversation leaving as a transcript. Recorded at the same
    # granularity as opening one, because it is the same disclosure in bulk.
    PATIENT_MESSAGE_THREAD_EXPORTED = "patient_message_thread_exported"

    # Refill requests. CREATED is the patient asking; VIEWED is a clinician
    # opening one request; QUEUE_VIEWED is the practice's pending list, one
    # row per patient on it (the list discloses that the patient asked, and
    # for what); DECIDED is the prescriber's answer. Payloads carry ids and
    # the decision — never a medication name, never a note.
    REFILL_REQUEST_CREATED = "refill_request_created"
    REFILL_REQUEST_VIEWED = "refill_request_viewed"
    REFILL_REQUEST_QUEUE_VIEWED = "refill_request_queue_viewed"
    REFILL_REQUEST_DECIDED = "refill_request_decided"

    # Coverage of an away period (``app.away.coverage``): ACCEPTED/DECLINED is
    # the colleague's answer, on the period; ACCESS_GRANTED and ACCESS_ENDED
    # (only when cut short) are per client, naming the window; ACTIVITY_VIEWED
    # is the returning clinician reading what the colleague did. Ids only.
    COVERAGE_ACCEPTED = "coverage_accepted"
    COVERAGE_DECLINED = "coverage_declined"
    COVERAGE_ACCESS_GRANTED = "coverage_access_granted"
    COVERAGE_ACCESS_ENDED = "coverage_access_ended"
    COVERAGE_ACTIVITY_VIEWED = "coverage_activity_viewed"
    # Who treats a client (``app.routes.patient_clinicians``); ids and roles only.
    PATIENT_CLINICIANS_VIEWED = "patient_clinicians_viewed"
    PATIENT_CLINICIAN_ADDED = "patient_clinician_added"
    PATIENT_CLINICIAN_REMOVED = "patient_clinician_removed"
    PATIENT_TRANSFERRED = "patient_transferred"
    # Groups, ids only. MEMBER_*, ACCESS_* (a leader's grant), ATTENDANCE_*, NOTE_* are per client.
    GROUP_VIEWED = "group_viewed"
    GROUP_CREATED = "group_created"
    GROUP_UPDATED = "group_updated"
    GROUP_ENDED = "group_ended"
    GROUP_MEMBER_ADDED = "group_member_added"
    GROUP_MEMBER_REMOVED = "group_member_removed"
    GROUP_ACCESS_GRANTED = "group_access_granted"
    GROUP_ACCESS_ENDED = "group_access_ended"
    GROUP_ATTENDANCE_MARKED = "group_attendance_marked"
    GROUP_NOTE_SAVED = "group_note_saved"

    # Homework. VIEWED is a clinician opening a client's homework; ADDED is
    # one the clinician wrote by hand; WITHDRAWN is one taken back;
    # EDITED is a reworded assignment; MARKED is the client marking one done
    # or not done. Accepting a suggestion is recorded where chart updates
    # are decided. Payloads carry ids, never the task's words or the
    # client's note.
    HOMEWORK_VIEWED = "homework_viewed"
    HOMEWORK_ADDED = "homework_added"
    HOMEWORK_WITHDRAWN = "homework_withdrawn"
    HOMEWORK_EDITED = "homework_edited"
    HOMEWORK_MARKED = "homework_marked"

    # A client's medications, outcome scores and diagnostic assessments. LISTED
    # is one row per list read; payloads carry ids and field names, never values.
    MEDICATION_LISTED = "medication_listed"
    MEDICATION_ADDED = "medication_added"
    MEDICATION_UPDATED = "medication_updated"
    MEDICATION_DELETED = "medication_deleted"
    OUTCOME_MEASURE_LISTED = "outcome_measure_listed"
    OUTCOME_MEASURE_VIEWED = "outcome_measure_viewed"
    OUTCOME_MEASURE_RECORDED = "outcome_measure_recorded"
    OUTCOME_MEASURE_DELETED = "outcome_measure_deleted"
    DIAGNOSTIC_ASSESSMENT_LISTED = "diagnostic_assessment_listed"
    DIAGNOSTIC_ASSESSMENT_VIEWED = "diagnostic_assessment_viewed"
    DIAGNOSTIC_ASSESSMENT_RECORDED = "diagnostic_assessment_recorded"
    DIAGNOSTIC_ASSESSMENT_DELETED = "diagnostic_assessment_deleted"

    # The waitlist. LISTED is the list screen, one row per load; VIEWED is
    # one client's place on it; the others are changes to one entry, or to
    # the order. Payloads carry ids, the operation and the names of the
    # fields that changed, never the days or times wanted.
    WAITLIST_VIEWED = "waitlist_viewed"
    WAITLIST_LISTED = "waitlist_listed"
    WAITLIST_ENTRY_ADDED = "waitlist_entry_added"
    WAITLIST_ENTRY_UPDATED = "waitlist_entry_updated"
    WAITLIST_ENTRY_REMOVED = "waitlist_entry_removed"
    WAITLIST_REORDERED = "waitlist_reordered"

    # The Inbox. VIEWED is the list, one row per patient on it — what it
    # discloses is per patient: that something of theirs waits, and what.
    # COUNTED is the nav badge's one number, about the clinician rather than
    # any chart. The item actions record which item and nothing it says;
    # EARLIER_HANDLED is marking a client's earlier messages handled in one
    # go, with how many.
    INBOX_VIEWED = "inbox_viewed"
    INBOX_COUNTED = "inbox_counted"
    INBOX_ITEM_DISMISSED = "inbox_item_dismissed"
    INBOX_ITEM_SNOOZED = "inbox_item_snoozed"
    INBOX_ITEM_RESTORED = "inbox_item_restored"
    INBOX_EARLIER_HANDLED = "inbox_earlier_handled"

    # Companion audio signed-URL upload (additive to the existing
    # multipart /upload-audio surface — companion app migrates at its
    # own pace). INIT fires when channel signed URLs are minted;
    # UPLOADED fires after finalize verifies both channel blobs land
    # and enqueues transcription. The existing SESSION_AUDIO_UPLOADED
    # event remains in use by the multipart path so audit dashboards
    # don't fragment.
    SESSION_AUDIO_UPLOAD_INITIATED = "session_audio_upload_initiated"

    # Companion handoff (companion-thin-client.md). Emitted when a desktop
    # companion redeems a single-use launch intent and the backend
    # discloses the appointment's patient name + video URL to it. Logged
    # at record-level granularity (a patient name is disclosed) with the
    # patient association carried by the `patient=` argument; the `changes`
    # payload never carries patient_name, video_url, or the raw intent_id.
    LAUNCH_INTENT_REDEEMED = "launch_intent_redeemed"

    # Self-pay card payments. These are financial records about a named
    # client, so reading or writing one is a patient-record access and is
    # audited as such. PATIENT_CHARGE_CREATED is emitted when the clinician
    # initiates the charge, not when the processor answers: the event is "this
    # clinician asked to charge this client", which is true the moment the
    # ledger row exists. The outcome lives on that row, and the `changes`
    # payload carries only its opaque id.
    PATIENT_PAYMENT_SETUP_STARTED = "patient_payment_setup_started"
    PATIENT_PAYMENT_METHOD_STORED = "patient_payment_method_stored"
    PATIENT_PAYMENT_METHOD_VIEWED = "patient_payment_method_viewed"
    PATIENT_CHARGE_CREATED = "patient_charge_created"
    PATIENT_CHARGES_VIEWED = "patient_charges_viewed"
    # Reading what a client would be charged discloses their rate — a
    # financial fact about a named person — so the preview is audited like
    # any other read of the record, separately from the charge itself.
    PATIENT_CHARGE_AMOUNT_VIEWED = "patient_charge_amount_viewed"
    # A write-off is a clinician deciding not to collect money a client owes.
    # The `changes` payload carries the ledger row id, the reason, the
    # amount and the claim ids the balance was standing against — never a
    # diagnosis or a payer's member id.
    PATIENT_WRITE_OFF_CREATED = "patient_write_off_created"
    # Money the practice took outside this system — a cheque, cash, a
    # transfer — recorded after the fact. A separate action from
    # PATIENT_CHARGE_CREATED on purpose: that one says a clinician asked a
    # processor to move money and the processor's record corroborates it,
    # while this one is the practice's own unverifiable assertion that it was
    # paid. They answer different questions in an audit, so they must not
    # collapse into one event. The `changes` payload carries the ledger row
    # id, the method and the amount — never the reference text, which is free
    # text a clinician can type anything into.
    PATIENT_PAYMENT_RECORDED = "patient_payment_recorded"

    # Coverage on file. A client's plan (payer, member id, subscriber) is PHI,
    # so reading or writing it is audited as a patient-record access. The
    # `changes` payload carries the coverage and payer row ids, or a CSV
    # import's counts: never the member id or anything about the subscriber.
    PATIENT_COVERAGE_VIEWED = "patient_coverage_viewed"
    PATIENT_COVERAGE_CREATED = "patient_coverage_created"
    PATIENT_COVERAGE_UPDATED = "patient_coverage_updated"
    PATIENT_COVERAGE_DEACTIVATED = "patient_coverage_deactivated"
    # An eligibility check discloses the client to the payer; one row per check.
    PATIENT_COVERAGE_VERIFIED = "patient_coverage_verified"
    CLIENTS_COVERAGE_IMPORTED = "clients_coverage_imported"
    # A kept coverage CSV: listed, its bytes read server side, or deleted.
    CLIENTS_COVERAGE_UPLOADS_LISTED = "clients_coverage_uploads_listed"
    CLIENTS_COVERAGE_UPLOAD_READ = "clients_coverage_upload_read"
    CLIENTS_COVERAGE_UPLOAD_DELETED = "clients_coverage_upload_deleted"

    # Claims. A claim carries the client's diagnoses and the subscriber's
    # demographics, so building, reading or moving one is a patient-record
    # access. The `changes` payload carries the claim id, its control number,
    # its state, the payer row id and — for a correction or void — the parent
    # claim id. Never a member id, a diagnosis code or anything about the
    # subscriber.
    CLAIM_CREATED = "claim_created"
    CLAIM_VIEWED = "claim_viewed"
    CLAIM_VALIDATED = "claim_validated"
    CLAIM_CORRECTED = "claim_corrected"
    CLAIM_VOIDED = "claim_voided"
    PATIENT_CLAIMS_VIEWED = "patient_claims_viewed"
    # A remittance whose own numbers disagreed, and what the practice
    # decided to do about the client's bill. The resolution row is the
    # record that a person — named — chose to bill a client an amount the
    # engine had refused to bill them, or chose not to bill it at all. The
    # `changes` payload carries the hold id, the claim, the finding, and
    # the amount written to the ledger; never a name or a diagnosis.
    CLAIM_REMITTANCE_HOLDS_LISTED = "claim_remittance_holds_listed"
    CLAIM_REMITTANCE_HOLD_ACKNOWLEDGED = "claim_remittance_hold_acknowledged"
    CLAIM_REMITTANCE_HOLD_RESOLVED = "claim_remittance_hold_resolved"
    # What a claim still needs a person to do — a rejection to answer, a
    # deadline to beat. These lived on the compliance dashboard until
    # 2026-09, filed as ``claim_*`` compliance items, and were never audited
    # there: that surface is the clinician's own credentials and is exempt.
    # They are about a patient's claim, so on this path they are audited like
    # every other claim read. The `changes` payload carries reminder ids,
    # kinds and the claims they belong to; never a name or a diagnosis.
    CLAIM_REMINDERS_LISTED = "claim_reminders_listed"
    CLAIM_REMINDER_COMPLETED = "claim_reminder_completed"
    # The tracker: every claim the clinician can see, in one read. One row
    # naming the claims it listed (ids and control numbers), like the CSV
    # export does.
    CLAIMS_LISTED = "claims_listed"
    # A status check the clinician asked for: the row names its one claim
    # and where it stood afterwards.
    CLAIM_STATUS_CHECKED = "claim_status_checked"
    # The biller handoff: a range of claims left the practice as a CSV, or
    # one claim as a CMS-1500-layout PDF. A disclosure, so the CSV row names
    # every claim it carried (ids and control numbers, with the range and
    # the count) and the PDF row names its one claim.
    CLAIMS_EXPORTED = "claims_exported"
    CLAIM_EXPORTED = "claim_exported"

    # Superbills and Good Faith Estimates: issuing either is a disclosure. Payloads carry ids,
    # periods and (for a refused superbill) the field paths missing; never an amount or a service.
    SUPERBILL_GENERATED = "superbill_generated"
    SUPERBILL_REFUSED = "superbill_refused"
    GOOD_FAITH_ESTIMATE_VIEWED = "good_faith_estimate_viewed"
    GOOD_FAITH_ESTIMATE_DRAFTED = "good_faith_estimate_drafted"
    GOOD_FAITH_ESTIMATE_ISSUED = "good_faith_estimate_issued"
    GOOD_FAITH_ESTIMATE_VOIDED = "good_faith_estimate_voided"
    GOOD_FAITH_ESTIMATE_DOWNLOADED = "good_faith_estimate_downloaded"
    GOOD_FAITH_ESTIMATE_ACKNOWLEDGED = "good_faith_estimate_acknowledged"
    GOOD_FAITH_ESTIMATE_REQUESTED = "good_faith_estimate_requested"

    # Statements: one client's financial history as a document. The payload names the ledger
    # rows totalled and the balance printed, never a service, a visit's date or anything clinical.
    STATEMENT_GENERATED = "statement_generated"
    # The practice-wide collections view, in one read: one row naming the clients listed and
    # the count, as the claims tracker does, not one row per client.
    BALANCES_LISTED = "balances_listed"

    # The practice's own records for a period: everything it billed, or
    # everything on the charge ledger, as a CSV. The disclosure is a whole
    # window rather than one record, so the row says which window and how
    # many rows left — not which clients were in it, because naming every
    # client of a year would put the roster in the audit trail to describe a
    # file that carries client ids and nothing else.
    BILLING_PERIOD_EXPORTED = "billing_period_exported"

    # The clinician's own credential record. Not patient PHI — this is her
    # SSN, date of birth, tax id and bank account — but the most sensitive
    # class the schema holds outside the PHI perimeter, and state SSN and
    # breach-notification law attaches to it. So every DECRYPTION is audited,
    # not just every write: the encrypted columns have one reader
    # (``app.credentialing.government_ids``) and it records each read with the
    # field names it decrypted. The `changes` payload never carries a value,
    # and never the key names ``ssn`` / ``dob`` either — those are in
    # PHI_FIELD_NAMES, so ``_assert_changes_phi_free`` would refuse the row.
    CREDENTIAL_IDENTIFIERS_VIEWED = "credential_identifiers_viewed"
    CREDENTIAL_IDENTIFIERS_UPDATED = "credential_identifiers_updated"
    CREDENTIAL_BANK_ACCOUNT_VIEWED = "credential_bank_account_viewed"
    # A panel moving. Recorded beside the ``payer_participation_events`` row
    # because the two answer different questions: the event row is the
    # clinical-operations history of the panel, this is who moved it and from
    # where. Payload carries the participation id, the payer row id and the
    # from/to statuses — no payer-assigned provider id.
    PAYER_PARTICIPATION_TRANSITIONED = "payer_participation_transitioned"

    # The financial report: aging, payer mix, collections rate and
    # claim-to-payment lag over an explicit window, all computed on read
    # from the ledger and claims. One row per read naming the window and
    # the counts behind each section — ids and amounts only, never a payer
    # mix keyed to a named client.
    BILLING_REPORT_VIEWED = "billing_report_viewed"


# HIPAA § 164.316(b)(2)(i) — 6-year minimum retention. 7y = margin + matches
# typical state medical-record retention laws.
AUDIT_LOG_RETENTION_DAYS = 2555


# Field names whose *values* must never appear in audit_logs. The set is
# consumed by tests and by AuditRepository.metadata_for_review() to assert
# that the audit table (and any payload derived from it) stays PHI-free.
PHI_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "user_name",
        "user_email",
        "patient_name",
        "first_name",
        "last_name",
        "email",
        "phone",
        "date_of_birth",
        "dob",
        "diagnosis",
        "address",
        "ssn",
        "mrn",
    }
)


# What kind of principal performed an audited action.
# ``clinician``: a signed-in practitioner in their own practice. ``patient``: a
# patient acting for themselves (consent decisions above all, so the difference
# is legal, not cosmetic). ``anonymous``: an unauthenticated caller on a public
# surface such as a booking link. ``system``: a cron, queue worker or agent,
# named by ``actor_component``. For those two ``user_id`` is the SCOPE principal
# (the clinician whose data was touched), not the actor; an anonymous actor is
# its ``ip_address`` and the provenance in ``changes``. ``platform_staff``: an
# operator of this deployment reaching into a practice (support, break-glass);
# here ``user_id`` IS the actor. A reader years later must tell the therapist
# from a background job from the vendor, which folding all into ``clinician`` hid.
ACTOR_TYPE_CLINICIAN = "clinician"
ACTOR_TYPE_PATIENT = "patient"
ACTOR_TYPE_ANONYMOUS = "anonymous"
ACTOR_TYPE_SYSTEM = "system"
ACTOR_TYPE_PLATFORM_STAFF = "platform_staff"
ACTOR_TYPES: tuple[str, ...] = (
    ACTOR_TYPE_CLINICIAN,
    ACTOR_TYPE_PATIENT,
    ACTOR_TYPE_ANONYMOUS,
    ACTOR_TYPE_SYSTEM,
    ACTOR_TYPE_PLATFORM_STAFF,
)

# Which part of the system acted, for ``actor_type == "system"`` rows.
#
# Deliberately a free string with constants rather than a DB-constrained enum:
# a new background job should not need a schema migration to be able to audit
# itself, and overlays that live outside this package need to name their own
# components without dragging values through here. Consumers treat it as an
# opaque label for filtering. Dotted, stable, and never PHI.
ACTOR_COMPONENT_MAX_LENGTH = 64


@dataclass(frozen=True)
class AuditCursor:
    """A position in one user's audit stream: a timestamp and an entry id.

    The id is a tie-break, not decoration. Rows written inside one
    transaction can share a timestamp to the microsecond, and a cursor on
    timestamp alone would either skip the rest of that group or serve it
    twice — in the one record a user is meant to be able to trust.

    Encoded opaquely so no caller builds one by hand and then depends on
    the shape of it.
    """

    timestamp: datetime
    entry_id: str

    def encode(self) -> str:
        raw = f"{self.timestamp.isoformat()}|{self.entry_id}"
        return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")

    @classmethod
    def decode(cls, value: str) -> "AuditCursor":
        """Parse an encoded cursor. Raises ``ValueError`` on anything else."""
        padded = value + "=" * (-len(value) % 4)
        try:
            raw = base64.urlsafe_b64decode(padded.encode()).decode()
        except (binascii.Error, UnicodeDecodeError) as exc:
            raise ValueError("cursor is not valid base64url") from exc
        timestamp_part, separator, entry_id = raw.partition("|")
        if not separator or not entry_id:
            raise ValueError("cursor is missing its entry id")
        try:
            timestamp = datetime.fromisoformat(timestamp_part)
        except ValueError as exc:
            # One vocabulary for every way a cursor can be wrong, so a caller
            # can recognise the class without matching on three messages.
            raise ValueError("cursor has an unreadable timestamp") from exc
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=UTC)
        return cls(timestamp=timestamp, entry_id=entry_id)

    @classmethod
    def from_entry(cls, entry: "AuditLogEntry") -> "AuditCursor":
        timestamp = datetime.fromisoformat(entry.timestamp)
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=UTC)
        return cls(timestamp=timestamp, entry_id=entry.id)


@dataclass
class AuditLogEntry:
    """
    Audit log entry for HIPAA compliance tracking.

    PHI-free by design. No denormalized names, emails, or free-text clinical
    data. The `changes` field stores field-name diffs for UPDATE actions
    (e.g. ``{"changed_fields": ["first_name", "diagnosis"]}``) — never the
    old/new values themselves.
    """

    # Auto-generated fields
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: str = field(default_factory=utc_now_iso)
    expires_at: str = field(
        default_factory=lambda: (
            (datetime.now(UTC) + timedelta(days=AUDIT_LOG_RETENTION_DAYS))
            .isoformat()
            .replace("+00:00", "Z")
        )
    )

    # Who performed the action.
    #
    # ``user_id`` is the actor identifier as recorded; ``actor_type`` says what
    # KIND of actor it names. Both ids are uuids, so without the discriminator a
    # row cannot answer "was this the clinician or the patient?" without joining
    # two tables and hoping exactly one matches — and this is the six-year
    # record, read years later by someone in a dispute.
    #
    # Defaults to ``clinician`` so every row written before this existed, and
    # every caller that does not set it, keeps exactly the meaning it had.
    user_id: str = ""
    actor_type: str = ACTOR_TYPE_CLINICIAN
    # Which part of the system acted. Only meaningful for ``system`` rows,
    # where ``user_id`` names the scope rather than an actor; ``None`` for
    # every human kind, whose actor is already named by ``user_id``.
    actor_component: str | None = None
    # How a read reached its records (``VIAS``); None on writes.
    via: str | None = None

    # What action was performed
    action: str = ""  # AuditAction value
    resource_type: str = ""  # ResourceType value
    resource_id: str = ""

    # Opaque context IDs (non-PHI)
    patient_id: str | None = None
    session_id: str | None = None

    # Request context
    ip_address: str | None = None
    user_agent: str | None = None

    # Non-PHI structured data only: field-name diffs, counts, enum transitions.
    # Callers must never put PHI values here. AuditService enforces this via
    # the PHI_FIELD_NAMES assertion.
    changes: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for storage."""
        data = asdict(self)
        return {k: v for k, v in data.items() if v is not None}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AuditLogEntry":
        """Create AuditLogEntry from dictionary."""
        return cls(
            id=data["id"],
            timestamp=data["timestamp"],
            expires_at=data["expires_at"],
            user_id=data["user_id"],
            actor_type=data.get("actor_type", ACTOR_TYPE_CLINICIAN),
            action=data["action"],
            resource_type=data["resource_type"],
            resource_id=data["resource_id"],
            patient_id=data.get("patient_id"),
            session_id=data.get("session_id"),
            ip_address=data.get("ip_address"),
            user_agent=data.get("user_agent"),
            changes=data.get("changes"),
            via=data.get("via"),
        )
