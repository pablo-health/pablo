# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Static guardrail: PHI-touching API routes must declare and call AuditService.

PHI access without an audit entry is a HIPAA § 164.312(b) gap. This is a
pure-stdlib AST check — no app import, no DB, no network — so it runs fast and
deterministically anywhere: CI (via ``test_route_audit_guardrails.py``, which
delegates here), a git pre-commit hook, or a Claude Code PostToolUse hook fired
when a route file is edited.

Rules 1-4 are enforced against the *mounted* path (router prefix + decorator
arg) so prefixed routers (``APIRouter(prefix="/api/patients")``) are not blind
spots; rule 5 covers every function under ``app/``:

  1. No route handler may use an underscore-prefixed ``_audit`` /
     ``_http_request`` parameter — that silences every linter and is a silent
     audit bypass.
  2. A handler that injects the tenant ``audit: AuditService`` must actually
     call ``audit.*`` — otherwise the injection is dead weight and the access
     is unaudited.
  3. **Fail-closed.** EVERY ``@router`` handler must either inject+call the
     tenant ``AuditService`` OR be explicitly classified non-PHI in
     ``AUDIT_EXEMPT_NON_PHI_ROUTES`` with a one-line reason. A route at an
     unrecognized path is NOT assumed safe — silence is a violation, not a
     pass. (Marker matching is kept as rule 4's backstop, not the gate.)
  4. A handler whose mounted path matches a PHI marker must inject the tenant
     ``AuditService`` and may NEVER be lazily exempted: it can only appear in
     the small, heavily-reviewed ``AUDIT_EXEMPT_PHI_ROUTES`` list, never in
     ``AUDIT_EXEMPT_NON_PHI_ROUTES``. The engine treats a marker-matching entry
     in the non-PHI list as a hard config error, so a lazy exemption cannot be
     used to dodge a PHI surface.
  5. No parameter whose name starts with ``_`` may be a ``Depends(...)`` /
     ``Security(...)`` dependency (default, ``Annotated`` metadata, or a type
     alias for such an ``Annotated``, defined in the module or imported from
     another one under ``app/``). Run a side-effect dependency from ``dependencies=[Depends(f)]`` instead. Sites
     older than the rule sit in ``underscore_depends_baseline.txt``, which can
     only shrink.

Note on the two ``*AuditService`` types: only the *tenant* ``AuditService``
(writes per-tenant ``audit_logs``, the HIPAA § 164.312(b) record) satisfies
this check. ``PlatformAuditService`` (the PHI-free cross-tenant ops stream) is
deliberately NOT accepted — a PHI route that wired the platform sink instead of
the tenant sink would otherwise pass while writing to the wrong, PHI-free log.

Run: ``python backend/scripts/check_route_audit.py`` (exits 1 with the list of
violations, 0 if clean). Optional args are file paths; any that are not under
``app/routes/`` are ignored, so it is safe to pass an edited file straight
through from a hook.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent

# Route modules live under app/routes/ in the OSS engine and are scattered
# across saas/**/ in the SaaS overlay. Auto-detect whichever roots exist so
# the identical engine is portable to both repos; the per-repo copy only tunes
# PHI_PATH_MARKERS and AUDIT_EXEMPT_PHI_ROUTES below.
ROUTE_ROOTS: tuple[Path, ...] = tuple(
    d
    for d in (
        _BACKEND / "app" / "routes",
        # The portal's routes live in their own package rather than under
        # app/routes/, and they are the one surface that mints a credential
        # for a caller who had none. Named explicitly so moving them out of
        # app/routes/ did not quietly move them out of this check too.
        _BACKEND / "app" / "portal",
        # A practice's website, managed and served from its own package.
        _BACKEND / "app" / "sites",
        _BACKEND / "saas",
    )
    if d.is_dir()
)

# Path substrings that signal a route touches PHI or PHI-adjacent data.
# Extend this list whenever a new PHI surface is added.
PHI_PATH_MARKERS: tuple[str, ...] = (
    "/patients",
    "/sessions",
    "/appointments",
    "/transcript",
    "/audio",
    "/soap",
    "/notes",
    "/resolve-client",
    "/import-clients",
    "/claims",
    "/patient/chat",
    "/patient/messages",
    "/message-threads",
    # Refill requests, both surfaces: a request names a medication, and the
    # patient's list names every medication they take. Matches
    # /api/patient/refills and /api/refill-requests.
    "/refill",
    # The patient's own intake surface: the form carries their name, their
    # date of birth, why they came and how they have been feeling. Marked
    # PHI so a route added here cannot be classified as ordinary metadata —
    # the only exemptions it admits are the reviewed ones below.
    "/patient/intake",
    # The patient's own document surface. What somebody sends their practice
    # is chart content whatever it turns out to be — an insurance card, a
    # letter from a prior provider — and the routes hand back signed URLs to
    # the files themselves. Marked for the same reason as the line above.
    "/patient/documents",
    # The client's own homework: what their clinician asked them to work on,
    # and the note they leave when they finish it.
    "/patient/homework",
    # Who is waiting for a time with the clinician, and what they want.
    "/waitlist",
)

FORBIDDEN_UNDERSCORE_PARAMS: frozenset[str] = frozenset({"_audit", "_http_request"})

HTTP_METHODS: frozenset[str] = frozenset({"get", "post", "patch", "put", "delete"})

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


def _router_prefixes(tree: ast.Module) -> dict[str, str]:
    """Map each ``X = APIRouter(prefix="...")`` variable to its prefix.

    Route files use two styles: some put the full path in the decorator
    (``@router.get("/api/sessions")``), others use a router prefix plus a
    relative path (``APIRouter(prefix="/api/patients")`` + ``@router.get("")``).
    Resolving the prefix lets PHI-marker matching see the *mounted* path in
    both styles — without it, every prefixed router is invisible to the check.
    """
    prefixes: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Call):
            continue
        func = node.value.func
        is_router_ctor = (isinstance(func, ast.Name) and func.id == "APIRouter") or (
            isinstance(func, ast.Attribute) and func.attr == "APIRouter"
        )
        if not is_router_ctor:
            continue
        prefix = ""
        for kw in node.value.keywords:
            if kw.arg == "prefix" and isinstance(kw.value, ast.Constant):
                prefix = kw.value.value if isinstance(kw.value.value, str) else ""
        for target in node.targets:
            if isinstance(target, ast.Name):
                prefixes[target.id] = prefix
    return prefixes


