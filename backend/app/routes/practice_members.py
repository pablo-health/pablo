# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Remove a clinician from the practice, handing their clients to colleagues.

* ``GET /api/practice/members/{user_id}/clients`` — the clients the clinician
  is primary for, the groups they lead alone, and who may take them.
* ``POST /api/practice/members/{user_id}/remove`` — hand each client and
  group over and end the clinician's access (:mod:`app.services.clinician_removal`).
* ``/api/practice/members/removed-appointments`` — a removed clinician's
  upcoming appointments, each given to another clinician (at the same time or
  a new one) or cancelled by a person (:mod:`app.services.removed_appointments`).

For the practice owner and its admins; only the owner removes an admin, and
nobody removes the owner. The practice is the caller's own.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request
from pydantic import AwareDatetime, BaseModel

from ..api_errors import ForbiddenError, NotFoundError
from ..auth.service import require_baa_acceptance
from ..db import get_db_session
from ..db.platform_models import PracticeRow
from ..db.practice_members import notify_membership_change
from ..db.staff_guards import lock_members
from ..groups.service import GroupService
from ..models import User  # noqa: TC001 — fastapi resolves the annotation at runtime
from ..models.audit import AuditAction, ResourceType
from ..models.audit_via import VIA_LIST
from ..models.scheduling import is_telehealth
from ..permissions import practice_roles
from ..repositories import (
    PatientRepository,
    PracticeAdminRepository,
    UserRepository,
    get_practice_admin_repository,
    get_user_repository,
)
from ..repositories.postgres.appointment import PostgresAppointmentRepository
from ..repositories.postgres.patient_clinicians import acting_as
from ..scheduling_engine.services.scheduling import SchedulingService
from ..services import AuditService, get_audit_service
from ..services import clinician_removal as removal
from ..services import removed_appointments as removed
from ..services.client_video_link_notice import (
    ClientVideoLinkNotifier,
    get_client_video_link_notifier,
)
from ..services.telehealth import (  # noqa: TC001 — fastapi resolves the annotation at runtime
    MeetingProviderRegistry,
)
from ..utcnow import utc_now
from ._deps import practice_id_or_404
from .groups import audit_access
from .scheduling import (
    _owner_timezone,
    _provision_meeting,
    _release_meeting,
    get_meeting_registry,
    get_patient_repository,
)
from .users import _get_own_practice_as_admin

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from ..scheduling_engine.models.appointment import Appointment

router = APIRouter(prefix="/api/practice/members", tags=["practice"])


class LeaverClient(BaseModel):
    patient_id: str
    first_name: str
    last_name: str


class Receiver(BaseModel):
    user_id: str
    name: str


class LeaverGroup(BaseModel):
    group_id: str
    name: str


class LeaverClientsResponse(BaseModel):
    clients: list[LeaverClient]
    #: Active groups nobody else leads; each needs a new leader.
    groups: list[LeaverGroup]
    #: Clinicians who may take the clients and lead the groups, by name.
    receivers: list[Receiver]
    #: Their upcoming appointments, which stay on the calendar for a person to rearrange.
    upcoming_appointments: int


class RemoveMemberRequest(BaseModel):
    #: Takes every client not in ``overrides``. May be absent only when overrides cover them all.
    default_receiver_id: uuid.UUID | None = None
    overrides: dict[uuid.UUID, uuid.UUID] = {}
    #: group_id -> its new leader, for every active group the clinician leads alone.
    group_leaders: dict[uuid.UUID, uuid.UUID] = {}


class RemoveMemberResponse(BaseModel):
    clients_handed_over: int


