# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""
Main FastAPI application for Pablo.
"""

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager

import anyio.to_thread
from fastapi import APIRouter, Depends, FastAPI, Response, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from .api_errors import register_exception_handlers
from .auth.route_security import truly_public
from .db import get_engine
from .db.middleware import DatabaseSessionMiddleware
from .diagnostics.router import (
    diagnostic_assessments_router,
    diagnostic_definitions_router,
    patient_diagnostic_assessments_router,
)
from .inbox.sources import register_builtin_sources
from .logging_config import configure_logging
from .medications.router import medications_router
from .middleware import (
    DPoPMiddleware,
    GeneralIPRateLimitMiddleware,
    HTTPSEnforcementMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from .notes import get_default_registry, register_builtin_note_types
from .notes.practice_types import RepositoryPracticeNoteTypeSource
from .outcome_measures.router import (
    outcome_measures_router,
    patient_outcome_measures_router,
)
from .portal import account_routes as portal_account_routes
from .portal import booking_button_routes
from .portal import host_routes as portal_host_routes
from .portal import invite_template_routes as portal_invite_template_routes
from .portal import practice_routes as portal_practice_routes
from .portal import recovery as portal_recovery
from .portal import routes as portal_routes
from .portal import sender_routes as portal_sender_routes
from .portal import settings_routes as portal_settings_routes
from .portal import welcome_routes as portal_welcome_routes
from .portal.module_gate import require_portal_module
from .portal.resolver import register_portal_resolver
from .repositories import get_practice_note_type_repository
from .routes import (
    admin,
    admin_pentest,
    appointment_types,
    auth,
    availability_week,
    away_periods,
    billing_export,
    billing_queue,
    billing_report,
    booking_links,
    calendar_import,
    calendar_visibility,
    chat,
    claim_status,
    claim_webhooks,
    claims,
    claims_export,
    client_ai_consent,
    client_merge,
    companion_devices,
    compliance,
    coverage,
    coverage_import,
    covering,
    credentialing,
    dashboard,
    domain_connect,
    drive_copy,
    ehr_routes,
    eligibility_refresh,
    good_faith_estimates,
    group_notes,
    groups,
    homework,
    ical_sync,
    inbox,
    instrument_licenses,
    intake_blank_forms,
    intake_documents,
    intake_packets,
    internal_transcription,
    launch,
    migration,
    note_chart_proposals,
    note_mdm,
    note_redraft,
    note_type_derive,
    note_types,
    notes,
    outside_sessions,
    passkey,
    patient_activity,
    patient_allergies,
    patient_appointments,
    patient_booking,
    patient_chart_history,
    patient_chart_proposals,
    patient_chat,
    patient_clinicians,
    patient_documents,
    patient_email_consent,
    patient_import_origin,
    patient_intake,
    patient_intake_assignments,
    patient_intake_estimates,
    patient_intake_export,
    patient_intake_review,
    patient_messages,
    patient_payments,
    patient_preferences,
    patient_problems,
    patient_profile,
    patient_statements,
    patient_write_offs,
    patients,
    payment_webhooks,
    people_term,
    practice_admins,
    practice_agreement,
    practice_ai_notes_consent,
    practice_balances,
    practice_billing,
    practice_client_video_link,
    practice_domains,
    practice_hold,
    practice_invites,
    practice_locations,
    practice_members,
    practice_overview,
    practice_roles,
    practice_services,
    practice_supervision,
    public_booking,
    refill_requests,
    scheduling,
    service_when,
    session_dictations,
    sessions,
    software_update,
    superbills,
    supervision,
    telehealth,
    telehealth_webhooks,
    users,
    visit_codes,
    visit_times,
    waitlist,
)
from .routes import tasks as task_routes
from .settings import Settings, get_settings, log_startup_posture
from .sites import public_routes as site_public_routes
from .sites import routes as site_routes
from .version_check import get_min_versions, get_server_version

configure_logging(level=os.environ.get("LOG_LEVEL", "INFO"))

logger = logging.getLogger(__name__)
settings = get_settings()

# Security: warn loudly if development mode bypasses are active
if settings.is_development:
    logger.warning(
        "SECURITY: Running in development mode — "
        "MFA enforcement, admin checks, and HTTPS enforcement are DISABLED. "
        "Do NOT use ENVIRONMENT=development in production."
    )

log_startup_posture(settings, logger)


def _refuse_loops_in_multiple_workers(settings: Settings) -> None:
    """Fail startup when more than one worker would each run the background loops.

    The loops started in ``lifespan`` take no cross-process lock, so with
    WEB_CONCURRENCY=2 the claims pipeline would submit from two processes at
    once. Refusing to start is the safe answer; the loops also run as
    scheduled jobs, which is what a multi-worker deployment should use.
    """
    if settings.web_concurrency <= 1 or settings.is_saas:
        return
    enabled = [
        name
        for name, on in (
            ("CALENDAR_AUTO_SYNC_ENABLED", settings.calendar_auto_sync_enabled),
            ("CLAIMS_PIPELINE_ENABLED", settings.claims_pipeline_enabled),
        )
        if on
    ]
    if enabled:
        raise RuntimeError(
            f"WEB_CONCURRENCY={settings.web_concurrency} with in-process background "
            f"loops on ({', '.join(enabled)}): each worker would run its own copy. "
            "Set those to false and run the loops as scheduled jobs, or set "
            "WEB_CONCURRENCY=1."
        )


def raise_worker_thread_limit(limit: int) -> None:
    """Give sync routes, sync dependencies and ``run_in_threadpool`` ``limit`` threads.

    anyio's default is 40 per event loop. A request keeps its pooled database
    connection from its first query to its commit, across several of those
    thread hops. With fewer threads than requests in flight, newly arrived
    requests could take every thread while they waited for a connection, and
    the requests holding the connections then never got a thread to finish
    on: the process stood still until the pool timeout, and the same wait
    re-formed under continued load. Threads are started on demand, so a high
    limit costs nothing while idle. Never lowers the limit.

    Must run on the serving event loop (the limiter is per loop).
    """
    limiter = anyio.to_thread.current_default_thread_limiter()
    limiter.total_tokens = max(limiter.total_tokens, limit)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Manage background tasks across the application lifecycle."""
    from .services.llm_telemetry import init_llm_tracing

    # No-op unless a collector endpoint is configured (see settings).
    init_llm_tracing(settings)

    # app_url defaults to http://localhost:3000 so a local checkout works with
    # no .env. Outside development that default is silently wrong: the launch
    # router builds the companion handoff as "{app_url}/launch/{intent_id}",
    # so an unset APP_URL hands the desktop app a link to the therapist's own
    # machine and Start Session does nothing. It also drives the Stripe portal
    # return_url. Nothing failed loudly, so this went unnoticed in a deployed
    # environment — hence the startup check.
    if not settings.is_development and "localhost" in settings.app_url:
        logger.error(
            "APP_URL is unset or points at localhost (%s). Companion launch "
            "links and Stripe billing return URLs are broken in this "
            "environment. Set APP_URL to the public frontend origin "
            "(e.g. https://app.pablo.health).",
            settings.app_url,
        )

    _refuse_loops_in_multiple_workers(settings)
    raise_worker_thread_limit(settings.worker_thread_limit)

    tasks: list[asyncio.Task[None]] = []
    if settings.database_pool_stats_interval_seconds > 0:
        from .db.pool_stats import pool_stats_loop

        tasks.append(
            asyncio.create_task(pool_stats_loop(settings.database_pool_stats_interval_seconds))
        )
    if settings.calendar_auto_sync_enabled and not settings.is_saas:
        from .background_sync import calendar_sync_loop

        tasks.append(asyncio.create_task(calendar_sync_loop()))
        logger.info("Started background calendar sync (every 15 min)")
    if settings.claims_pipeline_enabled and not settings.is_saas:
        from .jobs.claims_pipeline import claims_pipeline_loop

        tasks.append(asyncio.create_task(claims_pipeline_loop()))
        logger.info(
            "Started the claims pipeline (every %d min)", settings.claims_pipeline_interval_minutes
        )
    yield
    for task in tasks:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    # The clearinghouse SDK runs on a loop of its own, on a daemon thread, and
    # its clients hold sessions that have to be closed by that loop rather than
    # this one. Nothing starts it unless a clearinghouse call was actually
    # made, so on a deployment that files no claims this does nothing.
    from .claims.stedi_sdk import shutdown_sdk

    await asyncio.to_thread(shutdown_sdk)