def _iter_route_handlers(
    files: list[Path],
) -> list[tuple[str, str, ast.FunctionDef | ast.AsyncFunctionDef, Path]]:
    """Return (mounted_path, method, function_node, file) for every
    ``@router.<method>`` handler in ``files``."""
    handlers: list[tuple[str, str, ast.FunctionDef | ast.AsyncFunctionDef, Path]] = []
    for py_file in files:
        tree = ast.parse(py_file.read_text())
        prefixes = _router_prefixes(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for dec in node.decorator_list:
                if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
                    continue
                if not isinstance(dec.func.value, ast.Name):
                    continue
                router_name = dec.func.value.id
                # A decorator receiver counts as a router if it was assigned an
                # APIRouter in this file (robust to any variable name across the
                # SaaS overlay's many routers), with a name-convention fallback
                # for routers imported from elsewhere.
                if (
                    router_name not in prefixes
                    and router_name != "router"
                    and not router_name.endswith("_router")
                ):
                    continue
                if dec.func.attr not in HTTP_METHODS:
                    continue
                if not dec.args or not isinstance(dec.args[0], ast.Constant):
                    continue
                path = dec.args[0].value
                if not isinstance(path, str):
                    continue
                full_path = prefixes.get(router_name, "") + path
                handlers.append((full_path, dec.func.attr, node, py_file))
    return handlers


def _param_names(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    return [arg.arg for arg in (*func.args.args, *func.args.kwonlyargs)]


def _param_annotations(func: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, str]:
    return {
        arg.arg: ast.unparse(arg.annotation)
        for arg in (*func.args.args, *func.args.kwonlyargs)
        if arg.annotation is not None
    }


def _injects_tenant_audit(annotations: dict[str, str]) -> bool:
    """True if any parameter is annotated with the *tenant* ``AuditService``.

    The platform sink (``PlatformAuditService``) contains ``AuditService`` as a
    substring but writes the PHI-free cross-tenant ops log, not the per-tenant
    HIPAA ``audit_logs`` — so it must NOT satisfy the PHI check. Match each
    annotation individually so a handler that injects both services still
    counts on its tenant-``AuditService`` parameter.
    """
    return any(
        "AuditService" in ann and "PlatformAuditService" not in ann for ann in annotations.values()
    )


def _calls_audit(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """True if the function body contains any ``audit.<attr>(...)`` call."""
    for node in ast.walk(func):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "audit"
        ):
            return True
    return False


def _is_route_file(p: Path) -> bool:
    rp = p.resolve()
    if rp.suffix != ".py" or rp.name == "__init__.py" or "__pycache__" in rp.parts:
        return False
    return any(root in rp.parents for root in ROUTE_ROOTS)


def _route_files(paths: list[Path] | None) -> list[Path]:
    """Resolve which route files to scan. ``None`` → every ``*.py`` under the
    detected route roots. Otherwise keep only inputs that live under a route
    root (so a hook can pass an arbitrary edited file and we no-op on non-route
    edits)."""
    if paths is None:
        found: set[Path] = set()
        for root in ROUTE_ROOTS:
            found.update(
                p
                for p in root.rglob("*.py")
                if p.name != "__init__.py" and "__pycache__" not in p.parts
            )
        return sorted(found)
    return [p.resolve() for p in paths if _is_route_file(p)]


def underscore_param_violations(files: list[Path]) -> list[str]:
    out: list[str] = []
    for path, method, func, py_file in _iter_route_handlers(files):
        for name in _param_names(func):
            if name in FORBIDDEN_UNDERSCORE_PARAMS:
                out.append(
                    f"{py_file.name}::{func.name} ({method.upper()} {path}) "
                    f"declares forbidden parameter `{name}` (underscore silences linters)"
                )
    return out


# Rule 5 (PABLO-8gna.19): no underscore-named dependency parameter anywhere
# under app/. ``_: None = Depends(f)`` / ``_ctx: TenantContext = Depends(...)``
# is the shape rule 1 bans for ``_audit``: it tells every linter the value is
# unused, so it reads as dead and invites deletion or quiet reuse. A dependency
# run only for its side effect belongs in ``dependencies=[Depends(f)]`` on the
# route decorator, or on the ``APIRouter`` when every route needs it (see
# routes/tasks.py). A value the body does read gets a real name.
#
# The sites that predate the rule are grandfathered in a committed baseline,
# one ``path:function:param`` per line. The baseline can only shrink: a new
# site fails, and so does a line naming a site that no longer exists.
APP_ROOT = _BACKEND / "app"
UNDERSCORE_DEPENDS_BASELINE = _BACKEND / "scripts" / "underscore_depends_baseline.txt"
_DEPENDS_CALLS: frozenset[str] = frozenset({"Depends", "Security"})


def _is_depends_call(node: ast.expr | None) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
    return name in _DEPENDS_CALLS


def _annotated_depends(annotation: ast.expr | None) -> bool:
    """True for ``Annotated[T, Depends(f)]`` (or ``Security``) in any metadata slot."""
    if not isinstance(annotation, ast.Subscript):
        return False
    base = annotation.value
    base_name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", None)
    if base_name != "Annotated" or not isinstance(annotation.slice, ast.Tuple):
        return False
    return any(_is_depends_call(meta) for meta in annotation.slice.elts[1:])


def _depends_defaults(func: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, ast.expr | None]:
    """Map every parameter name to its default expression (``None`` if it has none)."""
    args = func.args
    positional = [*args.posonlyargs, *args.args]
    pos_defaults: list[ast.expr | None] = [None] * (len(positional) - len(args.defaults))
    pos_defaults.extend(args.defaults)
    out = {arg.arg: default for arg, default in zip(positional, pos_defaults, strict=True)}
    out.update(
        {arg.arg: default for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True)}
    )
    return out


def _alias_target(node: ast.stmt) -> tuple[str, ast.expr] | None:
    """``(name, value)`` for a module-level type alias: ``X = ...``,
    ``X: TypeAlias = ...`` or ``type X = ...``."""
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
        if isinstance(target, ast.Name):
            return target.id, node.value
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
        return node.target.id, node.value
    if isinstance(node, ast.TypeAlias) and isinstance(node.name, ast.Name):
        return node.name.id, node.value
    return None


def _local_depends_aliases(tree: ast.Module) -> set[str]:
    """Names this module binds to an ``Annotated[T, Depends(f)]`` at top level."""
    out: set[str] = set()
    for node in tree.body:
        alias = _alias_target(node)
        if alias and _annotated_depends(alias[1]):
            out.add(alias[0])
    return out


def _resolve_import(py_file: Path, node: ast.ImportFrom, root: Path) -> Path | None:
    """The file under ``root`` that a ``from X import ...`` names, if it is one.

    Handles relative imports and the absolute ``app.`` / ``backend.app.`` forms;
    anything outside the tree (FastAPI, third parties) resolves to ``None``.
    """
    parts = (node.module or "").split(".") if node.module else []
    if node.level:
        base = py_file.resolve().parent
        for _ in range(node.level - 1):
            base = base.parent
    else:
        for prefix in (["backend", root.name], [root.name]):
            if parts[: len(prefix)] == prefix:
                parts = parts[len(prefix) :]
                break
        else:
            return None
        base = root.resolve()
    target = base.joinpath(*parts) if parts else base
    for candidate in (target.with_suffix(".py"), target / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def _depends_aliases(
    py_file: Path, tree: ast.Module, root: Path, cache: dict[Path, set[str]]
) -> set[str]:
    """Alias names usable in ``py_file`` that carry a ``Depends``: its own
    top-level aliases plus any it imports (under the same or an ``as`` name)
    from another module in the tree. One hop: a re-export of a re-export is
    not followed."""
    names = _local_depends_aliases(tree)
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom):
            continue
        source = _resolve_import(py_file, node, root)
        if source is None:
            continue
        if source not in cache:
            cache[source] = _local_depends_aliases(ast.parse(source.read_text()))
        names.update(a.asname or a.name for a in node.names if a.name in cache[source])
    return names


def _names_alias(annotation: ast.expr | None, aliases: set[str]) -> bool:
    """True for ``Alias``, ``Alias | None`` and ``Optional[Alias]``."""
    if isinstance(annotation, ast.Name):
        return annotation.id in aliases
    if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
        return _names_alias(annotation.left, aliases) or _names_alias(annotation.right, aliases)
    if isinstance(annotation, ast.Subscript):
        base = annotation.value
        base_name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", None)
        if base_name == "Optional":
            return _names_alias(annotation.slice, aliases)
    return False


def underscore_depends_sites(files: list[Path], root: Path) -> list[tuple[str, int, str, str]]:
    """Return ``(path relative to root's parent, line, function, param)`` for every
    underscore-named parameter that FastAPI resolves as a dependency: its default
    is a ``Depends(...)`` / ``Security(...)`` call, its annotation is an
    ``Annotated[T, Depends(...)]``, or its annotation names a type alias for one
    (defined in the module or imported from another module under ``root``)."""
    sites: list[tuple[str, int, str, str]] = []
    alias_cache: dict[Path, set[str]] = {}
    for py_file in files:
        rel = py_file.resolve().relative_to(root.resolve().parent).as_posix()
        tree = ast.parse(py_file.read_text())
        aliases = _depends_aliases(py_file, tree, root, alias_cache)
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            defaults = _depends_defaults(node)
            all_args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
            for arg in all_args:
                if not arg.arg.startswith("_"):
                    continue
                if (
                    _is_depends_call(defaults.get(arg.arg))
                    or _annotated_depends(arg.annotation)
                    or _names_alias(arg.annotation, aliases)
                ):
                    sites.append((rel, arg.lineno, node.name, arg.arg))
    return sorted(sites)


def load_underscore_depends_baseline(path: Path = UNDERSCORE_DEPENDS_BASELINE) -> set[str]:
    """Read the grandfathered ``path:function:param`` lines (``#`` comments ignored)."""
    if not path.is_file():
        return set()
    lines = (line.strip() for line in path.read_text().splitlines())
    return {line for line in lines if line and not line.startswith("#")}


def underscore_depends_violations(
    files: list[Path],
    *,
    root: Path = APP_ROOT,
    baseline: set[str] | None = None,
    full_scan: bool = True,
) -> list[str]:
    """New underscore Depends sites, plus (on a full scan) stale baseline lines."""
    if baseline is None:
        baseline = load_underscore_depends_baseline()
    out: list[str] = []
    seen: set[str] = set()
    for rel, line, func, param in underscore_depends_sites(files, root):
        key = f"{rel}:{func}:{param}"
        seen.add(key)
        if key in baseline:
            continue
        out.append(
            f"{rel}:{line} {func} declares dependency parameter `{param}` "
            f"(underscore silences linters). Move it to dependencies=[Depends(...)] on "
            f"the route decorator (or the APIRouter when every route needs it); if the "
            f"body reads it, give it a real name"
        )
    if full_scan:
        out.extend(
            f"{UNDERSCORE_DEPENDS_BASELINE.name} lists `{key}`, which no longer exists: "
            f"delete the line (the baseline only shrinks)"
            for key in sorted(baseline - seen)
        )
    return out


def _app_files(paths: list[Path] | None, root: Path = APP_ROOT) -> list[Path]:
    """Every ``*.py`` under ``root`` (``None``), or the given paths that live there."""
    if not root.is_dir():
        return []
    if paths is None:
        return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)
    resolved = root.resolve()
    return [p.resolve() for p in paths if p.suffix == ".py" and resolved in p.resolve().parents]