@router.get("/{user_id}/clients")
def list_leaver_clients(
    user_id: uuid.UUID,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    users: UserRepository = Depends(get_user_repository),
    admins: PracticeAdminRepository = Depends(get_practice_admin_repository),
    audit: AuditService = Depends(get_audit_service),
) -> LeaverClientsResponse:
    """What removing this clinician would hand over, for the confirm dialog."""
    practice = _get_own_practice_as_admin(user)
    session = get_db_session()
    leaver = removal.check_leaver(session, practice, user, str(user_id), users, admins)
    charts = [c for c in removal.primary_charts(session, leaver.user.id) if not c.pending]
    audit.log(
        AuditAction.PRACTICE_MEMBER_CLIENTS_VIEWED,
        user,
        http_request,
        resource_type=ResourceType.PRACTICE,
        resource_id=practice.id,
        changes={"user_id": leaver.user.id, "patient_ids": [c.patient_id for c in charts]},
    )
    options = [
        Receiver(user_id=r.id, name=r.shown_name)
        for r in removal.receivers(session, practice, leaver.user.id, users)
    ]
    options.sort(key=lambda r: r.name.lower())
    return LeaverClientsResponse(
        clients=[
            LeaverClient(patient_id=c.patient_id, first_name=c.first_name, last_name=c.last_name)
            for c in charts
        ],
        groups=[
            LeaverGroup(group_id=g.group_id, name=g.name)
            for g in removal.led_groups(session, practice.schema_name, leaver.user.id)
            if g.alone
        ],
        receivers=options,
        upcoming_appointments=removed.upcoming_count(session, leaver.user.id, utc_now()),
    )


@router.post("/{user_id}/remove")
def remove_member(
    user_id: uuid.UUID,
    body: RemoveMemberRequest,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    users: UserRepository = Depends(get_user_repository),
    admins: PracticeAdminRepository = Depends(get_practice_admin_repository),
    audit: AuditService = Depends(get_audit_service),
) -> RemoveMemberResponse:
    """Hand the clinician's clients and groups over and end their access, all or nothing.

    400 when a client or a group they lead alone would have nobody, or the target
    is the owner; 403 when an admin removes an admin; 422 for a receiver outside
    the practice or a group they don't lead alone; 409 when their clients changed
    since the plan was read.
    """
    practice = _get_own_practice_as_admin(user)
    session = get_db_session()
    leaver = removal.check_leaver(session, practice, user, str(user_id), users, admins)
    allowed = [r.id for r in removal.receivers(session, practice, leaver.user.id, users)]
    plan = removal.hand_over(
        removal.primary_charts(session, leaver.user.id),
        str(body.default_receiver_id) if body.default_receiver_id else None,
        {str(pid): str(receiver) for pid, receiver in body.overrides.items()},
        allowed,
        user.id,
    )
    led = removal.led_groups(session, practice.schema_name, leaver.user.id)
    group_leaders = {str(gid): str(leader) for gid, leader in body.group_leaders.items()}
    removal.check_group_leaders(led, group_leaders, allowed)
    now = utc_now()
    with session.begin_nested():
        # Every member this touches, locked before the first write, in one order.
        members = {leaver.user.id, *plan.values(), *group_leaders.values()}
        lock_members(session, practice.schema_name, members)
        groups = GroupService(session, user, practice.schema_name)
        given = removal.hand_over_groups(groups, led, leaver.user.id, group_leaders, now)
        ended = removal.remove(session, leaver, plan, user.id, now)
        revoked, was_staff = practice_roles.clear_member(session, leaver.user.id)
        if leaver.is_admin and admins.revoke(leaver.user.id):
            revoked = ["admin", *revoked]
        audit.log(
            AuditAction.PRACTICE_MEMBER_REMOVED,
            user,
            http_request,
            resource_type=ResourceType.PRACTICE,
            resource_id=practice.id,
            changes={
                "user_id": leaver.user.id,
                "grants_ended": len(ended),
                "kind": "staff" if was_staff else "clinician",
            },
        )
        for role in revoked:
            audit.log(
                AuditAction.PRACTICE_ADMIN_REVOKED
                if role == "admin"
                else AuditAction.PRACTICE_ROLE_REVOKED,
                user,
                http_request,
                resource_type=ResourceType.PRACTICE,
                resource_id=practice.id,
                changes={"user_id": leaver.user.id}
                if role == "admin"
                else {"user_id": leaver.user.id, "role": role},
            )
        for patient_id, receiver in plan.items():
            audit.log(
                AuditAction.PATIENT_TRANSFERRED,
                user,
                http_request,
                resource_type=ResourceType.PATIENT,
                resource_id=patient_id,
                patient_id=patient_id,
                changes={
                    "from_user_id": leaver.user.id,
                    "to_user_id": receiver,
                    "reason": "clinician_removed",
                },
            )
        for group_id, access in given.items():
            audit_access(audit, user, http_request, group_id, access)
    session.commit()
    notify_membership_change(practice.id, leaver.user.id, "left")
    return RemoveMemberResponse(clients_handed_over=len(plan))


