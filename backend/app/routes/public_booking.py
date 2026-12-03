# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Public booking endpoints — the unauthenticated surface behind booking links.

Mounted only when ``PUBLIC_BOOKING_ENABLED`` is on (see
docs/design/public-booking.md). Every endpoint resolves a slug through
:func:`get_public_booking_context`, which rate-limits by IP, enters the
owning practice's tenant schema, and arms RLS as the link's owner — so
the repositories behave exactly as if the owner were making the calls.

The surface is deliberately narrow: a link's display card, free slots
for one date, and a booking POST. Nothing readable comes back out — no
patient data, no existing appointments, no internal ids.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..repositories.booking_link import BookingLinkRepository
    from ..repositories.coverage import PatientCoverageRepository, PayerRepository
    from ..repositories.external_calendar_event import ExternalCalendarEventRepository
    from ..repositories.google_calendar_token import GoogleCalendarTokenRepository
    from ..repositories.patient import PatientRepository
    from ..repositories.user import UserRepository
    from ..scheduling_engine.models.appointment import Appointment
    from ..scheduling_engine.models.appointment_type import AppointmentType
    from ..scheduling_engine.models.busy import BusyTimeSource
    from ..scheduling_engine.models.conflict import TimeSlot
    from ..scheduling_engine.repositories.appointment import AppointmentRepository
    from ..scheduling_engine.repositories.appointment_type import AppointmentTypeRepository
    from ..scheduling_engine.repositories.availability_rule import AvailabilityRuleRepository

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Query, Request, status
from sqlalchemy.exc import IntegrityError

from ..api_errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from ..auth.route_access import AccessLevel, resolve_access_level
from ..auth.route_security import truly_public
from ..claims.eligibility import EligibilityAutoCheck, get_eligibility_auto_check
from ..db import arm_current_user_id, get_db_session, set_tenant_schema
from ..models import Patient, User
from ..models.audit import ACTOR_TYPE_ANONYMOUS, AuditAction
from ..models.booking_link import (
    BookingLink,
    ConfirmPublicBookingRequest,
    CreatePublicBookingRequest,
    PublicBookingCancellation,
    PublicBookingConfirmation,
    PublicBookingLinkResponse,
    PublicManagedBooking,
    PublicSlotOffer,
)
from ..models.enums import PracticeEdition
from ..models.scheduling import FreeSlotsResponse, TimeSlotResponse
from ..portal.booking_hosts import booking_page_origin
from ..rate_limit import (
    get_client_ip,
    require_public_booking_rate_limit,
    require_public_booking_write_rate_limit,
)
from ..repositories import (
    get_appointment_repository,
    get_availability_rule_repository,
    get_booking_link_repository,
    get_external_calendar_event_repository,
    get_google_calendar_token_repository,
    get_patient_coverage_repository,
    get_patient_repository,
    get_payer_repository,
    get_user_repository,
)
from ..repositories import get_appointment_type_repository as _appt_type_repo_factory
from ..scheduling_engine.exceptions import AppointmentConflictError, InvalidAppointmentError
from ..scheduling_engine.models.appointment import AppointmentStatus
from ..scheduling_engine.services.availability import AvailabilityEngine
from ..scheduling_engine.services.booking_link_gate import assess_link
from ..scheduling_engine.services.scheduling import SchedulingService
from ..scheduling_engine.services.scheduling_policy import current_policy_or_defaults
from ..services import AuditService, get_audit_service
from ..services.busy_time import CalendarBusySource
from ..services.captcha import CaptchaVerifier, get_captcha_verifier
from ..services.client_video_link_notice import (
    ClientVideoLinkNotifier,
    get_client_video_link_notifier,
)
from ..services.coverage_intake import record_intake_coverage
from ..services.email_sender import EmailSender, OutboundEmail, get_email_sender
from ..services.google_calendar_service import (
    GoogleCalendarService,
    google_consent_surface,
)
from ..services.slot_link_booking import SlotTakenError, book_slot_link, is_slot_gone, slot_window
from ..settings import get_settings
from ..utcnow import utc_now
from .scheduling import (
    ClientBookingRoom,
    MeetLinkFollowUp,
    _push_cancellation_to_google,
    _release_meeting,
    build_meeting_registry,
)

logger = logging.getLogger(__name__)

# truly_public: anonymous internet traffic is the point of a booking link —
# the surface is narrowed by design (display card, free slots, one POST) and
# every request is IP-rate-limited before the slug even resolves.
router = APIRouter(
    tags=["public-booking"],
    dependencies=[Depends(truly_public), Depends(require_public_booking_rate_limit)],
)

# How far ahead a public booker may look and book.
MAX_ADVANCE_DAYS = 60

# How long a hold from a require-confirmation link keeps its slot before the
# expiry sweep releases it. A constant, not a setting — see
# docs/design/public-booking.md.
HOLD_TTL_MINUTES = 15

_LINK_NOT_FOUND = "This booking link does not exist or is no longer available."


@dataclass
class PublicBookingContext:
    """A resolved booking link with its owner and type, tenant-armed and ready.

    ``appointment_type`` is the type the link books, already checked as
    bookable by a new client: everything a booking needs from it (length,
    the name the appointment is booked under) is read from here, never from
    the link.
    """

    link: BookingLink
    owner: User
    appointment_type: AppointmentType
    accepts_insurance: bool


@dataclass
class CoverageRepos:
    """The two repositories intake insurance lands in, carried as one, plus
    the post-save hook that queues an eligibility check on the new row."""

    payers: PayerRepository
    coverage: PatientCoverageRepository
    auto_check: EligibilityAutoCheck


def get_public_coverage_repos(
    payers: PayerRepository = Depends(get_payer_repository),
    coverage: PatientCoverageRepository = Depends(get_patient_coverage_repository),
    auto_check: EligibilityAutoCheck = Depends(get_eligibility_auto_check),
) -> CoverageRepos:
    return CoverageRepos(payers=payers, coverage=coverage, auto_check=auto_check)