def injected_but_uncalled_violations(files: list[Path]) -> list[str]:
    out: list[str] = []
    for path, method, func, py_file in _iter_route_handlers(files):
        annotations = _param_annotations(func)
        if not _injects_tenant_audit(annotations):
            continue
        if not _calls_audit(func):
            out.append(
                f"{py_file.name}::{func.name} ({method.upper()} {path}) "
                f"injects AuditService but never calls audit.*"
            )
    return out


def fail_closed_audit_violations(files: list[Path]) -> list[str]:
    """Every handler must audit, be a reviewed PHI-marker exemption, or be an
    explicit non-PHI classification. Anything else is a fail-closed violation."""
    out: list[str] = []
    for path, method, func, py_file in _iter_route_handlers(files):
        if _injects_tenant_audit(_param_annotations(func)):
            continue  # audits (injected-but-uncalled rule covers dead injection)
        marker = next((m for m in PHI_PATH_MARKERS if m in path), None)
        if marker is not None:
            # PHI-marker path: the reviewed marker list is the only escape.
            if (method, path) in AUDIT_EXEMPT_PHI_ROUTES:
                continue
            out.append(
                f"{py_file.name}::{func.name} ({method.upper()} {path}) "
                f"matches PHI marker '{marker}' but does not inject AuditService"
            )
            continue
        # No marker: fail-closed — must be explicitly classified non-PHI.
        if (method, path) in AUDIT_EXEMPT_NON_PHI_ROUTES:
            continue
        out.append(
            f"{py_file.name}::{func.name} ({method.upper()} {path}) "
            f"is unaudited and unclassified — inject the tenant AuditService, or "
            f"if it touches no patient PHI add (method, mounted_path) to "
            f"AUDIT_EXEMPT_NON_PHI_ROUTES with a reason"
        )
    return out


