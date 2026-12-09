# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A patient booking their own appointment.

The write half of the patient calendar. ``patient_appointments.py`` lets a
patient see what they already have; this lets them add to it, within whatever
the practice has said it allows.

**Two sessions per request, each with exactly one principal.** This is the
whole design, and getting it wrong is the failure mode this module exists to
avoid:

* The **patient-armed** session — the one ``get_patient_context`` set up —
  reads the patient's own rows and writes their audit entries. It sees only
  this patient.
* A separate **clinician-armed** session, armed as the client's own primary
  clinician, does everything that must see that clinician's WHOLE diary:
  computing free slots, and the conflict check inside a booking. A slot is
  free precisely because nobody else holds it, so that computation has to
  read every appointment the clinician has, whoever the client.

Arming both GUCs on one session would be the shortcut, and it is the bug. Under
the patient GUC alone the conflict check sees only the caller's own
appointments — so every hour another patient holds looks free, the engine
offers it, and two people are booked into the same slot. The review of the
patient principal found six defects of exactly that one class.

**Nothing the clinician-armed session reads reaches the response.** It exists to
answer "is this time taken", and the answer that travels is a time, never the
appointment that made it unavailable. :class:`PatientSlotResponse` carries
three fields for that reason.

**Every change reaches the clinician's calendar.** A booking the practice
takes outright, a move and a cancellation each go to the clinician's connected
Google Calendar the same way an in-app change does, over the clinician-armed
session, after the change has committed. A pending request is not pushed here:
it goes when the clinician confirms it in-app. The push is best-effort, so a
calendar that fails never fails the client's change (:func:`_push_to_calendar`).

**Dark by default.** Every route here refuses unless the practice has turned
self-booking on. A practice that has not thought about patient booking has not
thereby agreed to it, so the default is off — and the refusal is a 403 rather
than an empty list, because "you may not" and "there is nothing free" are
different answers and a patient should be able to tell them apart.
"""

from __future__ import annotations

import contextlib
import logging
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select

from ..auth.patient_context import AuthStrength, PatientContext, get_patient_context
from ..auth.route_access import subscription_exempt
from ..db import (
    arm_current_user_id,
    create_standalone_session,
    get_db_session,
    release_db_connection,
    request_principal_restored,
    set_tenant_schema,
)
from ..models.audit import AuditAction, ResourceType
from ..models.patient_facing import PatientAppointmentResponse
from ..models.scheduling import (
    PatientBookableTypeResponse,
    PatientBookingOptionsResponse,
    PatientBookingRequest,
    PatientCancelRequest,
    PatientRescheduleRequest,
    PatientSlotListResponse,
    PatientSlotResponse,
)
from ..portal.clinicians import primary_clinician_id
from ..repositories.postgres.appointment import PostgresAppointmentRepository
from ..repositories.postgres.appointment_type import PostgresAppointmentTypeRepository
from ..repositories.postgres.audit import PostgresAuditRepository
from ..repositories.postgres.availability_rule import PostgresAvailabilityRuleRepository
from ..repositories.postgres.external_calendar_event import (
    PostgresExternalCalendarEventRepository,
)
from ..repositories.postgres.google_calendar_token import PostgresGoogleCalendarTokenRepository
from ..repositories.postgres.patient import PostgresPatientRepository
from ..repositories.postgres.user import PostgresUserRepository
from ..scheduling_engine.exceptions import (
    AppointmentConflictError,
    AppointmentNotFoundError,
    InvalidAppointmentError,
    RuleViolationError,
)
from ..scheduling_engine.models.appointment import (
    AppointmentStatus,
    CancellationActor,
    ChangeRecord,
)
from ..scheduling_engine.services.availability import AvailabilityEngine
from ..scheduling_engine.services.booking_window import booking_window
from ..scheduling_engine.services.open_slots import open_slot_for
from ..scheduling_engine.services.open_slots import publish as publish_open_slot
from ..scheduling_engine.services.scheduling import SchedulingService
from ..scheduling_engine.services.scheduling_policy import (
    DEFAULTS as POLICY_DEFAULTS,
)
from ..scheduling_engine.services.scheduling_policy import load_policy, may_self_book
from ..services.audit_service import AuditService, get_audit_service
from ..services.busy_time import CalendarBusySource
from ..services.client_video_link_notice import (
    ClientVideoLinkNotifier,
    get_client_video_link_notifier,
)
from ..services.google_calendar_service import GoogleCalendarService, google_consent_surface
from ..services.telehealth import LinkTrail, log_missing_link
from ..settings import get_settings
from .scheduling import _push_cancellation_to_google, _sync_appointment_to_google

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from datetime import tzinfo

    from sqlalchemy.orm import Session

    from ..repositories.row import Row
    from ..scheduling_engine.models.appointment import Appointment
    from ..scheduling_engine.models.appointment_type import AppointmentType
    from ..scheduling_engine.services.booking_window import BookingWindow
    from ..scheduling_engine.services.open_slots import OpenSlot

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/patient/booking", tags=["patient-booking"])

CurrentPatient = Annotated[PatientContext, Depends(get_patient_context)]

#: What a patient may be told. Deliberately coarse: they learn that they may
#: not book and why in the practice's own terms, never anything about the diary
#: that made a particular time unavailable.
_SELF_BOOKING_OFF = "This practice does not offer online booking."
_TYPE_NOT_BOOKABLE = "That kind of appointment cannot be booked online."
_TOO_SOON = "That time is sooner than this practice accepts online bookings."
_TOO_FAR = "That date is further ahead than this practice takes bookings."
_SLOT_TAKEN = "That time is no longer available."
_NO_CLINICIAN = "This account is not set up for online booking yet."
_NO_SUCH_APPOINTMENT = "No such appointment."
_ALREADY_SETTLED = "That appointment can no longer be changed online."
#: Shown when a change falls inside the notice period and the caller has not
#: confirmed it knows. Not a refusal in substance — the same request carrying
#: the acknowledgement succeeds — but it MUST read as a warning a patient can
#: act on, because it is the only thing standing between them and a fee they
#: were never told about.
_LATE_CHANGE_NEEDS_ACK = (
    "This is inside the practice's notice period, so its cancellation policy "
    "may apply. Confirm to go ahead."
)

#: Fallback when an appointment type carries no length of its own.
_DEFAULT_DURATION_MINUTES = 50


def _refuse(message: str, code: str, http_status: int) -> HTTPException:
    return HTTPException(
        status_code=http_status,
        detail={"error": {"code": code, "message": message, "details": {}}},
    )


def _as_utc(value: datetime) -> datetime:
    """A timezone-aware UTC instant; a naive value off the wire is read as UTC, not a 500."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _slot_instant(iso: str) -> datetime:
    """One end of a ``TimeSlot``, which the engine hands back as an ISO string ending ``Z``."""
    return _as_utc(datetime.fromisoformat(iso.replace("Z", "+00:00")))