app = FastAPI(
    title=settings.api_title,
    description=settings.api_description,
    version=get_server_version(),
    debug=settings.debug,
    docs_url="/docs" if settings.is_development else None,
    redoc_url="/redoc" if settings.is_development else None,
    openapi_url="/openapi.json" if settings.is_development else None,
    lifespan=lifespan,
)

register_exception_handlers(app)

# Populate the note-type registry with the built-in note types, and resolve
# each practice's own types from its schema. Downstream consumers may register
# additional formats against the same default registry.
register_builtin_note_types(get_default_registry())
get_default_registry().set_practice_source(
    RepositoryPracticeNoteTypeSource(get_practice_note_type_repository)
)

# DPoP proof-validation middleware. Added BEFORE DatabaseSessionMiddleware
# so it ends up *inside* it at request time (add_middleware is
# outermost-last): the device lookup needs the request-scoped DB session,
# and the user resolution reuses the identity the DB-session middleware
# already verified+cached. Hard no-op unless ENABLE_DPOP_VALIDATION is on.
# See docs/design/companion-dpop-binding.md § Stage 2.
app.add_middleware(DPoPMiddleware, settings=settings)

# Database session middleware (must be added before security middleware
# so it wraps the request lifecycle inside the security layer).
#
# Importing the app touches no database. Schemas are provisioned by the
# migrate step (backend/bin/migrate.py), which runs before the app starts:
# provisioning here ran on every container start, under an advisory lock, and
# a slow first database connection on a new instance crashed the import.
app.add_middleware(DatabaseSessionMiddleware)