def _exempt_config_violations() -> list[str]:
    """Backstop: a PHI-marker path may never be lazily exempted. Any entry in
    AUDIT_EXEMPT_NON_PHI_ROUTES that matches a marker is a hard config error."""
    out: list[str] = []
    for method, path in sorted(AUDIT_EXEMPT_NON_PHI_ROUTES):
        marker = next((m for m in PHI_PATH_MARKERS if m in path), None)
        if marker is not None:
            out.append(
                f"AUDIT_EXEMPT_NON_PHI_ROUTES contains ({method!r}, {path!r}) which "
                f"matches PHI marker '{marker}' — a PHI-marker path may not be lazily "
                f"exempted. Audit it, or if it is genuinely metadata-only move it to "
                f"the reviewed AUDIT_EXEMPT_PHI_ROUTES list."
            )
    return out


def iter_route_paths(paths: list[Path] | None = None) -> list[tuple[str, str]]:
    """Return sorted (method, mounted_path) pairs for every route handler.

    Same AST walk ``find_violations`` uses, exposed for callers that just want
    the route table (e.g. the pentest context pack) without the audit checks.
    """
    files = _route_files(paths)
    return sorted({(method, path) for path, method, _func, _file in _iter_route_handlers(files)})


def find_violations(paths: list[Path] | None = None) -> list[str]:
    # Rule 5 covers every module under app/, not just route files, and checks
    # the baseline for stale lines only on a full scan (a hook passes one file).
    depends = underscore_depends_violations(_app_files(paths), full_scan=paths is None)
    files = _route_files(paths)
    if not files:
        # Non-route edit (e.g. a hook firing on an unrelated file) → only rule 5.
        # The static config check still runs on any real scan, since a full scan
        # or a route-file edit always yields files.
        return depends
    return [
        *depends,
        *_exempt_config_violations(),
        *underscore_param_violations(files),
        *injected_but_uncalled_violations(files),
        *fail_closed_audit_violations(files),
    ]