@contextlib.contextmanager
def _clinician_armed(
    patient: PatientContext, choose: Callable[[Session, str], str | None]
) -> Iterator[tuple[Session, str, str] | None]:
    """A second session, armed as the clinician *choose* names on it, or ``None``.

    Separate from the request's patient-armed session on purpose — see the
    module docstring. Yields ``(session, clinician_user_id, practice_id)``.

    The request's own connection is released first. These routes do all their
    work on this session, and it stays open across the calendar push and the
    client's video-link send, which are both network calls. Opened while the
    request still held a connection, it would come from the small pool kept
    for short lookups (``app.db.get_nested_engine``), and two bookings at once
    could each hold one of those connections while waiting for another.
    Released first, it comes from the main pool, like any unit of work.
    """
    from ..db.platform_models import PracticeRow

    release_db_connection()
    # Arming this session also sets the request's ContextVars. Put them back
    # on the way out, so the request session (released above, so its next
    # transaction re-arms) comes back as the patient only.
    with request_principal_restored():
        session = create_standalone_session()
        try:
            schema = patient.practice_schema
            set_tenant_schema(session, schema)
            clinician = choose(session, schema)
            if clinician is None:
                yield None
                return
            practice_id = session.execute(
                select(PracticeRow.id).where(PracticeRow.schema_name == schema)
            ).scalar_one()
            arm_current_user_id(session, clinician)
            yield session, clinician, practice_id
        finally:
            session.close()


def _primary_clinician_armed(
    patient: PatientContext,
) -> contextlib.AbstractContextManager[tuple[Session, str, str] | None]:
    """Armed as the client's live primary clinician; ``None`` when there is none.

    The owner is not a stand-in. :func:`app.portal.clinicians.primary_clinician_id`
    asks one clinician at a time, because a patient cannot read ``patient_clinicians``.
    """
    return _clinician_armed(
        patient, lambda session, schema: primary_clinician_id(session, schema, patient.patient_id)
    )


@contextlib.contextmanager
def clinician_session(patient: PatientContext) -> Iterator[tuple[Session, str, str]]:
    """:func:`_primary_clinician_armed`, refusing 409 ``NO_CLINICIAN`` when there is none."""
    with _primary_clinician_armed(patient) as armed:
        if armed is None:
            raise _refuse(_NO_CLINICIAN, "NO_CLINICIAN", status.HTTP_409_CONFLICT)
        yield armed


@contextlib.contextmanager
def booked_clinician_session(
    patient: PatientContext, appointment_id: str
) -> Iterator[tuple[Session, str, str]]:
    """Armed as the clinician whose diary holds the client's appointment, else 404.

    Not the primary: a booking made with the owner before portal booking followed
    the primary, or with a covering clinician, is still the client's to change.
    """
    clinician = PostgresAppointmentRepository(get_db_session()).clinician_for_patient_principal(
        appointment_id, patient.patient_id
    )
    with _clinician_armed(patient, lambda _session, _schema: clinician) as armed:
        if armed is None:
            raise _refuse(_NO_SUCH_APPOINTMENT, "NOT_FOUND", status.HTTP_404_NOT_FOUND)
        yield armed


def _clinician_engine(session: Session) -> AvailabilityEngine:
    """The availability engine over the clinician-armed session, busy time included.

    Busy time on the clinician's calendar, and sessions there nobody has
    sorted yet, are left out of what a patient is offered — and, through the
    offered-slot check, out of what they can book or move to.
    """
    appointments = PostgresAppointmentRepository(session)
    busy = CalendarBusySource(
        calendar=GoogleCalendarService.from_surface(
            google_consent_surface(get_settings()),
            token_repo=PostgresGoogleCalendarTokenRepository(session),
            appointment_repo=appointments,
        ),
        outside_sessions=PostgresExternalCalendarEventRepository(session),
    )
    return AvailabilityEngine(PostgresAvailabilityRuleRepository(session), appointments, busy)