# General per-address request ceiling. Added AFTER DatabaseSessionMiddleware
# so it sits OUTSIDE it at request time: a refused request is answered before
# a session is opened or a pooled connection drawn. Off unless
# GENERAL_IP_RATE_LIMIT_PER_MIN is above 0.
app.add_middleware(GeneralIPRateLimitMiddleware, settings=settings)

# Security middleware - HIPAA TLS enforcement (order matters: security first)
app.add_middleware(SecurityHeadersMiddleware, settings=settings)
app.add_middleware(HTTPSEnforcementMiddleware, settings=settings)

# CORS configuration
# Request headers a cross-origin browser may send. The X-Client-* headers
# describe the client (its build, app, device, browser and version) and are
# optional: a client that sends none of them is served the same way. They are
# listed so a deployment whose frontend and API sit on different origins does
# not start failing preflight when a newer client begins sending one.
CORS_ALLOW_HEADERS = [
    "Authorization",
    "Content-Type",
    "X-Tenant-ID",
    "X-Client-Version",
    "X-Client-Platform",
    "X-Client-Build",
    "X-Client-App",
    "X-Client-Device",
    "X-Client-Browser",
    "X-Pablo-Background",
]

# Parse CORS origins (comma-separated string to list)
cors_origins = [origin.strip() for origin in settings.cors_origins.split(",")]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=settings.cors_allow_credentials,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=CORS_ALLOW_HEADERS,
    # A download saves under the name the route sends, and a superbill carries
    # its warnings beside it; a cross-origin page reads neither unless listed here.
    expose_headers=["Content-Disposition", "X-Superbill-Warnings"],
)

