# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The routes ``check_route_audit.py`` lets through without a tenant audit, each with its reason.

A table, kept apart from the checks that read it. Add a route here only with a
one-line reason, and a PHI-marker path only to the reviewed PHI list.
"""

from __future__ import annotations

# List endpoints that match a PHI path marker but deliberately do NOT audit.
# These return only scheduling metadata (times, status, patient association,
# free-text annotation) — not clinical content or patient identifiers — and
# each has a detail endpoint that audits the per-record content read. A
# list-level row recording only a count carries no forensic value.
#
# NOTE: list endpoints that return content — GET /api/sessions (embeds the
# SOAP note), the patient-notes list (every note body), and GET /api/patients
# (diagnosis + DOB/email/phone per patient) — are NOT exempt. Each emits a
# per-record *_viewed event for every record it returns. The axis is "does
# this return clinical content / identifiers", not "is it a list".
#
# Keyed by (method, mounted-path) — i.e. router prefix + decorator arg.
AUDIT_EXEMPT_PHI_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        # internal_transcription.py — the transcript-upload audit is emitted
        # inside process_transcription_result (the single completion funnel),
        # not on the route signature; both handlers delegate to it.
        ("post", "/api/internal/transcription-complete"),  # audited in helper
        ("post", "/api/internal/transcription-poll"),  # delegates to the audited helper
        # users.py — retention *policy* (a day count), not audio; matches "/audio" on text alone.
        ("get", "/api/users/me/practice/audio-retention"),
        ("put", "/api/users/me/practice/audio-retention"),
        ("get", "/api/patients/coverage/import/template"),  # a blank CSV, made-up values
        # patient_messages.py — the patient reading their OWN secure
        # messages. Not an omission: the audit log records disclosures, and
        # a person reading their own record is not one. Writes on the same
        # surface ARE recorded (starting a thread, sending, marking read),
        # and every clinician-side read of the same rows is recorded too —
        # those are disclosures to somebody else. Auditing the patient's own
        # reading would add a row per portal visit and bury the ones that
        # carry forensic weight.
        ("get", "/api/patient/messages/threads"),
        ("get", "/api/patient/messages/threads/{thread_id}"),
        # refill_requests.py — the patient reading their OWN refill requests
        # and their own active medications to pick from. Same principle as
        # the two above. Asking for a refill IS recorded, and so is every
        # clinician read and decision on the same rows.
        ("get", "/api/patient/refills"),
        ("get", "/api/patient/refills/medications"),
        # homework.py — the client reading their OWN confirmed homework. Same
        # principle as the two above. Marking one done or not done IS
        # recorded, and so is every clinician read and decision.
        ("get", "/api/patient/homework"),
        # patient_intake_assignments.py — the patient reading a form they
        # were asked to fill in, and what they have saved against it so
        # far. Same principle as the two above: the audit log records
        # disclosures, and a person reading their own answers is not one.
        # The writes on this surface ARE recorded, and so is every
        # clinician-side action on the same rows.
        ("get", "/api/patient/intake/assignments"),
        ("get", "/api/patient/intake/assignments/{assignment_id}"),
        # patient_intake_assignments.py — the patient reading back which
        # consent documents they have already signed on their own form. Same
        # principle again, and the signing itself is on the record: every
        # signature writes a PATIENT_CONSENT_SIGNED entry on this surface,
        # and the clinician-side read of the same rows is audited where it
        # lands. Reading it back is what makes a signed form still look
        # signed after the browser that signed it has gone.
        ("get", "/api/patient/intake/assignments/{assignment_id}/signatures"),
        # patient_intake_assignments.py — which forms a patient was asked
        # for and how many questions are still outstanding. It carries no
        # answer and no word the patient wrote: the disclosure is reading
        # what they answered, and that route audits. Sending a form and
        # withdrawing one are both recorded on this same surface.
        ("get", "/api/patients/{patient_id}/intake-assignments"),
        # intake_documents.py — the person about to sign reading the document
        # they are being asked to sign. It matches the "/patient/intake"
        # marker on path text alone: the row it returns is the practice's own
        # consent text, identical for everybody, and it discloses nothing
        # about the patient reading it. Publishing that text IS audited, on
        # the clinician surface that owns that write.
        ("get", "/api/patient/intake/documents/{document_id}"),
        # patient_documents.py — the patient listing what they themselves
        # sent in. Same principle as the patient-message and intake reads
        # above: a person reading their own record is not a disclosure. The
        # writes on this surface are recorded, and so is the route that
        # mints a download URL — that one leaves the request and works
        # without a credential, which is disclosure-shaped even when the
        # person fetching it is the person it is about.
        ("get", "/api/patient/documents"),
        # portal/routes.py — whether this patient has a portal invitation in
        # flight and how many live sessions they hold. Counters and booleans:
        # no name, no contact detail, nothing clinical, and deliberately not
        # the invitation itself. Matches the "/patients" marker on path text
        # alone. Issuing and revoking on the same surface ARE audited.
        ("get", "/api/patients/{patient_id}/portal-access"),
    }
)

# Fail-closed classification of every handler whose mounted path carries NO PHI
# marker but which still does not audit. Each entry is a deliberate "this route
# touches no patient PHI" decision with a one-line reason. A handler that is
# neither audited nor listed here is a violation — that is what makes the check
# fail-closed (an unrecognized route is never silently assumed safe).
#
# HARD RULE: nothing in here may match a PHI_PATH_MARKER. A marker-matching path
# that genuinely returns only metadata belongs in the reviewed
# AUDIT_EXEMPT_PHI_ROUTES above, never here. ``_exempt_config_violations``
# enforces this at runtime so the list can't be used to dodge a PHI surface.
#
# Keyed by (method, mounted-path) — i.e. router prefix + decorator arg.
AUDIT_EXEMPT_NON_PHI_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("get", "/api/patient/email-consent"),  # the practice's own wording; the POST audits
        # internal_transcription.py — Cloud Tasks worker that hands audio already
        # audited at upload (SESSION_AUDIO_UPLOADED) to the transcription
        # provider, with the chart's medication and allergy names as its
        # vocabulary when that is on; discloses nothing to a user. The transcript that results is
        # audited on the completion path.
        ("post", "/api/internal/assemblyai-submit"),  # provider submit worker, no disclosure
        # admin.py — operates on therapist accounts / invitees, never patient data
        ("get", "/api/admin/users"),  # admin lists therapist accounts
        ("patch", "/api/admin/users/{user_id}/disable"),  # disables a therapist account
        ("patch", "/api/admin/users/{user_id}/enable"),  # re-enables a therapist account
        ("get", "/api/admin/allowlist"),  # lists prospective-therapist invite emails
        ("post", "/api/admin/allowlist"),  # adds a therapist invite email
        ("delete", "/api/admin/allowlist/{email}"),  # removes a therapist invite email
        # admin_pentest.py — synthetic pentest tenants / platform-audit only, no real PHI
        ("post", "/api/admin/pentest/tenant"),  # provisions a synthetic pentest tenant
        ("delete", "/api/admin/pentest/tenant/{tenant_id}"),  # tears down a pentest tenant
        ("post", "/api/admin/pentest/audit"),  # emits a PlatformAudit pentest-run row, PHI-free
        # drive_copy.py — the practice's Drive connection; connect/disconnect are audited
        ("get", "/api/admin/drive-copy"),  # connection status: account, folder, run times
        ("post", "/api/admin/drive-copy/connect"),  # returns Google's consent URL, stores nothing
        # practice_hold.py — an operator's hold on a practice; PlatformAudit rows, no PHI
        ("get", "/api/practice/hold"),  # the caller's own hold message
        ("get", "/api/admin/practices/{practice_id}/hold"),  # a practice's active hold
        ("post", "/api/admin/practices/{practice_id}/hold"),  # holds a practice
        ("post", "/api/admin/practices/{practice_id}/hold/release"),  # releases it
        ("post", "/api/practice/hold/verify"),  # the member's own details, checked
        # diagnostics/router.py — the catalog of diagnostic definitions and their
        # reference material; the same for every client, no client data.
        ("get", "/api/diagnostic-definitions"),
        ("get", "/api/diagnostic-definitions/{code}/prescribing-support"),
        # auth.py — auth tokens only
        ("post", "/api/auth/native/code"),  # mints a short-lived native auth code
        ("get", "/api/auth/session"),  # caller's own idle-session liveness, no PHI
        ("post", "/api/auth/session/touch"),  # refreshes caller's own idle heartbeat, no PHI
        # passkey.py — WebAuthn ceremonies: authenticator metadata + token mint, no PHI
        ("post", "/api/auth/passkey/register/begin"),  # issues registration options
        ("post", "/api/auth/passkey/register/finish"),  # stores enrolled authenticator
        ("post", "/api/auth/passkey/authenticate/begin"),  # issues authentication options
        ("post", "/api/auth/passkey/authenticate/finish"),  # verifies assertion, mints token
        ("get", "/api/auth/passkey/credentials"),  # lists own authenticator metadata + labels
        ("delete", "/api/auth/passkey/credentials/{credential_id}"),  # soft-revokes own passkey
        ("post", "/api/auth/passkey/recovery-code/redeem"),  # spends a backup code, mints token
        # chat.py — context-preview manifest is ids/dates/counts only, PHI-free by design
        ("post", "/api/chat/conversations/preview"),  # context-preview manifest, no PHI
        # intake_packets.py — the practice building its OWN intake form. A
        # template holds the questions it asks, never anybody's answers: no
        # patient id reaches these routes and no row they touch belongs to a
        # patient. Publishing IS audited (INTAKE_TEMPLATE_PUBLISHED), because
        # that is the version every later submission gets read back against.
        ("get", "/api/intake/templates"),  # lists the practice's own forms
        ("get", "/api/intake/document-usage"),  # which of its forms ask for which document
        ("post", "/api/intake/templates"),  # creates a form, no patient data
        ("get", "/api/intake/templates/{template_id}"),  # one form and its versions
        ("patch", "/api/intake/templates/{template_id}"),  # renames or archives a form
        ("post", "/api/intake/templates/{template_id}/versions"),  # starts a draft version
        ("get", "/api/intake/templates/{template_id}/versions/{version_id}"),  # draft questions
        # saves the question list on an unpublished draft
        ("put", "/api/intake/templates/{template_id}/versions/{version_id}/items"),
        # intake_documents.py — the practice writing the documents it asks
        # people to sign. Same shape as the form builder above: the text is
        # the practice's own, no patient id reaches these routes, and no row
        # they touch belongs to anybody. Publishing IS audited
        # (INTAKE_DOCUMENT_PUBLISHED), because that is the exact text a
        # signature will later be read against.
        # instrument_licenses.py — the instrument catalogue and the practice's
        # own record of what it is licensed to use. No patient, no chart: the
        # rows say what a form MAY ask, never what anybody answered. The two
        # writes are audited; this read is the catalogue.
        ("get", "/api/intake/instruments"),  # lists instruments and their rights
        ("get", "/api/intake/instruments/wording"),  # a measure's questions, for a preview
        ("get", "/api/intake/documents"),  # lists the practice's own documents
        ("post", "/api/intake/documents"),  # starts a document, no patient data
        ("get", "/api/intake/documents/{document_id}"),  # one version and its rendering
        # the practice's published versions of one document, for a picker
        ("get", "/api/intake/documents/keys/{document_key}/published"),
        ("put", "/api/intake/documents/{document_id}"),  # edits an unpublished draft
        ("post", "/api/intake/documents/{document_id}/new-version"),  # starts the next draft
        ("get", "/api/intake/starters"),  # the built-in documents a practice can start from
        # intake_blank_forms.py — the practice's own empty paperwork, offered
        # for download by a question that asks for a form back on paper. The
        # same reasoning as the two blocks above: it is the practice's
        # stationery, identical whoever it is sent to, and no row this surface
        # touches belongs to anybody. The PORTAL's download of the same file is
        # audited and is not on this list — a minted signed URL leaves the
        # request and works without a bearer token, which is disclosure-shaped
        # wherever it happens.
        ("post", "/api/intake/blank-forms/init"),  # mints an upload URL, no patient data
        ("post", "/api/intake/blank-forms/{form_id}/finalize"),  # checks the stored object
        ("get", "/api/intake/blank-forms"),  # lists the practice's own blank forms
        ("get", "/api/intake/blank-forms/{form_id}/file"),  # the practice reads its own file
        ("delete", "/api/intake/blank-forms/{form_id}"),  # stops offering one, no patient data
        # launch.py — issues a single-use intent for an appointment the caller
        # already holds; discloses no patient data (the redeem step, which does
        # disclose the patient name, IS audited as launch_intent_redeemed)
        ("post", "/api/launch/intent"),  # mints opaque launch intent, no PHI disclosed
        # portal/routes.py — the two unauthenticated credential routes. They
        # disclose nothing: a magic link plus a code go in, a session token
        # comes out, and every failure is the same 401. Redemption IS recorded
        # — but by the tenant gateway that owns the transaction, on the
        # patient-principal seam, because the row has to be written with the
        # patient's GUC armed inside the same commit that burns the
        # invitation. Rotation records nothing on purpose: it is the same
        # authentication continuing, and a row per hour would bury the
        # redemption that carries the forensic weight.
        ("post", "/api/patient/auth/redeem"),  # audited in the tenant gateway
        ("post", "/api/patient/auth/refresh"),  # rotation of an already-recorded session
        # Asking for a code answers 202 with no body: the code goes to the
        # number on the chart and nothing comes back to the caller, so there
        # is no disclosure to attribute. The redemption it leads to is the
        # recorded event.
        ("post", "/api/patient/auth/request-code"),  # texts the chart's number, discloses nothing
        # portal/practice_routes.py — the public practice directory. A slug in,
        # a practice's own display name out; no chart is opened and no patient
        # is named, so there is no access to attribute to anybody.
        ("get", "/api/portal/practices/{slug}"),  # slug to display name, no PHI
        ("post", "/api/portal/practice-slug"),  # mints the practice's own address
        # portal/host_routes.py — which practice's portal a host serves. A
        # hostname in, a slug and a hostname out; no chart is opened.
        ("get", "/api/portal/hosts/{host}"),  # host to slug, no PHI
        ("get", "/api/portal/hosts/{host}/booking-links/{slug}"),  # host + link slug, no PHI
        ("get", "/api/practice/booking-button"),  # a link id, an address and two switches
        # invite_template_routes.py — the practice's own invitation wording.
        # Text the practice wrote about itself; the preview uses an example
        # client, never a chart. The per-client preview is audited.
        ("get", "/api/portal/invite-template"),  # the practice's wording, no PHI
        ("put", "/api/portal/invite-template"),  # saves the practice's wording
        ("delete", "/api/portal/invite-template"),  # back to the default wording
        ("post", "/api/portal/invite-template/preview"),  # renders for an example client
        # welcome_routes.py — the practice's own portal welcome. Text the
        # practice wrote about itself; no chart is opened and no client named.
        ("get", "/api/portal/welcome"),  # the practice's welcome, no PHI
        ("put", "/api/portal/welcome"),  # saves the practice's welcome
        ("delete", "/api/portal/welcome"),  # back to the default welcome
        # settings_routes.py — whether the practice offers the portal. The
        # read is a switch; the PUT is audited (it ends every client's access).
        ("get", "/api/portal/settings"),  # the practice's on/off, no PHI
        # sender_routes.py — who client email is from. The read is a name, a
        # mailbox name and a staff address; the PUT is audited.
        ("get", "/api/practice/email-sender"),  # the practice's sender, no PHI
        # portal/recovery.py — account recovery. It answers 202 to everybody
        # and discloses nothing: no name, no chart, no hint that the address
        # matched. The MATCHING path IS audited, as
        # patient_access_recovery_requested, written inside the tenant
        # transaction with the patient's GUC armed — the same place and for
        # the same reason as redemption above. Attempts that match nothing
        # are deliberately NOT audited: a row scoped to a patient id says
        # that patient exists, so auditing every attempt would move the
        # enumeration oracle out of the response and into the audit log.
        ("post", "/api/portal/practices/{slug}/recover"),  # audited on the matching path only
        # portal/account_routes.py — what this DEPLOYMENT serves: a practice's
        # own display name and a map of module names to booleans. The answer
        # is identical for every patient of the practice, so nothing about
        # the caller is disclosed by it and there is no access to attribute.
        # Sign-out on the same surface IS audited.
        ("get", "/api/patient/capabilities"),  # deployment shape, identical for every caller
        # patient_booking.py — the practice's own scheduling policy: whether it
        # takes bookings online, which appointment types it opened, its notice
        # and cutoff windows, and the phone number it publishes. Like the
        # capability document above, the answer is identical for every patient
        # of the practice, so it attributes no access to anyone and names no
        # appointment, no id and no count. Every route beside it that reads or
        # writes this patient's own diary IS audited.
        ("get", "/api/patient/booking/options"),  # practice policy, identical for every caller
        # payment_webhooks.py — signature-verified processor callback. It moves
        # a ledger row's status from an event the processor signed; there is no
        # authenticated principal to attribute an access to, and it discloses
        # nothing to anybody. The clinician-initiated side of every charge IS
        # audited, on the routes in patient_payments.py.
        ("post", "/api/webhooks/payments/stripe"),  # processor callback, no disclosure
        # claim_webhooks.py — signature-verified clearinghouse callback. It
        # moves a claim on the acknowledgement the vendor signed; there is no
        # authenticated principal and nothing is disclosed to anybody. The
        # clinician-facing reads of the same claims ARE audited, on the
        # routes in claims.py and claim_tracker.py.
        ("post", "/api/webhooks/clearinghouse"),  # clearinghouse callback, no disclosure
        # telehealth_webhooks.py — secret-verified waiting-room callback. It
        # stamps one timestamp on an appointment found by an opaque handle and
        # discloses nothing to anyone; there is no principal to attribute a
        # chart access to, and nothing was read out.
        ("post", "/api/webhooks/telehealth/room"),  # waiting-room callback, no disclosure
        # booking_links.py — owner's own link metadata (slug/copy/duration), no patient data
        ("post", "/api/booking-links"),  # creates a booking link
        ("post", "/api/booking-links/slot"),  # creates a single-slot link: type + one window
        ("get", "/api/booking-links"),  # lists caller's own booking links
        ("patch", "/api/booking-links/{link_id}"),  # updates link copy/duration/active
        ("delete", "/api/booking-links/{link_id}"),  # deletes a booking link
        # public_booking.py — public display card + free/busy only; the booking
        # POST (which creates patient + appointment PHI) IS audited, as an
        # anonymous actor within the owner's scope
        ("get", "/api/public/booking-links/{slug}"),  # link display card, no PHI
        ("get", "/api/public/booking-links/{slug}/slots"),  # free slots, no PHI
        # compliance.py — therapist's own compliance checklist (license/insurance/training)
        ("get", "/api/compliance"),  # therapist's own compliance items
        ("get", "/api/compliance/templates"),  # compliance template catalog
        ("post", "/api/compliance"),  # creates a therapist compliance task
        ("post", "/api/compliance/{item_id}/complete"),  # marks therapist task complete
        ("put", "/api/compliance/{item_id}"),  # updates therapist compliance task
        ("delete", "/api/compliance/{item_id}"),  # deletes therapist compliance task
        # compliance.py — evidence documents attached to compliance items (own credentials, no PHI)
        ("post", "/api/compliance/{item_id}/documents"),  # uploads evidence doc for own item
        ("get", "/api/compliance/{item_id}/documents"),  # lists evidence docs for own item
        ("get", "/api/compliance/documents/{document_id}/file"),  # streams evidence doc bytes
        ("delete", "/api/compliance/documents/{document_id}"),  # removes evidence doc
        # tasks.py — the clinician's own tasks; compliance items are one category of them.
        # The routes that return a task audit it, since a task can name a client.
        ("get", "/api/tasks/templates"),  # compliance template catalog
        ("delete", "/api/tasks/{task_id}"),  # deletes a clinician task and its steps
        ("post", "/api/tasks/{task_id}/documents"),  # uploads evidence doc for own task
        ("get", "/api/tasks/{task_id}/documents"),  # lists evidence docs for own task
        ("get", "/api/tasks/documents/{document_id}/file"),  # streams evidence doc bytes
        ("delete", "/api/tasks/documents/{document_id}"),  # removes evidence doc
        # ehr_routes.py — EHR UI-navigation config (selectors/steps), no patient data
        ("get", "/api/ehr-routes/{ehr_system}"),  # navigation route config
        ("patch", "/api/ehr-routes/{ehr_system}/steps/{step_index}"),  # updates a nav step
        # ical_sync.py — feed connection metadata only (the sync READ itself is audited)
        ("get", "/api/ical-sync/status"),  # feed connection metadata
        ("post", "/api/ical-sync/configure"),  # validates feed URL + event count
        ("delete", "/api/ical-sync/{ehr_system}"),  # disconnects a feed
        # note_types.py — note-type catalog/config
        ("get", "/api/note-types"),  # note-type catalog
        ("get", "/api/note-types/{key}"),  # single note-type definition
        ("put", "/api/note-types/custom/{slug}"),  # saves a practice's own note format
        ("delete", "/api/note-types/custom/{slug}"),  # retires a practice's own note format
        ("get", "/api/note-types/bases"),  # built-in note formats a practice can adjust
        ("post", "/api/note-types/resolve"),  # a note format applied to its base; no client data
        ("get", "/api/note-types/derive/references"),  # names of comparison references
        # scheduling.py — therapist's own availability/OAuth, no client attached
        ("get", "/api/availability/rules"),  # therapist availability rules
        ("post", "/api/availability/rules"),  # creates an availability rule
        ("patch", "/api/availability/rules/{rule_id}"),  # updates an availability rule
        ("delete", "/api/availability/rules/{rule_id}"),  # deletes an availability rule
        ("post", "/api/availability/rules/parse"),  # NL rule proposals, no client attached
        ("get", "/api/availability/slots"),  # open free-slot times, no client
        ("post", "/api/availability/check"),  # conflict check, rule messages only
        ("get", "/api/availability/floating-blocks"),  # protected-time positions, no client
        ("put", "/api/availability/rules/{rule_id}/exceptions/{day}"),  # pin/skip one date
        ("delete", "/api/availability/rules/{rule_id}/exceptions/{day}"),  # clear pin/skip
        ("get", "/api/availability/week"),  # the clinician's hours and offices, practice setup
        ("put", "/api/availability/week"),  # replaces those hours, no patient data
        ("get", "/api/availability/week/clinicians"),  # names to choose a week by, practice setup
        # practice_services.py — the practice's services across its clinicians; no patient data.
        ("get", "/api/practice/services"),  # services and who offers each, practice setup
        ("post", "/api/practice/services"),  # a service for the clinicians named
        ("patch", "/api/practice/services"),  # one edit to every clinician's copy
        ("delete", "/api/practice/services"),  # every copy; booked visits keep their label
        ("put", "/api/practice/services/clinicians"),  # who offers a service
        ("put", "/api/practice/services/when"),  # the same week for every copy
        ("get", "/api/scheduling/policy"),  # practice booking policy; no patient data
        ("patch", "/api/scheduling/policy"),  # practice booking policy; no patient data
        # practice_billing.py — the practice's own billing identity (legal
        # name, tax id, billing NPI, address); no patient data. The tax id
        # is encrypted at rest and the response never carries more than its
        # last 4 digits, so there is nothing here to disclose either.
        ("get", "/api/practice/billing-profile"),  # practice billing identity; no patient data
        ("patch", "/api/practice/billing-profile"),  # practice billing identity; no patient data
        # practice_locations.py — the practice's offices (name, address, colour); no patient data.
        ("get", "/api/practice/locations"),  # practice offices; no patient data
        ("post", "/api/practice/locations"),  # practice offices; no patient data
        ("patch", "/api/practice/locations/{location_id}"),  # practice offices; no patient data
        ("post", "/api/practice/locations/{location_id}/archive"),  # practice offices
        ("post", "/api/practice/locations/{location_id}/unarchive"),  # practice offices
        # practice_domains.py — the hosts the practice serves its portal and
        # website from; public hostnames. The writes are audited anyway, as a
        # record of who changed where clients are sent.
        # software_update.py — release versions and update progress; the POST
        # is audited as a record of who asked for an update.
        ("get", "/api/software-update"),  # release versions; no patient data
        ("get", "/api/practice/domains"),  # practice hostnames; no patient data
        ("get", "/api/practice/domains/describe"),  # parses a typed hostname; reads nothing
        ("get", "/api/practice/admins"),  # clinicians and who is an admin; no patient data
        (
            "get",
            "/api/practice/calendar-visibility",
        ),  # clinicians and their levels; no patient data
        ("get", "/api/practice/roles"),  # members, kinds and roles; no patient data
        ("get", "/api/practice/supervision"),  # who supervises whom; no patient data
        # practice_invites.py — invitations for clinicians to join the
        # practice; create, revoke and redeem are audited.
        ("get", "/api/practice/invites"),  # pending clinician invitations; no patient data
        ("post", "/api/invites/preview"),  # practice name and invited address; no patient data
        # sites/routes.py and sites/public_routes.py — the practice's public
        # website: its files, versions and hosts. Uploads, publishes and roll
        # backs are audited by app.sites.service, whoever calls it.
        ("get", "/api/practice/website"),  # website versions and hosts; no patient data
        ("post", "/api/practice/website/draft"),  # website files; audited in the service
        ("delete", "/api/practice/website/draft"),  # forgets the draft; no patient data
        ("put", "/api/practice/website/draft/header"),  # draft theme.json; audited in the service
        ("post", "/api/practice/website/draft/preview"),  # mints a preview address
        ("post", "/api/practice/website/publish"),  # website files; audited in the service
        ("post", "/api/practice/website/versions/{version}/live"),  # audited in the service
        ("put", "/api/practice/website/search"),  # a yes or no; audited in the service
        ("get", "/api/practice/website/preview/{token}/{path:path}"),  # draft website file
        ("get", "/api/sites/hosts/{host}"),  # host to host, no PHI
        ("get", "/api/sites/hosts/{host}/file"),  # a published website file
        ("get", "/api/eligibility/refresh-runs/{run_id}"),  # run and pass counts; no client
        ("get", "/api/eligibility/refresh-runs/latest"),  # run and pass counts; no client
        ("get", "/api/eligibility/payer-profiles/{payer_id}"),  # payer-level counts; no client
        # coverage.py — the practice's payer list; no client attached. Its
        # per-client routes live under /api/patients and are audited.
        ("get", "/api/payers"),  # practice payer list; no patient data
        ("post", "/api/payers"),  # adds a payer; no patient data
        ("patch", "/api/payers/{payer_row_id}"),  # edits a payer; no patient data
        # The practice's enrollment requests with a payer: vendor request ids
        # and statuses, plus the clearinghouse's instructions to the practice.
        ("get", "/api/payers/{payer_row_id}/enrollments"),  # practice-level; no patient data
        ("post", "/api/payers/{payer_row_id}/enrollments"),  # files enrollments; no patient data
        # Answering what the payer wants before it will take the practice's
        # claims: a signed EFT authorization, a Medicaid id, a voided cheque.
        # Practice paperwork — a tax id and a signature — and no client on it.
        ("get", "/api/payers/{payer_row_id}/enrollments/{transaction_type}/tasks"),
        ("post", "/api/payers/{payer_row_id}/enrollments/{transaction_type}/tasks/{task_id}"),
        (
            "get",
            "/api/payers/{payer_row_id}/enrollments/{transaction_type}"
            "/tasks/{task_id}/links/{link_index}",
        ),
        (
            "get",
            "/api/payers/{payer_row_id}/enrollments/{transaction_type}/documents/{document_id}",
        ),
        ("post", "/api/payers/enrollments/refresh"),  # practice-level poll; no patient data
        ("get", "/api/appointment-types"),  # practice-level fee defaults, no client
        ("post", "/api/appointment-types"),  # creates an appointment type
        ("patch", "/api/appointment-types/{appointment_type_id}"),  # updates an appointment type
        ("delete", "/api/appointment-types/{appointment_type_id}"),  # deletes an appointment type
        # when a service is offered, read and saved; no client
        ("get", "/api/appointment-types/{appointment_type_id}/when"),
        ("put", "/api/appointment-types/{appointment_type_id}/when"),
        # what connecting can be limited to, generated from provider declarations
        ("get", "/api/google-calendar/consent-options"),
        ("get", "/api/google-calendar/authorize"),  # OAuth start, returns auth URL
        ("get", "/api/google-calendar/callback"),  # OAuth token exchange, no events
        ("get", "/api/google-calendar/status"),  # calendar connection status
        ("delete", "/api/google-calendar/disconnect"),  # removes calendar tokens
        # the clinician's own calendars, by name, and which one to follow
        ("get", "/api/google-calendar/calendars"),
        ("put", "/api/google-calendar/followed-calendar"),  # the clinician's own preference
        # telehealth.py — which video services are on offer, and the clinician's
        # own connection to one. No patient appears in any of them.
        ("get", "/api/telehealth/providers"),  # deployment config + own connections
        ("put", "/api/telehealth/room-url"),  # the clinician's own room address
        ("put", "/api/telehealth/zoom-room-url"),  # the clinician's own Zoom room address
        ("get", "/api/telehealth/zoom/authorize"),  # OAuth start, returns auth URL
        ("get", "/api/telehealth/zoom/callback"),  # OAuth token exchange, no meetings
        ("get", "/api/telehealth/zoom/status"),  # own connection status
        ("delete", "/api/telehealth/zoom/disconnect"),  # removes the stored grant
        # calendar_import.py — busy/free times only, no event content (scan/confirm
        # below DO carry event content and are audited, not exempted)
        ("get", "/api/calendar/import/busy"),  # freebusy start/end blocks, never titles
        # users.py — caller's OWN account/profile, not patient data
        ("get", "/api/users/baa"),  # current BAA document text
        ("get", "/api/users/baa/{version}"),  # versioned BAA document text
        ("get", "/api/users/me"),  # caller's own profile
        ("get", "/api/users/me/baa-status"),  # caller's own BAA status
        # away_periods.py — the caller's own away dates and out-of-office text;
        # names no client and carries nothing clinical
        ("get", "/api/away-periods"),  # caller's away dates + colleagues who may cover
        ("post", "/api/away-periods/preview"),  # suggested text for dates, nothing stored
        ("post", "/api/away-periods"),  # sets caller's away dates; grants nothing
        # covering.py — the away dates the caller is asked to cover: colleagues
        # and dates, no client
        ("get", "/api/covering"),  # requests naming the caller, no client
        ("get", "/api/users/me/preferences"),  # caller's own UI preferences
        ("get", "/api/users/me/security-guide-status"),  # caller's own security-guide status
        ("get", "/api/users/me/status"),  # caller's own account/onboarding status
        ("get", "/api/users/me/devices"),  # caller's own enrolled companion installs, no PHI
        ("patch", "/api/users/me"),  # updates caller's own profile
        ("patch", "/api/users/me/professional-info"),  # updates caller's own license info
        ("post", "/api/users/me/accept-baa"),  # records caller's own BAA acceptance
        ("post", "/api/users/me/acknowledge-security-guide"),  # records caller's own ack
        ("post", "/api/users/me/practice-agreement-notice"),  # caller saw the notice
        ("post", "/api/users/me/mfa-enrolled"),  # records caller's own MFA enrollment
        ("put", "/api/users/me/preferences"),  # saves caller's own preferences
        ("patch", "/api/users/me/preferences"),  # changes some of caller's own preferences
        ("put", "/api/users/me/preferences/theme"),  # saves caller's own theme
        # people_term.py — the word the UI uses ("clients"/"patients"), no PHI
        ("get", "/api/users/me/people-term"),  # caller's own vocabulary and what set it
        ("put", "/api/users/me/people-term"),  # saves caller's own vocabulary choice
        ("put", "/api/users/me/practice/people-term"),  # owner sets the practice default word
        # practice_ai_notes_consent.py — one practice preference + retention days, no PHI
        ("get", "/api/users/me/practice/ai-notes-consent"),  # reads the practice preference
        ("put", "/api/users/me/practice/ai-notes-consent"),  # owner turns it on or off
        # practice_client_video_link.py — one practice preference, no PHI
        ("get", "/api/users/me/practice/client-video-link"),  # reads the practice preference
        ("put", "/api/users/me/practice/client-video-link"),  # owner turns it on or off
        # supervision.py — clinician's own oversight relationships + accrued hours (no patient PHI)
        ("get", "/api/supervision"),  # lists clinician's own supervision relationships
        ("post", "/api/supervision"),  # creates a clinician supervision relationship
        ("put", "/api/supervision/{relationship_id}"),  # updates a supervision relationship
        ("delete", "/api/supervision/{relationship_id}"),  # deletes a supervision relationship
        ("get", "/api/supervision/{relationship_id}/hours"),  # lists accrued hours (own records)
        ("post", "/api/supervision/{relationship_id}/hours"),  # logs an accrued-hours entry
        # credentialing.py — the clinician's own credential record. No patient
        # data of any kind: these are her licences, her identifiers and her
        # payer panels. The sensitive half (SSN, DOB, tax id, bank details) is
        # not reachable from here at all — it goes through
        # app.credentialing.government_ids, which audits every read and write,
        # and PATCH /intake/answers takes the tenant AuditService for that
        # reason despite appearing on this list for its unencrypted fields.
        ("get", "/api/credentialing/checklist"),  # her own question set and progress
        ("get", "/api/credentialing/checklist/confirmations"),  # her own Tier-0 answers
        ("put", "/api/credentialing/checklist/confirmations/{field_key}"),
        ("patch", "/api/credentialing/checklist/answers"),  # saves her own scalar answers
        ("get", "/api/credentialing/checklist/sources"),  # static provenance vocabulary
        ("get", "/api/credentialing/nppes/{npi}"),  # public registry, her own record, no PHI
        ("get", "/api/credentialing/nppes"),  # same registry, searched by name
        # Her own panel applications: a clinician and an insurer, no patient.
        ("get", "/api/credentialing/panel-applications"),
        ("post", "/api/credentialing/panel-applications"),
        ("patch", "/api/credentialing/panel-applications/{application_id}"),
        ("delete", "/api/credentialing/panel-applications/{application_id}"),
        # Whether Pablo may act for her with payers. Her own status, no patient.
        # The POST and DELETE that CHANGE it are audited; reading is not.
        ("get", "/api/credentialing/payer-authorization"),
        # The authorisation text itself — a document on disk, identical for
        # every clinician and carrying nothing about anyone.
        ("get", "/api/credentialing/payer-authorization/document"),
        ("get", "/api/payers/directory"),  # clearinghouse payer directory, no patient in it
    }
)