def _clinician_timezone(session: Session, clinician: str) -> tzinfo:
    """The clinician's own timezone, the frame their working hours and dates are in.

    Falls back to UTC on an unresolvable preference, as ``routes.scheduling``
    does. The raw preference stays out of logs: it is caller-controlled.
    """
    try:
        raw = PostgresUserRepository(session).get_preferences(clinician).timezone
        return ZoneInfo(raw)
    except (ZoneInfoNotFoundError, ValueError, AttributeError):
        logger.warning(
            "patient booking: unresolvable timezone for clinician %s, using UTC", clinician
        )
        return UTC


def _require_stepped_up(patient: PatientContext) -> None:
    """Refuse a single-factor principal on a route that changes the diary.

    An invite link that reached the wrong inbox is one factor in a stranger's
    hands. Reading is not gated this way: the blast radius of a read is one
    person's own schedule.
    """
    if patient.auth_strength is not AuthStrength.STEPPED_UP:
        raise _refuse(
            "Confirm it is you before changing an appointment.",
            "STEP_UP_REQUIRED",
            status.HTTP_403_FORBIDDEN,
        )


def _require_self_booking(policy: Row) -> None:
    """Refuse unless the practice lets an existing patient self-book.

    Keyed on ``self_book_existing``: everyone reaching these routes is an
    authenticated patient of this practice, so they are by definition not the
    ``self_book_new`` case, which governs a stranger booking a first
    appointment through a public surface.
    """
    if not may_self_book(policy, is_new_patient=False):
        raise _refuse(_SELF_BOOKING_OFF, "SELF_BOOKING_DISABLED", status.HTTP_403_FORBIDDEN)


def _bookable_type(
    session: Session, clinician: str, session_type: str, *, refusal_status: int = 403
) -> AppointmentType:
    """The named appointment type, if the practice marked it self-bookable.

    An allow-list, not a deny-list. A type nobody opted in is not bookable, so
    a practice that turns the master switch on without choosing types has
    opened nothing — which is the safe direction. The alternative makes every
    appointment type patient-bookable the moment the switch flips, including
    ones that exist for internal bookkeeping.
    """
    for candidate in PostgresAppointmentTypeRepository(session).list_by_user(clinician):
        if candidate.name == session_type and candidate.self_bookable:
            return candidate
    raise _refuse(_TYPE_NOT_BOOKABLE, "TYPE_NOT_BOOKABLE", refusal_status)


def _own_appointment(
    service: SchedulingService, clinician: str, patient: PatientContext, appointment_id: str
) -> Appointment:
    """One appointment, only if it belongs to the calling patient.

    This is the load-bearing check on both change routes, and the reason they
    cannot simply hand the path id to the service. ``get_appointment`` and
    ``cancel_appointment`` are keyed on the CLINICIAN's user id, which on the
    clinician-armed session is satisfied by every appointment in the diary. Pass
    the id through unchecked and a patient can cancel or move a stranger's
    Tuesday by guessing a uuid — the same "two principals on one transaction"
    shape the slot computation has, arriving through the write path instead.

    A patient's own row and a row belonging to somebody else are both answered
    with 404. Distinguishing them would turn this route into an oracle for
    which appointment ids exist in the practice, which is worth more to an
    attacker than the row itself.
    """
    try:
        appointment = service.get_appointment(appointment_id, clinician)
    except AppointmentNotFoundError as exc:
        raise _refuse(_NO_SUCH_APPOINTMENT, "NOT_FOUND", status.HTTP_404_NOT_FOUND) from exc
    if str(appointment.patient_id) != str(patient.patient_id):
        raise _refuse(_NO_SUCH_APPOINTMENT, "NOT_FOUND", status.HTTP_404_NOT_FOUND)
    return appointment


def _require_changeable(appointment: Appointment) -> None:
    """Refuse an appointment that has already been settled one way or another.

    Only a PENDING request or a CONFIRMED booking is still a future
    arrangement a patient can change. Cancelling an already-cancelled row is a
    no-op worth refusing rather than reporting as success, and a COMPLETED or
    NO_SHOW row is a clinical record of something that already happened —
    letting a patient rewrite its time would edit history, not a schedule.
    """
    if appointment.status not in {AppointmentStatus.PENDING, AppointmentStatus.CONFIRMED}:
        raise _refuse(_ALREADY_SETTLED, "NOT_CHANGEABLE", status.HTTP_409_CONFLICT)


def _inside_cutoff(appointment: Appointment, *, cutoff_hours: int, now: datetime) -> bool:
    """Whether less notice is being given than the practice asks for.

    For cancelling this decides a FEE, not permission — see
    :func:`cancel_appointment`. An appointment already in the past is inside
    every non-negative cutoff, so "cancelling last Tuesday" is covered without
    a separate check.
    """
    return _as_utc(appointment.start_at) - now < timedelta(hours=cutoff_hours)


def _late_change(
    appointment: Appointment, *, cutoff_hours: int, now: datetime, acknowledged: bool
) -> bool:
    """Whether this change is late, refusing it if nobody has said they know.

    The notice period never withholds permission — a patient who cannot attend
    must always be able to say so, because the alternative is a no-show, which
    costs the practice the slot AND the warning. What it does is cost money,
    and being charged for something nobody mentioned is its own harm.

    So a late change without an acknowledgement is refused ONCE, with a message
    written to be shown to the patient; the identical request carrying
    ``acknowledge_late_change`` then succeeds. Two calls, not a wall.

    Making the flag REQUIRED rather than merely recorded is the whole point. A
    boolean a client may optionally send records what the client claimed. A
    boolean the API demands cannot be reached without the client having been
    handed the warning to display, which is what turns it into evidence.
    """
    if not _inside_cutoff(appointment, cutoff_hours=cutoff_hours, now=now):
        return False
    if not acknowledged:
        raise _refuse(
            _LATE_CHANGE_NEEDS_ACK, "LATE_CHANGE_NOT_ACKNOWLEDGED", status.HTTP_409_CONFLICT
        )
    return True