# Request-context middleware — added last so it wraps every other layer
# as the outermost middleware. request_id is then set before any
# downstream logging (including HTTPS-rejected responses) and the id
# survives onto the X-Request-Id response header for clients.
app.add_middleware(RequestContextMiddleware)

# Core routes (always included)
app.include_router(auth.router)
app.include_router(passkey.router)
app.include_router(admin.router)
app.include_router(admin_pentest.router)
app.include_router(drive_copy.router)
app.include_router(users.router)
app.include_router(companion_devices.router)
app.include_router(practice_agreement.router)
app.include_router(people_term.router)
app.include_router(practice_ai_notes_consent.router)
app.include_router(practice_client_video_link.router)
app.include_router(practice_hold.router)
# Before the patients router, whose /{patient_id} paths would otherwise match it.
app.include_router(coverage_import.router)
app.include_router(patients.router)
app.include_router(patient_activity.router)
app.include_router(client_merge.router)
app.include_router(patient_allergies.router)
app.include_router(patient_preferences.router)
app.include_router(patient_problems.router)
app.include_router(patient_chart_history.router)
app.include_router(practice_billing.router)
app.include_router(practice_locations.router)
app.include_router(practice_domains.router)
app.include_router(practice_admins.router)
app.include_router(calendar_visibility.router)
app.include_router(practice_supervision.practice_router)
app.include_router(practice_supervision.router)
app.include_router(practice_members.router)
app.include_router(practice_roles.router)
app.include_router(practice_overview.router)
app.include_router(patient_clinicians.router)
app.include_router(groups.router)
app.include_router(group_notes.router)
app.include_router(practice_invites.router)
app.include_router(practice_invites.invitee_router)
# The single-VM install's update notice; answers 404 unless SELF_UPDATE_ENABLED.
app.include_router(software_update.router)
# The practice's website: managed in Settings > Website, served to its hosts.
app.include_router(site_routes.router)
app.include_router(site_public_routes.router)
app.include_router(domain_connect.router)
app.include_router(coverage.payers_router)
app.include_router(coverage.router)
app.include_router(coverage.jobs_router)
app.include_router(eligibility_refresh.router)
app.include_router(eligibility_refresh.jobs_router)
app.include_router(eligibility_refresh.profiles_router)
# The export router mounts ``/api/claims/export.csv`` and must come before
# the claims router, whose ``/api/claims/{claim_id}`` would otherwise match it.
app.include_router(claims_export.router)
app.include_router(claim_status.router)
app.include_router(claims.router)
app.include_router(claims.patient_claims_router)
app.include_router(claim_webhooks.router)
app.include_router(superbills.router)
app.include_router(patient_statements.router)
app.include_router(good_faith_estimates.router)
app.include_router(good_faith_estimates.practice_router)
app.include_router(billing_queue.router)
app.include_router(practice_balances.router)
app.include_router(billing_export.router)
app.include_router(billing_report.router)
app.include_router(scheduling.router)
app.include_router(availability_week.router)
app.include_router(appointment_types.router)
app.include_router(service_when.router)
app.include_router(practice_services.router)


def portal_module_routers(modules: Iterable[str]) -> list[APIRouter]:
    """The patient-facing routers to mount for a given set of portal modules.

    A portal module whose name is not in ``PORTAL_MODULES`` has its
    patient-facing router left out of the application entirely, so its paths
    answer 404 to a patient holding a perfectly good session. That is the
    point: the shell draws its navigation from the capability document, and
    "the shell doesn't show it" is never the only thing standing in front of
    a route.

    ``app.portal.modules`` then reads the answer back off the ASSEMBLED route
    table rather than off the setting, so the capability document and the
    mounting cannot drift apart. This function is the one place the setting
    turns into routers, which is what makes that round trip testable without
    re-importing this module.

    Clinician-facing routers are not here and are mounted unconditionally: a
    practice's own staff reading their own chart data is not a portal module,
    and turning the patient side of messaging off must not take the
    practice's inbox with it.

    ``chat`` is absent for a different reason. It has a gate of its own
    (``enable_patient_portal_chat``, see :func:`chat_routers`), and that flag
    is what decides whether this build serves the client-facing assistant at
    all; naming it in ``PORTAL_MODULES`` decides whether the portal offers
    it, which is the narrower question the capability document answers.
    """
    return [router for _name, router in _portal_module_router_pairs(modules)]