def _record_intake_coverage(
    request: CreatePublicBookingRequest,
    patient: Patient,
    ctx: PublicBookingContext,
    repos: CoverageRepos,
    http_request: Request,
    audit: AuditService,
) -> None:
    """Put the insurance the booker typed on file for the chart just created.

    Optional on the form, so a booking without it creates nothing here. The
    audit row names the coverage and payer rows by id only — the member id
    and subscriber details are protected health information and stay off
    every log and audit payload.
    """
    # A practice that takes no insurance never asked for it, so none lands
    # on the chart even if a stale page or a hand-made request sends some.
    if request.insurance is None or not ctx.accepts_insurance:
        return
    coverage = record_intake_coverage(patient.id, request.insurance, repos.payers, repos.coverage)
    audit.log_patient_action(
        AuditAction.PATIENT_COVERAGE_CREATED,
        ctx.owner,
        http_request,
        patient,
        changes={
            "source": "public_booking",
            "coverage_id": coverage.id,
            "payer_id": coverage.payer_id,
        },
        actor_type=ACTOR_TYPE_ANONYMOUS,
    )
    # Check the plan before the first session: queued, so a slow payer never
    # holds the booking page. The link's owner is the clinician of record.
    repos.auto_check(coverage.id, ctx.owner.id, "intake")


def _carry_coverage_to_existing_chart(
    placeholder_id: str, existing_id: str, repos: CoverageRepos
) -> None:
    """Move a placeholder's intake coverage onto the chart it merged into.

    The existing chart's own coverage, if it has one, is never touched: the
    placeholder's row is deactivated instead, and what the client typed
    stays readable on it for a person to reconcile.
    """
    typed = repos.coverage.get_active(placeholder_id)
    if typed is None:
        return
    if repos.coverage.get_active(existing_id) is None:
        repos.coverage.update(typed.model_copy(update={"patient_id": existing_id}))
    else:
        repos.coverage.update(typed.model_copy(update={"active": False}))


def get_public_appointment_type_repository() -> AppointmentTypeRepository:
    """The appointment types of whichever practice the request has entered.

    Resolved before ``get_public_booking_context`` selects the tenant schema,
    but it holds the same request session that selection scopes, so the
    lookup it performs afterwards lands in the right practice. A single
    override point for tests, like every other public dependency.
    """
    return _appt_type_repo_factory()


def get_public_policy_loader() -> Callable[[], dict[str, object]]:
    """A loader for the practice scheduling policy, called AFTER tenant entry.

    Returned as a callable rather than a value on purpose: as a dependency
    this would run before ``get_public_booking_context`` has pointed the
    session at the link's practice, and read the wrong practice's policy.
    """
    return current_policy_or_defaults


def get_public_booking_context(
    slug: str,
    link_repo: BookingLinkRepository = Depends(get_booking_link_repository),
    user_repo: UserRepository = Depends(get_user_repository),
    type_repo: AppointmentTypeRepository = Depends(get_public_appointment_type_repository),
    load_policy: Callable[[], dict[str, object]] = Depends(get_public_policy_loader),
) -> PublicBookingContext:
    """Resolve a slug and enter its practice context.

    Missing, inactive, and misconfigured links are an identical 404 —
    the public surface offers no oracle for "exists but off". So is a
    link whose type or practice does not let a new client book it: the
    owner is told why in their own settings; a stranger is told nothing.
    After this dependency runs, the request session is scoped to the
    owning practice's schema with RLS armed as the link's owner.
    """
    link = link_repo.get_by_slug(slug)
    if link is None or not link.is_active:
        raise NotFoundError(_LINK_NOT_FOUND)

    try:
        session = get_db_session()
    except RuntimeError:
        # In-memory mode (unit tests, DB-less dev) has no request session
        # to scope; multi-tenancy and RLS only exist on the Postgres path.
        session = None
    if session is not None:
        # ``booking_links`` is platform-scoped — a public slug has to resolve
        # before any tenant schema can be selected — so the link carries the
        # schema it belongs to. A link without one resolves to no practice and
        # 404s rather than falling back to the template, which is the only
        # fail-closed answer for an unauthenticated caller.
        if link.practice_schema is None:
            raise NotFoundError(_LINK_NOT_FOUND)
        # Before entering the schema, not after: a practice that is not
        # ready may have no schema at all, and the first query in one would
        # fail with "relation does not exist" rather than answer 404.
        if link.practice_is_active is False:
            raise NotFoundError(_LINK_NOT_FOUND)
        set_tenant_schema(session, link.practice_schema)
        arm_current_user_id(session, link.user_id)

    owner = user_repo.get(link.user_id)
    if owner is None:
        raise NotFoundError(_LINK_NOT_FOUND)
    if owner.status == "disabled" or link.practice_is_active is False:
        raise NotFoundError(_LINK_NOT_FOUND)

    # The practice and its type get the last word, and both are read only
    # now that the session is inside the link's practice. Every reason a
    # link is closed collapses to the same 404 a missing slug gets.
    appointment_type = type_repo.get(link.appointment_type_id, link.user_id)
    if appointment_type is None or not assess_link(appointment_type, load_policy()).bookable:
        raise NotFoundError(_LINK_NOT_FOUND)
    return PublicBookingContext(
        link=link,
        owner=owner,
        appointment_type=appointment_type,
        accepts_insurance=user_repo.get_preferences(link.user_id).accepts_insurance(),
    )


def get_public_gcal_service(
    token_repo: GoogleCalendarTokenRepository = Depends(get_google_calendar_token_repository),
    appt_repo: AppointmentRepository = Depends(get_appointment_repository),
) -> GoogleCalendarService:
    return GoogleCalendarService.from_surface(
        google_consent_surface(get_settings()),
        token_repo=token_repo,
        appointment_repo=appt_repo,
    )


def get_public_client_booking_room(
    background: BackgroundTasks,
    ctx: PublicBookingContext = Depends(get_public_booking_context),
    gcal_service: GoogleCalendarService = Depends(get_public_gcal_service),
    user_repo: UserRepository = Depends(get_user_repository),
    patient_repo: PatientRepository = Depends(get_patient_repository),
    notifier: ClientVideoLinkNotifier = Depends(get_client_video_link_notifier),
) -> ClientBookingRoom:
    """The video room and calendar push for a client's booking, in the link's practice.

    Nothing here reads the database when built: the registry asks for the
    owner's calendar and Zoom connections only when a room is being made,
    by which time the session is inside the link's practice. The late Meet
    read opens its own session on the link's practice, since a public request
    has no tenant context to borrow one from. Once the room is made the
    client is sent its link (see :mod:`app.services.client_video_link_notice`).
    """
    return ClientBookingRoom(
        registry=build_meeting_registry(),
        user_repo=user_repo,
        patient_repo=patient_repo,
        gcal_service=gcal_service,
        background=background,
        follow_up=MeetLinkFollowUp(ctx.link.practice_schema),
        notifier=notifier,
        practice_id=ctx.link.practice_id,
    )