def _require_inside_window(window: BookingWindow, start_at: datetime) -> None:
    """Refuse a time outside the booking window (:mod:`booking_window`).

    Shared by booking and rescheduling rather than written twice. Moving an
    appointment is placing a booking at the new time, so it answers to the same
    two limits; a reschedule route that skipped them would be a way to reach
    tomorrow morning through the back door of an appointment booked properly
    last month.
    """
    refusal = window.refusal(start_at)
    if refusal == "too_soon":
        raise _refuse(_TOO_SOON, "INSIDE_NOTICE_WINDOW", status.HTTP_409_CONFLICT)
    if refusal == "too_far":
        raise _refuse(_TOO_FAR, "OUTSIDE_HORIZON", status.HTTP_409_CONFLICT)


def _require_offered_slot(
    engine: AvailabilityEngine,
    clinician: str,
    start_at: datetime,
    duration_minutes: int,
    *,
    tz: tzinfo,
    appointment_type_id: str | None,
) -> None:
    """Refuse a start the engine would not have offered.

    ``public_booking`` states the rule this implements: the client is never
    trusted about availability. A patient's request carries an arbitrary
    instant, and without this the only thing between it and the diary is a raw
    overlap test — so 03:00 on a blocked holiday books cleanly, because nothing
    else is there.

    Checked against the same computation ``GET /slots`` runs, in the clinician's
    own timezone, so the two endpoints cannot disagree about what is bookable.
    That symmetry is the point: an endpoint that offers a time it would then
    refuse, or refuses one it offered, is worse than either being wrong
    consistently.

    Soft rules still permit the booking — that is what soft means — but they
    reach the engine now, which is what makes ``over_cap`` and the warning list
    meaningful rather than dead.

    Checked for the type actually being booked, so a rule scoped to that type
    — a cap on how many of them run in a day, a window another type has
    claimed — reaches this guard exactly as it reaches the listing.
    """
    date_str = start_at.astimezone(tz).date().isoformat()
    free = engine.get_free_slots(
        clinician, date_str, duration_minutes, tz=tz, appointment_type_id=appointment_type_id
    )
    if not any(_slot_instant(slot.start) == start_at for slot in free.slots):
        raise _refuse(_SLOT_TAKEN, "SLOT_TAKEN", status.HTTP_409_CONFLICT)


def _to_patient_view(appointment: Appointment) -> PatientAppointmentResponse:
    """Project an appointment down to what its patient may see.

    These routes write the diary, so they hold the whole row: the scheduling
    engine needs the columns a read-only route would never select. The
    narrowing therefore happens on the way out rather than at the read, through
    the same projector the list route's repository projects into — one place to
    change, and no way for the two surfaces to disagree about what a patient
    may see of an appointment they just booked.
    """
    return PatientAppointmentResponse.from_appointment(appointment)


def _practice_phone(schema: str) -> str | None:
    """The published phone number of the practice in *schema*, if it has one.

    ``platform.practices`` carries no row policies, so this is reachable
    without arming anything.
    """
    from ..db.platform_models import PracticeRow

    release_db_connection()
    session = create_standalone_session()
    try:
        return session.execute(
            select(PracticeRow.phone).where(PracticeRow.schema_name == schema)
        ).scalar_one_or_none()
    finally:
        session.close()


def _bookable_type_view(
    appointment_type: AppointmentType, window: BookingWindow
) -> PatientBookableTypeResponse:
    return PatientBookableTypeResponse(
        name=appointment_type.name,
        duration_minutes=appointment_type.duration_minutes,
        min_notice_hours=window.notice_hours,
        max_horizon_days=window.horizon_days,
    )


@router.get("/options", response_model=PatientBookingOptionsResponse)
def get_booking_options(
    patient: CurrentPatient,
    _: None = Depends(subscription_exempt),
) -> PatientBookingOptionsResponse:
    """What this practice lets a patient do with their own appointments.

    **Answers when self-booking is off, and that is the point.** Every other
    route here refuses with 403 unless the practice has opted in, which is
    right for a route that would act; it is wrong for the one a portal asks
    before it draws anything. A portal that had to learn the answer from a
    refusal would render a booking control and then withdraw it, or — worse —
    leave one on screen that does nothing and says nothing about why.

    **Single factor is enough, for the same reason
    ``/api/patient/capabilities`` is.** Nothing here is about the caller: two
    clients of the same clinician get the identical document. It names no
    appointment, carries no id and counts nothing, so there is no per-patient
    fact for a second factor to protect. The routes that change the diary keep
    their own step-up bar, and this document does not soften it.

    **The types offered are filtered exactly as :func:`_bookable_type` filters
    them.** Listing a type booking would then refuse is the same defect as
    offering a slot outside the window — the patient picks something, is told
    no, and has learned nothing they can act on. So the test is
    ``self_bookable`` and nothing else, in one place conceptually even though
    it is written twice.

    Not audited, and classified as such in ``check_route_audit.py``: the
    practice's own policy and published phone number are not the patient's
    record, and logging a read of them would put a row on a chart for
    something that disclosed nothing about the person.
    """
    phone = _practice_phone(patient.practice_schema)

    with _primary_clinician_armed(patient) as armed:
        if armed is None:
            # Nobody to book with. The acting routes refuse with NO_CLINICIAN,
            # but this one exists so the portal can render, and "this practice
            # does not take bookings online" is a true and complete answer.
            policy = deepcopy(POLICY_DEFAULTS)
            self_booking = False
            timezone = str(UTC)
            types = []
        else:
            session, clinician, _practice_id = armed
            policy = load_policy(session)
            self_booking = may_self_book(policy, is_new_patient=False)
            # The same frame ``list_bookable_slots`` computes openings in, so a
            # patient reads back the time the slot was offered for.
            timezone = str(_clinician_timezone(session, clinician))
            now = datetime.now(UTC)
            types = [
                _bookable_type_view(candidate, booking_window(policy, candidate, now=now))
                for candidate in PostgresAppointmentTypeRepository(session).list_by_user(clinician)
                if candidate.self_bookable
            ]

    return PatientBookingOptionsResponse(
        self_booking=self_booking,
        # Withheld when the practice does not take online bookings: a list of
        # types nobody may book is machinery the reader did not ask about.
        session_types=types if self_booking else [],
        min_notice_hours=int(policy["min_notice_hours"]),
        max_horizon_days=int(policy["max_horizon_days"]),
        cancel_cutoff_hours=int(policy["cancel_cutoff_hours"]),
        reschedule_cutoff_hours=int(policy["reschedule_cutoff_hours"]),
        practice_timezone=timezone,
        join_window_before_minutes=get_settings().telehealth_join_window_before_minutes,
        practice_phone=phone,
    )