def chat_routers(*, clinician_chat: bool, portal_chat: bool) -> list[APIRouter]:
    """The chat routers this build serves.

    Two switches, because they answer different questions. The clinician's
    chart chat (``/api/chat``) is a tool a clinician uses about a client. The
    client-facing assistant (``/api/patient/chat``) is something a client
    talks to alone, and stays off until its crisis handling is enforced
    outside the prompt. Turning one off never takes the other with it, and
    neither touches portal messaging, which is a portal module.
    """
    routers: list[APIRouter] = []
    if clinician_chat:
        routers.append(chat.router)
    if portal_chat:
        routers.append(patient_chat.router)
    return routers


def _portal_module_router_pairs(modules: Iterable[str]) -> list[tuple[str, APIRouter]]:
    """:func:`portal_module_routers`, with the module each router belongs to."""
    wanted = frozenset(modules)
    by_module: dict[str, APIRouter] = {
        "intake": patient_intake.router,
        "messaging": patient_messages.patient_messages_router,
        "appointments": patient_appointments.router,
        "refills": refill_requests.patient_refills_router,
        "homework": homework.patient_homework_router,
    }
    return [(name, router) for name, router in by_module.items() if name in wanted]


# Same principal as the clinician routes above, and not a clinician — see
# each module's docstring. Mounted only when the module list names them, and
# refused (404) to the clients of a practice that has turned the module off.
for _name, _router in _portal_module_router_pairs(settings.portal_module_names):
    app.include_router(_router, dependencies=[Depends(require_portal_module(_name))])