def get_public_busy_source(
    gcal_service: GoogleCalendarService = Depends(get_public_gcal_service),
    events: ExternalCalendarEventRepository = Depends(get_external_calendar_event_repository),
) -> BusyTimeSource:
    """Busy time on the link owner's calendar, so a page never offers it."""
    return CalendarBusySource(calendar=gcal_service, outside_sessions=events)


def get_public_availability_engine(
    rule_repo: AvailabilityRuleRepository = Depends(get_availability_rule_repository),
    appt_repo: AppointmentRepository = Depends(get_appointment_repository),
    busy_source: BusyTimeSource = Depends(get_public_busy_source),
) -> AvailabilityEngine:
    return AvailabilityEngine(rule_repo, appt_repo, busy_source)


def get_public_scheduling_service(
    appt_repo: AppointmentRepository = Depends(get_appointment_repository),
) -> SchedulingService:
    return SchedulingService(appt_repo)


def get_public_appointment_repository(
    appt_repo: AppointmentRepository = Depends(get_appointment_repository),
) -> AppointmentRepository:
    """The raw repository, for the one lookup the service layer doesn't wrap.

    A thin passthrough so this — like every other public dependency — is a
    single override point for tests, rather than reaching for the module-
    level ``get_appointment_repository`` directly.
    """
    return appt_repo


def sweep_expired_holds(
    http_request: Request,
    ctx: PublicBookingContext = Depends(get_public_booking_context),
    scheduling: SchedulingService = Depends(get_public_scheduling_service),
    patient_repo: PatientRepository = Depends(get_patient_repository),
    audit: AuditService = Depends(get_audit_service),
) -> None:
    """Release lapsed holds' slots the next time anyone looks at this link.

    A route dependency, not a cron: there is no reliable moment to sweep a
    hold except when somebody next touches the link it belongs to, and that
    is exactly when its slot matters. Expiring a request without a
    confirmation token is ``expire_pending_appointments``'s own contract
    (some other surface's request, not a hold) — its patient is a real
    chart and must never be swept.
    """
    for appt in scheduling.expire_pending_appointments(ctx.link.user_id):
        if appt.confirmation_token_hash is None:
            continue
        patient = patient_repo.get(appt.patient_id, ctx.link.user_id)
        if patient is not None and patient.status == "pending":
            patient_repo.delete(patient.id, ctx.link.user_id)
            audit.log_patient_action(
                AuditAction.PATIENT_DELETED,
                ctx.owner,
                http_request,
                patient,
                changes={"source": "public_booking_hold_expired"},
                actor_type=ACTOR_TYPE_ANONYMOUS,
            )


_BOOKING_CLOSED = (
    "This practice isn't accepting online bookings right now. Please contact them directly."
)
_CONFIRMATION_INVALID = "This confirmation link is not valid."
_SLOT_TAKEN = "That time was taken while you were confirming. Please pick another slot."
_SLOT_NO_LONGER_AVAILABLE = "That time is no longer available. Please pick another slot."
_CAPTCHA_FAILED = "Verification failed. Please refresh and try again."
_MANAGE_LINK_INVALID = "This link is not valid or has expired."
_SLOT_LINK_TAKEN = "This time has been taken."
_SLOT_LINK_OTHER_TIME = "This link books one time only."


def require_captcha(
    http_request: Request,
    verifier: CaptchaVerifier = Depends(get_captcha_verifier),
    x_captcha_token: str | None = Header(None, alias="X-Captcha-Token"),
) -> None:
    """Refuse the booking write unless the CAPTCHA token verifies.

    A no-op under the default ``NoneCaptchaVerifier``. A missing token is
    refused identically to an invalid one — the message never reveals
    which. Runs after the write rate limit, so a bot burning verify calls
    burns its per-IP write budget too.
    """
    if not verifier.verify(x_captcha_token, get_client_ip(http_request)):
        raise ForbiddenError(_CAPTCHA_FAILED)


def _require_owner_may_accept_bookings(owner: User) -> None:
    """Refuse the booking write when the owner's practice may not write.

    The public surface has no request identity, so the standard
    ``require_active_subscription`` gate — which resolves the *caller* —
    cannot apply here. Resolve the link's owner instead: a practice
    wound down to read-only or no access keeps its card and slots
    readable (matching how read-intent routes behave everywhere else),
    but stops accumulating new charts and appointments through a link
    it can no longer service.

    The refusal names no billing state: to a booker this is
    indistinguishable from any other reason a link stops taking
    bookings.
    """
    settings = get_settings()
    if not settings.is_saas:
        return

    try:
        # SaaS-overlay-only module; the same late import
        # require_active_subscription does, and the same hook
        # signature: ``_fetch_subscription(email, settings, *, user_id)``.
        from ..routes.subscription import (  # type: ignore[import-not-found]
            _fetch_subscription,
        )
    except ImportError:
        # A build with no subscription registry at all, configured for a
        # hosted edition (a self-host that set PABLO_EDITION, and the OSS
        # test harness). There is no subscription to read, so there is
        # nothing to enforce — and 500-ing every booking would be a worse
        # answer than letting a deployment that does not bill anyone book.
        return

    sub = _fetch_subscription(owner.email, settings, user_id=owner.id)
    if not sub:
        # No subscription record — might be mid-provisioning; let through,
        # matching require_active_subscription.
        return
    if resolve_access_level(sub) is not AccessLevel.FULL:
        raise ForbiddenError(_BOOKING_CLOSED)


def _parse_booking_date(value: str) -> date:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as e:
        raise BadRequestError("date must be YYYY-MM-DD") from e
    today = utc_now().date()
    if parsed < today or parsed > today + timedelta(days=MAX_ADVANCE_DAYS):
        raise BadRequestError(f"date must be within the next {MAX_ADVANCE_DAYS} days")
    return parsed


def _public_slots(slots: list[TimeSlot]) -> list[TimeSlot]:
    """Slots a booking link may show or accept.

    A soft max-per-day cap surfaces the day's remaining slots flagged
    ``over_cap`` so an in-app view can offer them deliberately. Nobody
    reviews this unauthenticated path, so it must never hand out that
    flexibility on its own — every slot list read here is filtered.
    """
    return [s for s in slots if not s.over_cap]