_FIX_HINT = (
    "Fix: if the route touches patient PHI, inject `audit: AuditService = "
    "Depends(get_audit_service)` and log the access (e.g. audit.log_*_action(...)). "
    "If it touches NO patient PHI, add (method, mounted_path) to "
    "AUDIT_EXEMPT_NON_PHI_ROUTES in backend/scripts/check_route_audit.py with a "
    "one-line reason. A PHI-marker path (e.g. /sessions, /patients) may only go in "
    "the reviewed AUDIT_EXEMPT_PHI_ROUTES list, never the non-PHI one. The platform "
    "PlatformAuditService does NOT satisfy this — PHI must hit the tenant AuditService. "
    "(CLAUDE.md guardrail #1 — PHI access without an audit entry is a HIPAA gap.) "
    "An underscore Depends parameter (rule 5) names its own fix in its line above."
)


def main(argv: list[str] | None = None) -> int:
    paths = [Path(a) for a in argv] if argv else None
    violations = find_violations(paths)
    if not violations:
        return 0
    print("Route-audit guardrail failed:", file=sys.stderr)
    for v in violations:
        print(f"  - {v}", file=sys.stderr)
    print(f"\n{_FIX_HINT}", file=sys.stderr)
    return 1


def run_hook() -> int:
    """Claude Code PostToolUse entry point.

    Reads the hook payload from stdin, acts only when the edited file is a
    route module, and exits 2 (the code that feeds stderr back to the agent)
    if that file introduces a guardrail violation. Any malformed payload or
    non-route edit is a silent exit 0 — the hook must never get in the way of
    unrelated edits.
    """
    import json

    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    file_path = (payload.get("tool_input") or {}).get("file_path")
    if not file_path:
        return 0
    violations = find_violations([Path(file_path)])
    if not violations:
        return 0
    print("Route-audit guardrail (edit-time):", file=sys.stderr)
    for v in violations:
        print(f"  - {v}", file=sys.stderr)
    print(f"\n{_FIX_HINT}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    if "--hook" in sys.argv[1:]:
        raise SystemExit(run_hook())
    raise SystemExit(main(sys.argv[1:]))