# Same principal, and the one place a patient WRITES. Two sessions per request,
# each single-principal — see the module docstring. Booking is part of
# appointments, so a practice that turns appointments off turns it off too.
app.include_router(
    patient_booking.router, dependencies=[Depends(require_portal_module("appointments"))]
)
app.include_router(sessions.router)
app.include_router(visit_codes.router)
app.include_router(visit_times.router)
app.include_router(internal_transcription.router)
app.include_router(dashboard.router)
app.include_router(notes.router)
app.include_router(notes.patient_notes_router)
app.include_router(notes.internal_jobs_router)
app.include_router(note_redraft.router)
app.include_router(note_chart_proposals.router)
app.include_router(patient_chart_proposals.router)
app.include_router(patient_import_origin.router)
app.include_router(note_mdm.router)
app.include_router(session_dictations.router)
app.include_router(patient_documents.patient_documents_router)
app.include_router(patient_documents.documents_router)
app.include_router(patient_documents.internal_jobs_router)
app.include_router(migration.internal_jobs_router)
# The patient's own half of the same table. Unconditional rather than a
# portal module: it is the seam the modules that DO gate — sending in what
# an intake form asked for, attaching a file to a message — both upload
# through, so gating it here would turn one module off from under another.
# It answers nothing without a stepped-up patient principal.
app.include_router(patient_documents.patient_router)
# A client's copy of the Good Faith Estimates the practice issued them: a notice
# federal law says they must be given, so no module setting hides it.
app.include_router(good_faith_estimates.patient_router)
# The practice's side of the same threads, and the clinician's chart view of
# them. Unconditional: staff reading their own inbox is not a portal module.
# The patient's half went up with the portal modules above.
app.include_router(patient_messages.patient_threads_router)
app.include_router(patient_messages.message_threads_router)
app.include_router(refill_requests.refill_requests_router)
# The clinician's half of homework: reading a note's plan, confirming what
# it proposes. Unconditional, like the chart it sits on; the client's half
# went up with the portal modules above.
app.include_router(homework.router)
# The clinician's waitlist: the list itself, and one client's place on it.
app.include_router(waitlist.router)
app.include_router(waitlist.patient_waitlist_router)
# The clinician's away dates; the acknowledgment they drive is sent from the
# portal's own message and refill routes.
app.include_router(away_periods.router)
# A colleague answering a request to cover those dates.
app.include_router(covering.router)
# One list of everything that needs the clinician. Its sources are
# registered here like a deployment's own would be; one a deployment already
# registered for the same kind is kept.
register_builtin_sources()
app.include_router(inbox.router)
app.include_router(patient_payments.router)
app.include_router(patient_write_offs.router)
app.include_router(client_ai_consent.router)
app.include_router(payment_webhooks.router)
app.include_router(telehealth.router)
app.include_router(telehealth_webhooks.router)
app.include_router(ehr_routes.route_router)
app.include_router(ehr_routes.navigate_router)
app.include_router(ical_sync.router)
app.include_router(calendar_import.router)
app.include_router(outside_sessions.router)
app.include_router(migration.router)
app.include_router(note_types.router)
app.include_router(note_type_derive.router)
app.include_router(compliance.router)
app.include_router(task_routes.router)
app.include_router(supervision.router)
app.include_router(credentialing.router)
app.include_router(outcome_measures_router)
app.include_router(patient_outcome_measures_router)
app.include_router(medications_router)
app.include_router(diagnostic_definitions_router)
app.include_router(diagnostic_assessments_router)
app.include_router(patient_diagnostic_assessments_router)
# The client-facing assistant's mount gate is its own flag, not the portal
# module list — see ``portal_module_routers`` for why the two questions are
# different. Naming "chat" in PORTAL_MODULES is what puts it in the portal's
# navigation; the flag is what makes it exist.
for _router in chat_routers(
    clinician_chat=settings.enable_patient_chat,
    portal_chat=settings.enable_patient_portal_chat,
):
    app.include_router(_router)
# The patient's own half of intake went up with the portal modules above.
# The clinician's read of what that form collected is unconditional for a
# different reason: it sits behind the ordinary clinician door, and an
# already-collected clinical record should stay readable whatever else a
# deployment has turned off.
app.include_router(patient_intake.clinician_router)
# Building the form, as opposed to answering it. Unconditional and behind
# the ordinary clinician door: a practice editing its own paperwork touches
# no patient data and needs no patient front door to be open.
app.include_router(intake_packets.router)
# What the engine knows about each instrument, and what this practice is
# licensed to ask. Same door and same reason as the form builder: an
# instrument's rights are a fact about the instrument, and a practice's
# permission is its own record, so nothing here is anybody's chart.
app.include_router(instrument_licenses.router)
# The documents a practice asks people to sign, and the portal's read of
# one. Unconditional for the same two reasons as the pair above: the
# clinician half is ordinary practice paperwork behind the ordinary door,
# and the patient half answers 401 with no resolver registered.
app.include_router(intake_documents.router)
# The documents a practice can start from, behind the same door.
app.include_router(intake_documents.starter_router)
# The patient half is part of intake, so a practice that turns intake off
# turns it off too; the same for the two patient routers below.
app.include_router(
    intake_documents.patient_router, dependencies=[Depends(require_portal_module("intake"))]
)
# The practice's own empty paperwork, and the portal's download of one.
# Same shape and same reasons as the pair above: practice-level rows on the
# clinician side, and a patient half that answers 401 with no resolver
# registered.
app.include_router(intake_blank_forms.router)
app.include_router(
    intake_blank_forms.patient_router, dependencies=[Depends(require_portal_module("intake"))]
)
# Sending a form to a patient and them filling it in. Both routers are
# unconditional for the reasons above: the patient half answers 401 with no
# resolver registered, and the clinician half sits behind the ordinary
# clinician door.
app.include_router(
    patient_intake_assignments.router, dependencies=[Depends(require_portal_module("intake"))]
)
app.include_router(patient_intake_assignments.clinician_router)
app.include_router(
    patient_intake_estimates.router, dependencies=[Depends(require_portal_module("intake"))]
)
# Reading a form that came back and answering it: corrections, acceptance,
# and a value entered for somebody in the room. Clinician-only, so it is
# unconditional for the same reason the read beside it is.
app.include_router(patient_intake_review.clinician_router)
# The same form as one file to keep, print or hand over. Clinician-only,
# and mounted beside the review it is reached from.
app.include_router(patient_intake_export.clinician_router)
# Companion launch-intent handoff. Mounted only when the flag is on so
# /api/launch/* returns 404 until the desktop companions ship the
# verified-link redemption path. See docs/design/companion-thin-client.md.
if settings.enable_launch_intent:
    app.include_router(launch.router)