class RemovedAppointment(BaseModel):
    id: str
    start_at: datetime
    end_at: datetime
    status: str
    clinician_id: str
    clinician_name: str
    appointment_type: str | None
    recurring: bool
    #: ``None`` when no clinician of the practice sees the client: it can only be cancelled.
    client_name: str | None
    primary_clinician_id: str | None
    #: Who may take it: the practice's clinicians who see the client.
    clinician_options: list[str]


class RemovedAppointmentsResponse(BaseModel):
    appointments: list[RemovedAppointment]
    clinicians: list[Receiver]


class ReassignRequest(BaseModel):
    clinician_id: uuid.UUID
    #: A new time, which makes it a reschedule; the length stays the same.
    start_at: AwareDatetime | None = None


class RemovedAppointmentChange(BaseModel):
    #: The appointment as it now stands: the new one after a reassign.
    appointment_id: str
    status: str


def _scheduling_practice(user: User) -> PracticeRow:
    """The caller's practice, 403 unless they schedule for every clinician of it."""
    practice = get_db_session().get(PracticeRow, practice_id_or_404(user))
    if practice is None:
        raise NotFoundError("Practice not found", code="NO_PRACTICE")
    if not removed.can_schedule_for_practice(practice, user):
        raise ForbiddenError(
            "Only someone who schedules for the practice can do this", code="NOT_PRACTICE_ADMIN"
        )
    return practice


@router.get("/removed-appointments")
def list_removed_appointments(
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    users: UserRepository = Depends(get_user_repository),
    audit: AuditService = Depends(get_audit_service),
) -> RemovedAppointmentsResponse:
    """Upcoming appointments whose clinician has left the practice, soonest first."""
    practice = _scheduling_practice(user)
    session = get_db_session()
    active = removal.receivers(session, practice, "", users)
    listed = removed.list_removed(session, practice.schema_name, [u.id for u in active], utc_now())
    audit.log_list_read(
        AuditAction.APPOINTMENT_LISTED,
        user,
        http_request,
        screen="removed_clinician_appointments",
        via=VIA_LIST,
        resource_type=ResourceType.APPOINTMENT,
        records=[(a.id, a.patient_id) for a in listed],
    )
    leavers = {a.clinician_id: users.get(a.clinician_id) for a in listed}
    return RemovedAppointmentsResponse(
        appointments=[
            RemovedAppointment(
                id=a.id,
                start_at=a.start_at,
                end_at=a.end_at,
                status=a.status,
                clinician_id=a.clinician_id,
                clinician_name=leaver.shown_name if (leaver := leavers[a.clinician_id]) else "",
                appointment_type=a.type_name,
                recurring=a.recurring,
                client_name=f"{a.client.first_name} {a.client.last_name}".strip()
                if a.client
                else None,
                primary_clinician_id=a.client.primary_id if a.client else None,
                clinician_options=a.client.holder_ids if a.client else [],
            )
            for a in listed
        ],
        clinicians=sorted(
            (Receiver(user_id=u.id, name=u.shown_name) for u in active),
            key=lambda r: r.name.lower(),
        ),
    )