@router.get("/api/public/booking-links/{slug}", response_model=PublicBookingLinkResponse)
def get_public_booking_link(
    ctx: PublicBookingContext = Depends(get_public_booking_context),
    verifier: CaptchaVerifier = Depends(get_captcha_verifier),
) -> PublicBookingLinkResponse:
    """The link's public display card — everything a visitor may see."""
    return PublicBookingLinkResponse(
        slug=ctx.link.slug,
        host_name=ctx.link.host_name,
        title=ctx.link.title,
        description=ctx.link.description,
        duration_minutes=ctx.appointment_type.duration_minutes,
        captcha_site_key=verifier.site_key,
        slot=_slot_offer(ctx.link) if ctx.link.is_single_slot else None,
        accepts_insurance=ctx.accepts_insurance,
    )


def _iso_z(value: datetime) -> str:
    """An instant rendered the way the availability engine renders slots."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slot_offer(link: BookingLink) -> PublicSlotOffer:
    """The one time a single-slot link books, as a visitor may see it.

    ``taken`` reads the link alone — used, or past. A time the clinician has
    since filled some other way still reads as open here; the booking POST
    runs the collision check and is the answer that counts.
    """
    start, end = slot_window(link)
    return PublicSlotOffer(
        start=_iso_z(start), end=_iso_z(end), taken=is_slot_gone(link, utc_now())
    )


@router.get(
    "/api/public/booking-links/{slug}/slots",
    response_model=FreeSlotsResponse,
    dependencies=[Depends(sweep_expired_holds)],
)
def get_public_free_slots(
    date_param: str = Query(..., alias="date", description="Date (YYYY-MM-DD)"),
    ctx: PublicBookingContext = Depends(get_public_booking_context),
    engine: AvailabilityEngine = Depends(get_public_availability_engine),
) -> FreeSlotsResponse:
    """Free slots for one date, at the link's fixed duration.

    Times are the practice's local wall-clock, matching the engine's
    convention (the ``Z`` suffix is cosmetic — see the design doc).
    """
    parsed = _parse_booking_date(date_param)
    if ctx.link.is_single_slot:
        # A single-slot link never shows the diary: its one time, on its own
        # day, while it is still there, and nothing else.
        offer = _slot_offer(ctx.link)
        own = [] if offer.taken or offer.start[:10] != parsed.isoformat() else [offer]
        return FreeSlotsResponse(
            date=parsed.isoformat(),
            duration_minutes=ctx.appointment_type.duration_minutes,
            slots=[TimeSlotResponse(start=s.start, end=s.end) for s in own],
            total=len(own),
            configured=True,
        )
    result = engine.get_free_slots(
        ctx.link.user_id,
        parsed.isoformat(),
        ctx.appointment_type.duration_minutes,
        appointment_type_id=ctx.appointment_type.id,
    )
    slots = _public_slots(result.slots)
    return FreeSlotsResponse(
        date=parsed.isoformat(),
        duration_minutes=ctx.appointment_type.duration_minutes,
        slots=[TimeSlotResponse(start=s.start, end=s.end) for s in slots],
        total=len(slots),
        configured=result.configured,
    )


def _booking_provenance(ctx: PublicBookingContext) -> dict[str, str]:
    """Where a public booking came from, for the audit row.

    The actor has no identifier of its own, so this and the request's IP are
    the whole answer to "who did this". Ids and the slug only — never the
    booker's name or email, which are PHI the audit trail must not carry.
    """
    return {
        "source": "public_booking",
        "booking_link_id": ctx.link.id,
        "booking_link_slug": ctx.link.slug,
    }


def _is_personal_edition(link: BookingLink) -> bool:
    """Whether this link's practice has declared itself non-clinical.

    ``None`` — a single-schema deployment, or any value that isn't the
    declared 'personal' string — means therapist semantics. The safe
    default is the clinical one.
    """
    return link.practice_edition == PracticeEdition.PERSONAL.value


def _patient_for_instant_booking(
    request: CreatePublicBookingRequest,
    ctx: PublicBookingContext,
    patient_repo: PatientRepository,
    repos: CoverageRepos,
    http_request: Request,
    audit: AuditService,
) -> Patient:
    """Resolve the patient record for a link that books without a hold.

    An unverified email must never attach a booking to an existing
    chart: a fresh email gets a real, active record; a matched email
    gets a quarantined placeholder of its own, and the confirmed
    appointment books against that placeholder rather than the chart
    it matched. A personal-edition practice, which has declared it
    holds no clinical charts, is the one place a match may attach —
    byte-for-byte the original reuse-by-email behavior.
    """
    existing = patient_repo.find_by_email(str(request.email), ctx.link.user_id)
    if existing is not None and _is_personal_edition(ctx.link):
        return existing

    now = utc_now()
    if existing is None:
        patient = patient_repo.create(
            Patient(
                id=str(uuid.uuid4()),
                first_name=request.first_name.strip(),
                last_name=request.last_name.strip(),
                email=str(request.email),
                origin="public_booking",
                created_at=now,
                updated_at=now,
            ),
            ctx.link.user_id,
        )
        audit.log_patient_action(
            AuditAction.PATIENT_CREATED,
            ctx.owner,
            http_request,
            patient,
            changes=_booking_provenance(ctx),
            actor_type=ACTOR_TYPE_ANONYMOUS,
        )
        _record_intake_coverage(request, patient, ctx, repos, http_request, audit)
        return patient

    patient = patient_repo.create(
        Patient(
            id=str(uuid.uuid4()),
            first_name=request.first_name.strip(),
            last_name=request.last_name.strip(),
            email=str(request.email),
            status="pending",
            origin="public_booking",
            created_at=now,
            updated_at=now,
        ),
        ctx.link.user_id,
    )
    audit.log_patient_action(
        AuditAction.PATIENT_CREATED,
        ctx.owner,
        http_request,
        patient,
        changes={
            "source": "public_booking",
            "status": "pending",
            "reason": "unverified_email_matched_chart",
        },
        actor_type=ACTOR_TYPE_ANONYMOUS,
    )
    _record_intake_coverage(request, patient, ctx, repos, http_request, audit)
    return patient


def _link_page_url(ctx: PublicBookingContext, path: str = "") -> str:
    """A page of this link's, on the practice's own host when it serves them."""
    return f"{booking_page_origin(ctx.link.practice_id)}/book/{ctx.link.slug}{path}"


def _manage_url(ctx: PublicBookingContext, token: str) -> str:
    """The booker's own capability link to view or cancel this booking.

    It is the confirmation token folded into a URL, not a second secret —
    see docs/design/public-booking.md. A capability, not an id, so handing
    it back on every response that carries a token is not a disclosure.
    """
    return _link_page_url(ctx, f"/manage?token={token}")


def _confirmation_email(
    ctx: PublicBookingContext, to: str, slot: TimeSlot, token: str
) -> OutboundEmail:
    confirm_url = _link_page_url(ctx, f"/confirm?token={token}")
    return OutboundEmail(
        to=to,
        subject=f"Confirm your {ctx.link.title} with {ctx.link.host_name}",
        kind="booking_confirmation",
        text=(
            f"{ctx.link.host_name} is holding {ctx.link.title} for you on "
            f"{slot.start[:10]} at {slot.start[11:16]}, "
            f"{ctx.appointment_type.duration_minutes} minutes.\n\n"
            f"Confirm this booking: {confirm_url}\n\n"
            f"This hold expires in {HOLD_TTL_MINUTES} minutes."
        ),
    )


def _place_hold(
    request: CreatePublicBookingRequest,
    ctx: PublicBookingContext,
    slot: TimeSlot,
    note_lines: list[str],
    patient_repo: PatientRepository,
    repos: CoverageRepos,
    scheduling: SchedulingService,
    sender: EmailSender,
    http_request: Request,
    audit: AuditService,
) -> PublicBookingConfirmation:
    """Place a slot-holding appointment and mail a confirmation link.

    Always creates a fresh, quarantined patient record — never reused by
    email, unlike the instant path. Verified attach happens on confirm;
    this record is a placeholder until then.
    """
    now = utc_now()
    patient = patient_repo.create(
        Patient(
            id=str(uuid.uuid4()),
            first_name=request.first_name.strip(),
            last_name=request.last_name.strip(),
            email=str(request.email),
            status="pending",
            origin="public_booking",
            created_at=now,
            updated_at=now,
        ),
        ctx.link.user_id,
    )
    audit.log_patient_action(
        AuditAction.PATIENT_CREATED,
        ctx.owner,
        http_request,
        patient,
        changes={"source": "public_booking", "status": "pending"},
        actor_type=ACTOR_TYPE_ANONYMOUS,
    )
    _record_intake_coverage(request, patient, ctx, repos, http_request, audit)

    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()

    try:
        appt = scheduling.create_appointment(
            ctx.link.user_id,
            data={
                "patient_id": patient.id,
                "title": ctx.link.title,
                "start_at": slot.start,
                "end_at": slot.end,
                "duration_minutes": ctx.appointment_type.duration_minutes,
                "session_type": ctx.appointment_type.name,
                "appointment_type_id": ctx.appointment_type.id,
                "place_of_service": ctx.appointment_type.last_place_of_service,
                "notes": "\n".join(note_lines),
                "status": "pending",
                "pending_expires_at": now + timedelta(minutes=HOLD_TTL_MINUTES),
                "confirmation_token_hash": token_hash,
            },
        )
    except InvalidAppointmentError as e:
        raise BadRequestError(str(e)) from e
    except (AppointmentConflictError, IntegrityError) as e:
        raise ConflictError(_SLOT_NO_LONGER_AVAILABLE) from e

    audit.log_appointment_action(
        AuditAction.APPOINTMENT_CREATED,
        ctx.owner,
        http_request,
        appt.id,
        patient_id=patient.id,
        changes={"source": "public_booking", "status": "pending"},
        actor_type=ACTOR_TYPE_ANONYMOUS,
    )

    message = _confirmation_email(ctx, str(request.email), slot, token)
    try:
        sender.send(message)
    except Exception as e:
        logger.warning("booking confirmation send failed: kind=%s", message.kind)
        scheduling.cancel_appointment(appt.id, ctx.link.user_id)
        patient_repo.delete(patient.id, ctx.link.user_id)
        raise ForbiddenError(_BOOKING_CLOSED) from e

    return PublicBookingConfirmation(
        host_name=ctx.link.host_name,
        title=ctx.link.title,
        start_at=slot.start,
        end_at=slot.end,
        duration_minutes=ctx.appointment_type.duration_minutes,
        status="pending_confirmation",
        manage_url=_manage_url(ctx, token),
    )


def _note_lines(request: CreatePublicBookingRequest, ctx: PublicBookingContext) -> list[str]:
    lines = [f"Booked via booking link /{ctx.link.slug}."]
    if request.note:
        lines.append(f"Note from client: {request.note.strip()}")
    return lines


@dataclass
class SingleSlotDeps:
    """What a single-slot booking writes through, carried as one."""

    link_repo: BookingLinkRepository
    scheduling: SchedulingService
    patient_repo: PatientRepository
    coverage: CoverageRepos
    room: ClientBookingRoom
    load_policy: Callable[[], dict[str, object]]


def _book_single_slot(
    request: CreatePublicBookingRequest,
    ctx: PublicBookingContext,
    deps: SingleSlotDeps,
    http_request: Request,
    audit: AuditService,
) -> PublicBookingConfirmation:
    """Book a single-slot link's one time, once (see ``services/slot_link_booking``).

    The requested start must be the link's own; anything else is refused
    rather than quietly booked at the link's time. A second visitor, a time
    that has passed, and a time the diary filled some other way all get the
    same "taken" answer.

    Nothing is sent from here — no confirmation email, no hold. The patient
    record follows the instant path's chart rule: a fresh email gets a new
    record, and an email matching an existing chart gets a quarantined
    placeholder, never the chart itself. Under the practice's ``request`` mode
    the clinician confirms the booking in-app, as with any self-booking.
    """
    start, end = slot_window(ctx.link)
    try:
        requested = datetime.fromisoformat(request.start_at.replace("Z", "+00:00"))
    except ValueError as e:
        raise BadRequestError(_SLOT_LINK_OTHER_TIME) from e
    if requested.tzinfo is None or requested != start:
        raise BadRequestError(_SLOT_LINK_OTHER_TIME)

    def patient_for_booking() -> str:
        return _patient_for_instant_booking(
            request, ctx, deps.patient_repo, deps.coverage, http_request, audit
        ).id

    try:
        appt = book_slot_link(
            ctx.link,
            link_repo=deps.link_repo,
            scheduling=deps.scheduling,
            appointment_type=ctx.appointment_type,
            policy=deps.load_policy(),
            patient_for_booking=patient_for_booking,
            notes="\n".join(_note_lines(request, ctx)),
            now=utc_now(),
        )
    except SlotTakenError as e:
        raise ConflictError(_SLOT_LINK_TAKEN, code="SLOT_TAKEN") from e
    except InvalidAppointmentError as e:
        raise BadRequestError(str(e)) from e

    audit.log_appointment_action(
        AuditAction.APPOINTMENT_CREATED,
        ctx.owner,
        http_request,
        appt.id,
        patient_id=appt.patient_id,
        changes={**_booking_provenance(ctx), "status": appt.status, "single_slot": True},
        actor_type=ACTOR_TYPE_ANONYMOUS,
    )
    confirmed = appt.status == AppointmentStatus.CONFIRMED
    if confirmed:
        deps.room.settle(deps.scheduling, ctx.owner, appt)

    return PublicBookingConfirmation(
        host_name=ctx.link.host_name,
        title=ctx.link.title,
        start_at=_iso_z(start),
        end_at=_iso_z(end),
        duration_minutes=appt.duration_minutes,
        status="confirmed" if confirmed else "requested",
    )


@router.post(
    "/api/public/booking-links/{slug}/bookings",
    response_model=PublicBookingConfirmation,
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(require_public_booking_write_rate_limit),
        Depends(require_captcha),
        Depends(sweep_expired_holds),
    ],
)
def create_public_booking(
    request: CreatePublicBookingRequest,
    http_request: Request,
    ctx: PublicBookingContext = Depends(get_public_booking_context),
    engine: AvailabilityEngine = Depends(get_public_availability_engine),
    scheduling: SchedulingService = Depends(get_public_scheduling_service),
    patient_repo: PatientRepository = Depends(get_patient_repository),
    repos: CoverageRepos = Depends(get_public_coverage_repos),
    room: ClientBookingRoom = Depends(get_public_client_booking_room),
    sender: EmailSender = Depends(get_email_sender),
    audit: AuditService = Depends(get_audit_service),
    link_repo: BookingLinkRepository = Depends(get_booking_link_repository),
    load_policy: Callable[[], dict[str, object]] = Depends(get_public_policy_loader),
) -> PublicBookingConfirmation:
    """Book a free slot.

    A link that requires email confirmation gets a slot-holding
    appointment and a confirmation email instead of an instant booking —
    see ``_place_hold``. The requested start must exactly match a
    currently-free slot — the client is never trusted about availability.
    A single-slot link books its own slot and nothing else — see
    ``_book_single_slot``.
    """
    _require_owner_may_accept_bookings(ctx.owner)

    if ctx.link.is_single_slot:
        return _book_single_slot(
            request,
            ctx,
            SingleSlotDeps(
                link_repo=link_repo,
                scheduling=scheduling,
                patient_repo=patient_repo,
                coverage=repos,
                room=room,
                load_policy=load_policy,
            ),
            http_request,
            audit,
        )

    if ctx.link.require_email_confirmation and not sender.can_deliver:
        logger.warning("booking refused, cannot deliver confirmation: slug=%s", ctx.link.slug)
        raise ForbiddenError(_BOOKING_CLOSED)

    date_str = request.start_at[:10]
    _parse_booking_date(date_str)

    result = engine.get_free_slots(
        ctx.link.user_id,
        date_str,
        ctx.appointment_type.duration_minutes,
        appointment_type_id=ctx.appointment_type.id,
    )
    slot = next((s for s in _public_slots(result.slots) if s.start == request.start_at), None)
    if slot is None:
        raise ConflictError(_SLOT_NO_LONGER_AVAILABLE)

    note_lines = _note_lines(request, ctx)

    if ctx.link.require_email_confirmation:
        return _place_hold(
            request,
            ctx,
            slot,
            note_lines,
            patient_repo,
            repos,
            scheduling,
            sender,
            http_request,
            audit,
        )

    patient = _patient_for_instant_booking(request, ctx, patient_repo, repos, http_request, audit)

    try:
        appt = scheduling.create_appointment(
            ctx.link.user_id,
            data={
                "patient_id": patient.id,
                "title": ctx.link.title,
                "start_at": slot.start,
                "end_at": slot.end,
                "duration_minutes": ctx.appointment_type.duration_minutes,
                "session_type": ctx.appointment_type.name,
                "appointment_type_id": ctx.appointment_type.id,
                "place_of_service": ctx.appointment_type.last_place_of_service,
                "notes": "\n".join(note_lines),
            },
        )
    except InvalidAppointmentError as e:
        raise BadRequestError(str(e)) from e
    except (AppointmentConflictError, IntegrityError) as e:
        # The check above and this insert are two separate statements — a
        # second booking for the same slot can slip in between them. The
        # no-overlap constraints are the backstop, and the repository raises
        # their violation as the same conflict the check does; this is where
        # either surfaces as the same "slot taken" response.
        raise ConflictError(_SLOT_NO_LONGER_AVAILABLE) from e
    audit.log_appointment_action(
        AuditAction.APPOINTMENT_CREATED,
        ctx.owner,
        http_request,
        appt.id,
        patient_id=patient.id,
        changes=_booking_provenance(ctx),
        actor_type=ACTOR_TYPE_ANONYMOUS,
    )

    # Called for its side effects only — the room, and google_event_id on the
    # appointment. The confirmation below is built from the link and the
    # booked slot, so the copy it returns has nothing to add here.
    room.settle(scheduling, ctx.owner, appt)

    return PublicBookingConfirmation(
        host_name=ctx.link.host_name,
        title=ctx.link.title,
        start_at=slot.start,
        end_at=slot.end,
        duration_minutes=ctx.appointment_type.duration_minutes,
        status="confirmed",
    )


def _slot_start_iso(appt: Appointment) -> str:
    """Render an appointment's start the way the availability engine does.

    Free slots come back as UTC ``...Z`` strings truncated to the second;
    comparing against those has to render the stored instant the same way
    rather than relying on ``isoformat`` matching by accident.
    """
    return appt.start_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _confirmation_from_appointment(
    ctx: PublicBookingContext, appt: Appointment, token: str
) -> PublicBookingConfirmation:
    return PublicBookingConfirmation(
        host_name=ctx.link.host_name,
        title=ctx.link.title,
        start_at=_slot_start_iso(appt),
        end_at=appt.end_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        duration_minutes=ctx.appointment_type.duration_minutes,
        status="confirmed",
        manage_url=_manage_url(ctx, token),
    )


def _release_the_loser(
    appt: Appointment,
    ctx: PublicBookingContext,
    scheduling: SchedulingService,
    patient_repo: PatientRepository,
    http_request: Request,
    audit: AuditService,
) -> None:
    """The slot went to someone else while this hold sat pending or lapsed.

    Cancels this hold and soft-deletes its placeholder explicitly rather
    than relying on the request rolling back — the winner's write already
    committed, so this cleanup has to be its own, separately-committed
    step for the two paths to agree on a single non-cancelled appointment.
    """
    scheduling.cancel_appointment(appt.id, ctx.link.user_id)
    placeholder = patient_repo.get(appt.patient_id, ctx.link.user_id)
    if placeholder is not None and placeholder.status == "pending":
        patient_repo.delete(placeholder.id, ctx.link.user_id)
        audit.log_patient_action(
            AuditAction.PATIENT_DELETED,
            ctx.owner,
            http_request,
            placeholder,
            changes={"source": "public_booking_hold_lost_race"},
            actor_type=ACTOR_TYPE_ANONYMOUS,
        )
    audit.log_appointment_action(
        AuditAction.APPOINTMENT_UPDATED,
        ctx.owner,
        http_request,
        appt.id,
        patient_id=appt.patient_id,
        changes={"source": "public_booking", "status": "cancelled_slot_taken"},
        actor_type=ACTOR_TYPE_ANONYMOUS,
    )


def _promote_pending_patient(
    appt: Appointment,
    ctx: PublicBookingContext,
    patient_repo: PatientRepository,
    repos: CoverageRepos,
    scheduling: SchedulingService,
    http_request: Request,
    audit: AuditService,
) -> Appointment:
    """Turn a confirmed hold's quarantined placeholder into a real chart.

    A verified email that matches an existing chart re-points the
    appointment at it and drops the placeholder — the existing chart's own
    fields are never touched. Otherwise the placeholder itself graduates
    to an active patient, keeping its ``public_booking`` origin as
    provenance rather than quarantine. Returns the appointment, re-pointed
    if it was re-pointed — callers must use the returned value rather than
    their own copy, since the object identity backing it isn't guaranteed
    to be shared with the write this makes.
    """
    placeholder = patient_repo.get(appt.patient_id, ctx.link.user_id)
    if placeholder is None or placeholder.status != "pending":
        return appt  # already promoted (e.g. the idempotent second confirm)

    existing = patient_repo.find_by_email(str(placeholder.email), ctx.link.user_id)
    if existing is not None:
        appt = scheduling.update_appointment(appt.id, ctx.link.user_id, patient_id=existing.id)
        _carry_coverage_to_existing_chart(placeholder.id, existing.id, repos)
        patient_repo.delete(placeholder.id, ctx.link.user_id)
        audit.log_appointment_action(
            AuditAction.APPOINTMENT_UPDATED,
            ctx.owner,
            http_request,
            appt.id,
            patient_id=existing.id,
            changes={"source": "public_booking", "attached": "verified_email"},
            actor_type=ACTOR_TYPE_ANONYMOUS,
        )
        audit.log_patient_action(
            AuditAction.PATIENT_DELETED,
            ctx.owner,
            http_request,
            placeholder,
            changes={"source": "public_booking_placeholder_merged"},
            actor_type=ACTOR_TYPE_ANONYMOUS,
        )
        return appt

    placeholder.status = "active"
    patient_repo.update(placeholder)
    audit.log_patient_action(
        AuditAction.PATIENT_UPDATED,
        ctx.owner,
        http_request,
        placeholder,
        changes={"source": "public_booking", "status": "active"},
        actor_type=ACTOR_TYPE_ANONYMOUS,
    )
    return appt


@router.post(
    "/api/public/booking-links/{slug}/confirm",
    response_model=PublicBookingConfirmation,
    dependencies=[Depends(sweep_expired_holds)],
)
def confirm_public_booking(
    request: ConfirmPublicBookingRequest,
    http_request: Request,
    ctx: PublicBookingContext = Depends(get_public_booking_context),
    engine: AvailabilityEngine = Depends(get_public_availability_engine),
    scheduling: SchedulingService = Depends(get_public_scheduling_service),
    appt_repo: AppointmentRepository = Depends(get_public_appointment_repository),
    patient_repo: PatientRepository = Depends(get_patient_repository),
    repos: CoverageRepos = Depends(get_public_coverage_repos),
    room: ClientBookingRoom = Depends(get_public_client_booking_room),
    audit: AuditService = Depends(get_audit_service),
) -> PublicBookingConfirmation:
    """Finish a hold: confirm it, or revive it if it already lapsed.

    POST, not GET — a GET link is exactly what mail scanners and link
    previewers fetch, and either would consume a one-time token before the
    booker ever clicks it. One message covers a token that never existed,
    belongs to another link, or was killed by a clinician cancelling the
    hold in-app: none of those should be distinguishable from each other.
    """
    _require_owner_may_accept_bookings(ctx.owner)

    token_hash = hashlib.sha256(request.token.encode()).hexdigest()
    appt = appt_repo.get_by_confirmation_token_hash(ctx.link.user_id, token_hash)
    if appt is None:
        raise NotFoundError(_CONFIRMATION_INVALID)

    if appt.status == AppointmentStatus.CONFIRMED:
        # Idempotent: a second click or a double form submit does nothing.
        return _confirmation_from_appointment(ctx, appt, request.token)

    if appt.status == AppointmentStatus.PENDING:
        try:
            appt = scheduling.confirm_appointment(appt.id, ctx.link.user_id)
        except AppointmentConflictError:
            _release_the_loser(appt, ctx, scheduling, patient_repo, http_request, audit)
            raise ConflictError(_SLOT_TAKEN) from None
    elif appt.status == AppointmentStatus.CANCELLED:
        # Found by its hash, which only a lapsed hold still carries — a
        # clinician-cancelled hold has its hash cleared and would never
        # have matched the lookup above.
        result = engine.get_free_slots(
            ctx.link.user_id,
            appt.start_at.date().isoformat(),
            ctx.appointment_type.duration_minutes,
            appointment_type_id=ctx.appointment_type.id,
        )
        still_free = any(s.start == _slot_start_iso(appt) for s in _public_slots(result.slots))
        restored = patient_repo.restore(appt.patient_id, ctx.link.user_id) if still_free else None
        if not still_free or restored is None:
            raise ConflictError(_SLOT_TAKEN)
        try:
            appt = scheduling.finalize_lapsed_hold(appt.id, ctx.link.user_id)
        except AppointmentConflictError:
            raise ConflictError(_SLOT_TAKEN) from None
    else:
        raise NotFoundError(_CONFIRMATION_INVALID)

    appt = _promote_pending_patient(appt, ctx, patient_repo, repos, scheduling, http_request, audit)
    # The room is made only now: a hold that lapses unconfirmed never had one
    # to give back.
    appt = room.settle(scheduling, ctx.owner, appt)

    audit.log_appointment_action(
        AuditAction.APPOINTMENT_UPDATED,
        ctx.owner,
        http_request,
        appt.id,
        patient_id=appt.patient_id,
        changes={"source": "public_booking", "status": "confirmed"},
        actor_type=ACTOR_TYPE_ANONYMOUS,
    )

    return _confirmation_from_appointment(ctx, appt, request.token)


def _redeem_manage_token(
    request: ConfirmPublicBookingRequest,
    ctx: PublicBookingContext,
    appt_repo: AppointmentRepository,
) -> Appointment:
    """Resolve a manage-link token to the appointment it still controls.

    Refuses with the identical message for a token that never existed,
    belongs to another link, was already cancelled, or has aged past its
    own start time — the same no-oracle posture as ``confirm_public_booking``.
    """
    token_hash = hashlib.sha256(request.token.encode()).hexdigest()
    appt = appt_repo.get_by_confirmation_token_hash(ctx.link.user_id, token_hash)
    if appt is None or appt.status == AppointmentStatus.CANCELLED or appt.start_at <= utc_now():
        raise NotFoundError(_MANAGE_LINK_INVALID)
    return appt


@router.post(
    "/api/public/booking-links/{slug}/manage",
    response_model=PublicManagedBooking,
    dependencies=[Depends(sweep_expired_holds)],
)
def get_managed_booking(
    request: ConfirmPublicBookingRequest,
    http_request: Request,
    ctx: PublicBookingContext = Depends(get_public_booking_context),
    appt_repo: AppointmentRepository = Depends(get_public_appointment_repository),
    audit: AuditService = Depends(get_audit_service),
) -> PublicManagedBooking:
    """What a booker sees when they follow their own manage link."""
    appt = _redeem_manage_token(request, ctx, appt_repo)
    audit.log_appointment_action(
        AuditAction.APPOINTMENT_VIEWED,
        ctx.owner,
        http_request,
        appt.id,
        patient_id=appt.patient_id,
        changes={"source": "public_booking"},
        actor_type=ACTOR_TYPE_ANONYMOUS,
    )
    return PublicManagedBooking(
        title=ctx.link.title,
        host_name=ctx.link.host_name,
        start_at=_slot_start_iso(appt),
        end_at=appt.end_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        duration_minutes=ctx.appointment_type.duration_minutes,
        status=appt.status,
    )


def _cancellation_notice_email(
    ctx: PublicBookingContext, to: str, appt: Appointment
) -> OutboundEmail:
    book_again_url = _link_page_url(ctx)
    start_iso = _slot_start_iso(appt)
    return OutboundEmail(
        to=to,
        subject=f"Your {ctx.link.title} with {ctx.link.host_name} is cancelled",
        kind="booking_cancelled",
        text=(
            f"Your {ctx.link.title} with {ctx.link.host_name} on "
            f"{start_iso[:10]} at {start_iso[11:16]} has been cancelled.\n\n"
            f"Book again: {book_again_url}"
        ),
    )


def _send_cancellation_notice(
    sender: EmailSender, ctx: PublicBookingContext, to: str, appt: Appointment
) -> None:
    """Best-effort notice, run from a background task after the cancel commits.

    Never raises back into the task runner — a failed send here must not
    look like a failed cancellation. Only ``kind`` is logged; the address
    is PHI-adjacent (guardrail #5).
    """
    message = _cancellation_notice_email(ctx, to, appt)
    try:
        sender.send(message)
    except Exception:
        logger.warning("booking cancellation notice send failed: kind=%s", message.kind)


@router.post(
    "/api/public/booking-links/{slug}/manage/cancel",
    response_model=PublicBookingCancellation,
    dependencies=[
        Depends(require_public_booking_write_rate_limit),
        Depends(sweep_expired_holds),
    ],
)
def cancel_managed_booking(
    request: ConfirmPublicBookingRequest,
    http_request: Request,
    background_tasks: BackgroundTasks,
    ctx: PublicBookingContext = Depends(get_public_booking_context),
    appt_repo: AppointmentRepository = Depends(get_public_appointment_repository),
    scheduling: SchedulingService = Depends(get_public_scheduling_service),
    gcal_service: GoogleCalendarService = Depends(get_public_gcal_service),
    patient_repo: PatientRepository = Depends(get_patient_repository),
    sender: EmailSender = Depends(get_email_sender),
    audit: AuditService = Depends(get_audit_service),
) -> PublicBookingCancellation:
    """Cancel a booking from its own manage link — the booker-side DELETE.

    Same engine call, Google push and audit action as the clinician's
    in-app cancel; ``cancel_appointment`` clears the confirmation hash
    along with it, so the token that reached this endpoint stops working
    the moment this returns. The notice email is best-effort and never
    blocks or fails the cancellation itself.

    A video booking's room is released at the vendor first, as the in-app
    cancel does: a Zoom meeting outlives the calendar event, so without this
    a room made for the client would stay open after they cancelled. Meet's
    conference goes with the event. The registry reads nothing until a
    provider is asked, by which time the session is in the link's practice
    (see :func:`get_public_client_booking_room`), and the release never
    fails the cancellation.
    """
    appt = _redeem_manage_token(request, ctx, appt_repo)

    appt = scheduling.cancel_appointment(appt.id, ctx.link.user_id)
    _release_meeting(build_meeting_registry(), ctx.owner, appt)
    _push_cancellation_to_google(gcal_service, ctx.owner, appt)
    audit.log_appointment_action(
        AuditAction.APPOINTMENT_CANCELLED,
        ctx.owner,
        http_request,
        appt.id,
        patient_id=appt.patient_id,
        changes={"source": "public_booking"},
        actor_type=ACTOR_TYPE_ANONYMOUS,
    )

    patient = patient_repo.get(appt.patient_id, ctx.link.user_id)
    if patient is not None and patient.email:
        background_tasks.add_task(_send_cancellation_notice, sender, ctx, patient.email, appt)

    return PublicBookingCancellation(cancelled=True)