# Public booking links (docs/design/public-booking.md). Management CRUD is
# always mounted; the unauthenticated /api/public/* surface only when the
# deployment opts in.
app.include_router(booking_links.router)
# Where a practice's "Book a session" link goes, on its website and in its portal.
app.include_router(booking_button_routes.router)
if settings.public_booking_enabled:
    app.include_router(public_booking.router)
# Patient portal sign-in. Mounting it publishes a surface that mints
# credentials for callers who have none, so it waits for the deployment to
# say yes; with the flag off every path here answers 404. The resolver is
# registered alongside it, because a session nothing can resolve is not a
# session — and it registers on the process-wide registry, which is why this
# happens once, here, rather than per request.
if settings.enable_patient_portal:
    app.include_router(portal_routes.router)
    app.include_router(portal_practice_routes.router)
    # Which practice's portal a practice's own host serves.
    app.include_router(portal_host_routes.router)
    # The practice's invitation wording, and one client's invitation previewed.
    app.include_router(portal_invite_template_routes.router)
    # The welcome a practice's clients read on the portal's home screen.
    app.include_router(portal_welcome_routes.router)
    # Whether the practice offers its clients the portal at all.
    app.include_router(portal_settings_routes.router)
    # Who the practice's email to clients is from, and where replies go.
    app.include_router(portal_sender_routes.router)
    # Sign-out, the capability document, and recovery. Same flag: all three
    # are the portal's own account surface, and recovery in particular mints
    # a credential for a caller who has none, which is exactly the decision
    # the flag exists to make.
    app.include_router(portal_account_routes.router)
    app.include_router(portal_recovery.router)
    register_portal_resolver()
# The patient's own demographics. Unconditional, like the intake form's
# clinician read and for the same reason: it sits behind a patient principal
# that only the portal can produce, so with no front door registered it
# answers 401 by itself. It is not a module — a portal with no modules at
# all still lets someone check the address on their chart.
app.include_router(patient_profile.router)
app.include_router(patient_email_consent.router)


@app.get("/api/health", dependencies=[Depends(truly_public)])
def health_check(response: Response) -> dict[str, object]:
    """Health check endpoint.

    Returns server status, deployed git SHA, and minimum required
    client versions. Verifies DB connectivity: when the database cannot be
    reached, or no pooled connection frees up in time, it answers 503
    ``{"status": "unavailable"}``. A new instance's first connections can
    take a while to come up, and a platform health probe reading 503 keeps
    traffic away until they do. Deploy smoke tests still see a 5xx for a
    broken binding.
    """
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
    except (OperationalError, PoolTimeoutError) as exc:
        logger.warning("Health check: database unavailable (%s)", type(exc).__name__)
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unavailable"}
    return {
        "status": "healthy",
        "server_version": get_server_version(),
        "git_sha": os.getenv("GIT_SHA", "unknown"),
        "min_client_versions": get_min_versions(),
    }