@router.get("/slots", response_model=PatientSlotListResponse)
def list_bookable_slots(
    request: Request,
    patient: CurrentPatient,
    date: Annotated[str, Query(description="Local calendar date, YYYY-MM-DD.")],
    duration_minutes: Annotated[int | None, Query(ge=5, le=240)] = None,
    session_type: Annotated[str | None, Query(max_length=200)] = None,
    audit: AuditService = Depends(get_audit_service),
    _: None = Depends(subscription_exempt),
) -> PatientSlotListResponse:
    """Openings a patient could book on one date.

    Computed on the clinician-armed session, because a slot is only free relative
    to the whole diary, then narrowed to the booking window. Offering a slot the
    booking endpoint would refuse is worse than not offering it, so the same
    window is applied in both places. With ``session_type`` the listing is for
    that self-bookable type and its window; without it, the practice's.

    ``configured`` is not surfaced. The engine can tell "this clinician has set
    no hours" from "the hours leave nothing open today"; to a patient both mean
    nothing to book, and saying which would leak whether the practice has
    finished setting itself up.
    """
    with clinician_session(patient) as (session, clinician, _practice_id):
        policy = load_policy(session)
        _require_self_booking(policy)

        appointment_type = (
            _bookable_type(session, clinician, session_type, refusal_status=400)
            if session_type is not None
            else None
        )

        engine = _clinician_engine(session)
        tz = _clinician_timezone(session, clinician)
        free = engine.get_free_slots(
            clinician,
            date,
            duration_minutes,
            tz=tz,
            appointment_type_id=appointment_type.id if appointment_type else None,
        )

        window = booking_window(policy, appointment_type, now=datetime.now(UTC))
        offered = [
            PatientSlotResponse(
                start_at=start,
                end_at=end,
                duration_minutes=int((end - start).total_seconds() // 60),
            )
            for start, end in (
                (_slot_instant(slot.start), _slot_instant(slot.end)) for slot in free.slots
            )
            if window.admits(start)
        ]

    # Audited as a read of this patient's booking surface. No resource of
    # theirs is involved, so the date stands in for one — naming any of the
    # rows that shaped the answer would defeat the point of the route.
    audit.log_patient_principal_action(
        action=AuditAction.APPOINTMENT_VIEWED,
        request=request,
        patient_id=patient.patient_id,
        resource_type=ResourceType.APPOINTMENT,
        resource_id=f"slots:{date}",
    )
    return PatientSlotListResponse(data=offered, total=len(offered))


@router.post("", response_model=PatientAppointmentResponse, status_code=status.HTTP_201_CREATED)
def book_appointment(
    request: Request,
    payload: PatientBookingRequest,
    patient: CurrentPatient,
    audit: AuditService = Depends(get_audit_service),
    _: None = Depends(subscription_exempt),
    notifier: ClientVideoLinkNotifier = Depends(get_client_video_link_notifier),
) -> PatientAppointmentResponse:
    """Book one appointment for the calling patient.

    ``patient_id`` comes from the principal and nothing else. The request model
    has no field for it, so there is no id to smuggle and no comparison for
    anyone to forget.

    The conflict check runs on the clinician-armed session inside the same
    transaction as the insert. On the patient's session it would see only the
    caller's own appointments, so every hour another patient holds would look
    free and the booking would land on top of it.

    ``self_book_mode`` decides what the row starts as: ``request`` — the
    default — creates it PENDING with a hold that lapses, so the practice sees
    a request rather than a commitment; ``auto`` books it outright.
    """
    _require_stepped_up(patient)
    with clinician_session(patient) as (session, clinician, practice_id):
        policy = load_policy(session)
        _require_self_booking(policy)
        appointment_type = _bookable_type(session, clinician, payload.session_type)

        start_at = _as_utc(payload.start_at)
        _require_inside_window(
            booking_window(policy, appointment_type, now=datetime.now(UTC)), start_at
        )

        duration = (
            payload.duration_minutes
            or appointment_type.duration_minutes
            or _DEFAULT_DURATION_MINUTES
        )
        end_at = start_at + timedelta(minutes=duration)

        auto = policy.get("self_book_mode") == "auto"
        data: dict[str, str | int | datetime | None] = {
            "patient_id": patient.patient_id,
            "title": payload.session_type,
            "start_at": start_at,
            "end_at": end_at,
            "duration_minutes": duration,
            "session_type": payload.session_type,
            "appointment_type_id": appointment_type.id,
        }
        if not auto:
            # A held slot has to stop being held. The practice's own
            # pending_hold_hours decides when, capped at the appointment itself
            # — holding past the start time would be holding nothing.
            hold_hours = int(policy["pending_hold_hours"])
            data["status"] = "pending"
            data["pending_expires_at"] = min(
                datetime.now(UTC) + timedelta(hours=hold_hours), start_at
            )

        tz = _clinician_timezone(session, clinician)
        engine = _clinician_engine(session)

        # The client is never trusted about availability. Two independent
        # guards, because they fail differently:
        #
        # 1. The instant must be one the engine actually offered. Without this
        #    a patient can POST any time at all — the listing endpoint honours
        #    the rules, so the route LOOKS correct in any test that books a slot
        #    it was offered, which is exactly what every test here does.
        # 2. The service gets the engine, so it applies the rules itself. Built
        #    without one, ``_check_availability_rules`` short-circuits and the
        #    only check left is a raw overlap test — every rule type, at both
        #    enforcement levels, silently bypassed.
        #
        # Guard 2 is a backstop, and deliberately an unobservable one today:
        # deleting it leaves this suite green, because anything it would refuse
        # guard 1 has already refused. That is a fact about the pair, not a
        # missing test — the two gates are only redundant while the offered-slot
        # lattice stays a strict subset of what the rules permit, and it is the
        # cheap half of the pair to keep correct. Left in place because the day
        # guard 1 is relaxed for a duration or a slot-hint the lattice does not
        # model, guard 2 is the only thing between a patient's arbitrary instant
        # and the diary.
        _require_offered_slot(
            engine, clinician, start_at, duration, tz=tz, appointment_type_id=appointment_type.id
        )

        try:
            created = SchedulingService(
                PostgresAppointmentRepository(session), engine
            ).create_appointment(clinician, data=data, tz=tz)
        except AppointmentConflictError as exc:
            # Somebody took it between the slot listing and this request, or the
            # caller never looked. Either way the answer is the same, and it
            # says nothing about who holds it.
            raise _refuse(_SLOT_TAKEN, "SLOT_TAKEN", status.HTTP_409_CONFLICT) from exc
        except RuleViolationError as exc:
            # A hard rule refused it — blocked leave, a per-day cap, a buffer.
            # The patient is told the time is unavailable and nothing about
            # which rule: why a clinician's Tuesday is closed is not theirs.
            raise _refuse(_SLOT_TAKEN, "SLOT_TAKEN", status.HTTP_409_CONFLICT) from exc
        except InvalidAppointmentError as exc:
            raise _refuse(str(exc), "INVALID_BOOKING", status.HTTP_400_BAD_REQUEST) from exc

        session.commit()

        # Only a booking the practice has taken. A request is pushed when the
        # clinician confirms it in-app, by that route's own push.
        if created.status == AppointmentStatus.CONFIRMED:
            created = _push_to_calendar(session, clinician, created)
            created = _send_video_link(session, clinician, practice_id, created, notifier)

    audit.log_patient_principal_action(
        action=AuditAction.APPOINTMENT_CREATED,
        request=request,
        patient_id=patient.patient_id,
        resource_type=ResourceType.APPOINTMENT,
        resource_id=created.id,
    )
    return _to_patient_view(created)


@router.post("/{appointment_id}/reschedule", response_model=PatientAppointmentResponse)
def reschedule_appointment(
    request: Request,
    appointment_id: str,
    payload: PatientRescheduleRequest,
    patient: CurrentPatient,
    audit: AuditService = Depends(get_audit_service),
    _: None = Depends(subscription_exempt),
    notifier: ClientVideoLinkNotifier = Depends(get_client_video_link_notifier),
) -> PatientAppointmentResponse:
    """Move one of the calling patient's own appointments to a different time.

    A reschedule is a cancellation and a booking that must not be separable —
    a patient who gives up their Tuesday should not be able to discover that
    Thursday was gone all along and now they have neither. So the new time is
    vetted BEFORE anything is written, against the same notice window, horizon
    and offered-slot check a fresh booking answers to, and the row moves in one
    transaction or not at all.

    Both ends are gated, and they are different gates:

    * the OLD time answers to ``reschedule_cutoff_hours``, which — exactly as
      for cancelling — decides a FEE and not permission. Inside it the move
      still happens; it is recorded as late and needs the acknowledgement.
    * the NEW time answers to the full booking policy, because placing an
      appointment there is placing a booking there. That one really is a
      refusal: the practice does not take bookings at that hour from anybody.

    **A move leaves two appointments, and the response is the new one.** The
    original is cancelled and linked to its replacement, so the slot given up
    survives as a record — which is what a late-change fee is charged for — and
    a patient who moves the same appointment three times leaves three records
    rather than one row that remembers only the last move. The returned ``id``
    is therefore NOT the id in the path.

    The kind of appointment does not change. Only the time is in the request,
    so a short check-in cannot be converted into a long slot the practice never
    opened, and the existing duration travels to the new row.
    """
    _require_stepped_up(patient)
    now = datetime.now(UTC)
    with booked_clinician_session(patient, appointment_id) as (session, clinician, practice_id):
        policy = load_policy(session)
        _require_self_booking(policy)

        tz = _clinician_timezone(session, clinician)
        engine = _clinician_engine(session)
        service = SchedulingService(PostgresAppointmentRepository(session), engine)

        appointment = _own_appointment(service, clinician, patient, appointment_id)
        _require_changeable(appointment)
        late = _late_change(
            appointment,
            cutoff_hours=int(policy["reschedule_cutoff_hours"]),
            now=now,
            acknowledged=payload.acknowledge_late_change,
        )

        start_at = _as_utc(payload.start_at)
        if start_at == _as_utc(appointment.start_at):
            # Asking for the time it already has. Answering SLOT_TAKEN here
            # would be true and useless — the thing holding the slot is this
            # very appointment — and cancelling it to recreate it identically
            # would churn the record for nothing. The honest answer is the
            # unchanged row.
            return _to_patient_view(appointment)

        duration = appointment.duration_minutes or _DEFAULT_DURATION_MINUTES
        # A type deleted since the booking leaves the practice's window alone.
        booked_type = (
            PostgresAppointmentTypeRepository(session).get(
                appointment.appointment_type_id, clinician
            )
            if appointment.appointment_type_id
            else None
        )
        _require_inside_window(booking_window(policy, booked_type, now=now), start_at)

        # Same pair of guards the booking path uses, for the same reason: the
        # client is never trusted about availability, and a reschedule is a
        # booking. The overlap check excludes the original, so moving within
        # the diary does not collide with itself — but the RULE check does not
        # exclude it, so a practice running buffers can find an appointment's
        # own buffer blocking the slot next to it. That is existing engine
        # behaviour, shared with the clinician-side reschedule, and is not
        # worked around here.
        _require_offered_slot(
            engine,
            clinician,
            start_at,
            duration,
            tz=tz,
            appointment_type_id=appointment.appointment_type_id,
        )

        try:
            moved = service.reschedule_appointment(
                appointment_id,
                clinician,
                start_at=start_at,
                tz=tz,
                record=ChangeRecord(
                    by=CancellationActor.PATIENT,
                    by_id=patient.patient_id,
                    late=late,
                    acknowledged=payload.acknowledge_late_change if late else None,
                ),
            )
        except AppointmentConflictError as exc:
            raise _refuse(_SLOT_TAKEN, "SLOT_TAKEN", status.HTTP_409_CONFLICT) from exc
        except RuleViolationError as exc:
            raise _refuse(_SLOT_TAKEN, "SLOT_TAKEN", status.HTTP_409_CONFLICT) from exc
        except InvalidAppointmentError as exc:
            raise _refuse(str(exc), "INVALID_BOOKING", status.HTTP_400_BAD_REQUEST) from exc

        session.commit()

        # The move left two rows, so the calendar gets two changes: the old
        # time's event comes off and the new time goes on. The replacement
        # carries no event id of its own (the engine leaves the old one
        # behind on purpose), so the push creates its event fresh.
        _remove_from_calendar(session, clinician, appointment)
        if moved.status == AppointmentStatus.CONFIRMED:
            moved = _push_to_calendar(session, clinician, moved)
            moved = _send_video_link(session, clinician, practice_id, moved, notifier)

    audit.log_patient_principal_action(
        action=AuditAction.APPOINTMENT_UPDATED,
        request=request,
        patient_id=patient.patient_id,
        resource_type=ResourceType.APPOINTMENT,
        resource_id=moved.id,
    )
    return _to_patient_view(moved)


@router.post("/{appointment_id}/cancel", response_model=PatientAppointmentResponse)
def cancel_appointment(
    request: Request,
    appointment_id: str,
    patient: CurrentPatient,
    payload: PatientCancelRequest = PatientCancelRequest(),
    audit: AuditService = Depends(get_audit_service),
    _: None = Depends(subscription_exempt),
) -> PatientAppointmentResponse:
    """Cancel one of the calling patient's own appointments. Always allowed.

    POST rather than DELETE, because nothing is deleted. The row survives as a
    CANCELLED appointment: it is part of the record of the relationship, it is
    what a late-cancellation fee is applied to, and the slot it frees is freed
    by the status change alone — availability treats everything not cancelled
    as busy.

    **``cancel_cutoff_hours`` is a fee boundary, not a permission boundary.**
    It says how much notice a patient may give WITHOUT PENALTY; it does not say
    when they stop being allowed to tell the practice. Refusing a late
    cancellation does not prevent the cancellation — it converts it into a
    no-show, and the practice loses the slot, the warning, and any chance of
    filling it. So a patient inside the window is cancelled and marked
    ``late_cancellation``, and the response says so, rather than being turned
    away.

    Not gated on ``self_book_existing`` either, unlike the booking routes.
    That flag governs whether patients may put appointments INTO the diary;
    taking one back out is not the same permission, and a practice that books
    its own patients still wants to hear that one of them cannot come.

    Who cancelled is recorded alongside when. Without it a lapsed hold, a
    clinician rearranging their week and a patient cancelling an hour ahead
    are the same row, and only one of those is chargeable to anybody.
    """
    _require_stepped_up(patient)
    now = datetime.now(UTC)
    with booked_clinician_session(patient, appointment_id) as (session, clinician, _practice_id):
        policy = load_policy(session)

        service = SchedulingService(PostgresAppointmentRepository(session))
        appointment = _own_appointment(service, clinician, patient, appointment_id)
        _require_changeable(appointment)

        late = _late_change(
            appointment,
            cutoff_hours=int(policy["cancel_cutoff_hours"]),
            now=now,
            acknowledged=payload.acknowledge_late_change,
        )
        cancelled = service.cancel_appointment(
            appointment_id,
            clinician,
            record=ChangeRecord(
                by=CancellationActor.PATIENT,
                by_id=patient.patient_id,
                late=late,
                acknowledged=payload.acknowledge_late_change if late else None,
            ),
        )
        opened = open_slot_for(cancelled)
        if opened is not None:
            _record_open_slot(session, opened)
        session.commit()

        _remove_from_calendar(session, clinician, cancelled)

    audit.log_patient_principal_action(
        action=AuditAction.APPOINTMENT_CANCELLED,
        request=request,
        patient_id=patient.patient_id,
        resource_type=ResourceType.APPOINTMENT,
        resource_id=cancelled.id,
    )
    if opened is not None:
        publish_open_slot(opened)
    return _to_patient_view(cancelled)


def _clinician_calendar(session: Session) -> tuple[SchedulingService, GoogleCalendarService]:
    """The scheduling and calendar services the push needs, over the clinician session.

    Built the way the in-app routes build theirs (patients included, so the
    event reads the way the clinician chose), but over the clinician-armed session:
    the request session is armed as the patient and cannot see the clinician's
    calendar connection at all.
    """
    appointments = PostgresAppointmentRepository(session)
    calendar = GoogleCalendarService.from_surface(
        google_consent_surface(get_settings()),
        token_repo=PostgresGoogleCalendarTokenRepository(session),
        appointment_repo=appointments,
        patient_repo=PostgresPatientRepository(session),
    )
    return SchedulingService(appointments), calendar


def _push_to_calendar(session: Session, clinician: str, appointment: Appointment) -> Appointment:
    """Put a committed appointment on the clinician's calendar. Never raises.

    The in-app push already swallows a Google failure and marks the row
    ``google_sync_status='error'``. This also catches anything around it (the
    clinician lookup, the write of the event id) because the client's booking has
    already committed by now, and a 5xx would tell them it had not. Returns
    the row as the push left it, or as it was if the push never got that far.

    This is the last step that can settle a portal booking's link, so it is
    where a video booking left without one is logged. A portal booking asks
    no video service for a room, so unless the row already carried one, the
    reason is ``never_provisioned``.
    """
    trail = LinkTrail()
    synced = appointment
    try:
        user = PostgresUserRepository(session).get(clinician)
        if user is None:
            logger.warning(
                "patient booking: no user row for clinician %s, calendar not updated", clinician
            )
        else:
            service, calendar = _clinician_calendar(session)
            synced = _sync_appointment_to_google(service, calendar, user, appointment, trail=trail)
            session.commit()
    except Exception:
        session.rollback()
        logger.exception("patient booking: calendar push failed for appointment %s", appointment.id)
        synced = appointment
    log_missing_link(synced, trail=trail)
    return synced


def _send_video_link(
    session: Session,
    clinician: str,
    practice_id: str,
    appointment: Appointment,
    notifier: ClientVideoLinkNotifier,
) -> Appointment:
    """Send the client the link to a committed video appointment. Never raises.

    Over the clinician-armed session, like the calendar push, and committed on its
    own for the same reason: the booking has already committed, and a failed
    send must not read to the client as a failed booking. Nothing goes out for
    an appointment without a link (see :mod:`app.services.client_video_link_notice`).

    The clinician session's connection is released before the send. The notifier
    reads the practice's facts on a session of its own, and that lookup should
    not run while this one holds a connection.
    """
    if not appointment.video_link:
        return appointment
    try:
        session.commit()
        sent = notifier.notify(
            SchedulingService(PostgresAppointmentRepository(session)),
            appointment,
            practice_id=practice_id,
            patients=PostgresPatientRepository(session),
            zone=lambda: _clinician_timezone(session, clinician),
        )
        session.commit()
    except Exception:
        session.rollback()
        logger.exception(
            "patient booking: video link notice failed for appointment %s", appointment.id
        )
        return appointment
    return sent


def _remove_from_calendar(session: Session, clinician: str, appointment: Appointment) -> None:
    """Take a cancelled or moved appointment's event off the clinician's calendar.

    Best-effort for the same reason as :func:`_push_to_calendar`. A row that
    was never pushed has no event and costs nothing.
    """
    if not appointment.google_event_id:
        return
    try:
        user = PostgresUserRepository(session).get(clinician)
        if user is None:
            logger.warning(
                "patient booking: no user row for clinician %s, calendar not updated", clinician
            )
            return
        _, calendar = _clinician_calendar(session)
        _push_cancellation_to_google(calendar, user, appointment)
    except Exception:
        logger.exception(
            "patient booking: calendar removal failed for appointment %s", appointment.id
        )


def _record_open_slot(session: Session, slot: OpenSlot) -> None:
    """Note in the clinician's trail that this cancellation opened a slot.

    Written on the clinician-armed session, inside the cancellation's own
    transaction, so the row exists exactly when the cancellation does. It is
    scoped to the clinician — the slot is in their diary — and written as the
    system, because nobody chose to raise the event. Ids only: the type and
    the derived modality, nothing about the client who gave the time back.
    """
    AuditService(PostgresAuditRepository(session)).log_system_action(
        AuditAction.APPOINTMENT_SLOT_OPENED,
        scope_user_id=slot.clinician_id,
        resource_type=ResourceType.APPOINTMENT,
        resource_id=slot.appointment_id,
        actor_component="open_slots",
        changes={"appointment_type_id": slot.appointment_type_id, "modality": slot.modality},
    )