def _room_and_notice(
    session: Session,
    practice_id: str,
    original: Appointment,
    created: Appointment,
    users: UserRepository,
    patients: PatientRepository,
    registry: MeetingProviderRegistry,
    notifier: ClientVideoLinkNotifier,
) -> Appointment:
    """Release the original's vendor meeting, give the new row a room, and tell the client.

    The room is decided as the new clinician, as a booking decides it. Each step
    runs as the clinician whose row it is, and each is best-effort, as on a booking.
    """
    leaver = users.get(original.user_id)
    if leaver is not None:
        with acting_as(session, leaver.id):
            _release_meeting(registry, leaver, original)
    new_clinician = users.get(created.user_id)
    if new_clinician is None:
        return created
    with acting_as(session, new_clinician.id):
        service = SchedulingService(PostgresAppointmentRepository(session))
        if is_telehealth(
            provider=original.provider,
            video_link=original.video_link,
            place_of_service=original.place_of_service,
        ):
            created = _provision_meeting(
                service,
                registry,
                users,
                patients,
                new_clinician,
                created,
                requested_provider=users.get_preferences(new_clinician.id).default_video_platform,
            )
        return notifier.notify(
            service,
            created,
            practice_id=practice_id,
            patients=patients,
            zone=lambda: _owner_timezone(users, new_clinician.id),
        )


@router.post("/removed-appointments/{appointment_id}/reassign")
def reassign_removed_appointment(
    appointment_id: uuid.UUID,
    body: ReassignRequest,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    users: UserRepository = Depends(get_user_repository),
    patients: PatientRepository = Depends(get_patient_repository),
    registry: MeetingProviderRegistry = Depends(get_meeting_registry),
    notifier: ClientVideoLinkNotifier = Depends(get_client_video_link_notifier),
    audit: AuditService = Depends(get_audit_service),
) -> RemovedAppointmentChange:
    """Give the appointment to another clinician who sees the client, at a new time if given.

    404 for anything but a removed clinician's upcoming appointment here; 422 for
    a clinician outside the practice or who doesn't see the client, or a time
    that has passed; 409 when their calendar is taken then.
    """
    practice = _scheduling_practice(user)
    session = get_db_session()
    active = [u.id for u in removal.receivers(session, practice, "", users)]
    cancelled, created = removed.reassign(
        session,
        practice.schema_name,
        str(appointment_id),
        str(body.clinician_id),
        active,
        user.id,
        utc_now(),
        body.start_at,
    )
    audit.log_appointment_action(
        AuditAction.APPOINTMENT_CANCELLED,
        user,
        http_request,
        cancelled.id,
        patient_id=cancelled.patient_id,
        changes={"superseded_by": created.id, "removed_clinician_id": cancelled.user_id},
    )
    audit.log_appointment_action(
        AuditAction.APPOINTMENT_CREATED,
        user,
        http_request,
        created.id,
        patient_id=created.patient_id,
        changes={
            "reassigned_from": cancelled.id,
            "to_user_id": created.user_id,
            "rescheduled": body.start_at is not None,
        },
    )
    created = _room_and_notice(
        session, practice.id, cancelled, created, users, patients, registry, notifier
    )
    session.commit()
    return RemovedAppointmentChange(appointment_id=created.id, status=created.status)


@router.post("/removed-appointments/{appointment_id}/cancel")
def cancel_removed_appointment(
    appointment_id: uuid.UUID,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    audit: AuditService = Depends(get_audit_service),
) -> RemovedAppointmentChange:
    """Cancel the appointment. 404 as for reassign."""
    practice = _scheduling_practice(user)
    session = get_db_session()
    cancelled = removed.cancel(session, practice.schema_name, str(appointment_id), user.id)
    audit.log_appointment_action(
        AuditAction.APPOINTMENT_CANCELLED,
        user,
        http_request,
        cancelled.id,
        patient_id=cancelled.patient_id,
        changes={"removed_clinician_id": cancelled.user_id},
    )
    session.commit()
    return RemovedAppointmentChange(appointment_id=cancelled.id, status=cancelled.status)
