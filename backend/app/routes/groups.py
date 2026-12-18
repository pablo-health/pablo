# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Groups: set one up, its members and waitlist, its weekly meetings.

* ``GET /api/groups/sessions?start&end`` — the caller's group meetings in range,
  written once on first read, with how many came and how many belong.
* ``GET|POST /api/groups``, ``GET|PATCH /api/groups/{id}``, ``POST /api/groups/{id}/end``.
* ``POST /api/groups/{id}/members``, ``DELETE /api/groups/{id}/members/{patient_id}``.
* ``GET /api/groups/clients/{patient_id}`` — one client's groups, for their chart.
* ``GET /api/groups/{id}/sessions/{sid}`` and its ``start``, ``attendance/{patient_id}``,
  ``everyone-here`` and ``end``: running one meeting.

A group is for its leaders and the practice's owner and admins; anyone else
gets 404. Adding a client needs a grant on them, like any other per-client
write. Rules and grants: :mod:`app.groups.service`.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Query, Request

from ..api_errors import BadRequestError, NotFoundError
from ..auth.service import (
    TenantContext,
    get_tenant_context,
    require_active_subscription,
    require_baa_acceptance,
)
from ..db import get_db_session
from ..groups.member import RECENT_MARKS, client_groups
from ..groups.service import Access, GroupService
from ..models import User  # noqa: TC001 — fastapi resolves the annotation at runtime
from ..models.audit import AuditAction, ResourceType
from ..models.groups import (
    AddMemberRequest,
    AttendanceMark,
    CalendarGroupSession,
    ClientGroups,
    CreateGroupRequest,
    Group,
    GroupDetail,
    GroupLeader,
    GroupList,
    GroupSession,
    GroupSessions,
    LeftMember,
    MarkRequest,
    RosterMember,
    RunSession,
    SessionMember,
    UpdateGroupRequest,
    WaitingMember,
)
from ..portal.clinicians import clinician_name
from ..repositories import PatientRepository  # noqa: TC001 — fastapi resolves it
from ..services import AuditService, get_audit_service
from ..utcnow import utc_now
from ._deps import visible_patient
from .patients import get_patient_repository

if TYPE_CHECKING:
    from ..db.group_session_models import GroupRow

router = APIRouter(
    prefix="/api/groups", tags=["groups"], dependencies=[Depends(require_active_subscription)]
)

MAX_RANGE = timedelta(days=62)


def practice_group_service(
    user: User = Depends(require_baa_acceptance),
    tenant_ctx: TenantContext = Depends(get_tenant_context),
) -> GroupService | None:
    """The caller's groups; None for an account with no practice to hold any."""
    if not tenant_ctx.practice_schema:
        return None
    return GroupService(get_db_session(), user, str(tenant_ctx.practice_schema))


def get_group_service(
    service: GroupService | None = Depends(practice_group_service),
) -> GroupService:
    if service is None:
        raise NotFoundError("Group not found", code="GROUP_NOT_FOUND")
    return service


def _group(service: GroupService, group: GroupRow, leaders: dict[str, str]) -> Group:
    members = service.repo.members(group.id, leaders)
    return Group(
        id=group.id,
        name=group.name,
        kind=group.kind,
        note_shape=group.note_shape,
        status=group.status,
        capacity=group.capacity,
        fee_cents=group.fee_cents,
        place=group.place,
        room=group.room,
        video_link=group.video_link,
        weekday=group.weekday,
        start_time=group.start_time,
        time_zone=getattr(service.zone(group), "key", "UTC"),
        duration_minutes=group.duration_minutes,
        starts_on=group.starts_on,
        ends_on=group.ends_on,
        leaders=[
            GroupLeader(user_id=uid, name=clinician_name(service.session, uid), role=role)
            for uid, role in leaders.items()
        ],
        active_count=sum(m.status == "active" for m in members),
        waitlist_count=sum(m.status == "waitlisted" for m in members),
    )


def _detail(service: GroupService, group: GroupRow, leaders: dict[str, str]) -> GroupDetail:
    members = service.repo.members(group.id, leaders)
    live = {m.patient_id for m in members}
    past = [s for s in service.repo.sessions([group.id], None, utc_now()) if s.end_at <= utc_now()]
    marks: dict[str, list[AttendanceMark]] = defaultdict(list)
    for mark in service.repo.marks([s.id for s in past], leaders):
        marks[mark.patient_id].append(AttendanceMark(start_at=mark.start_at, status=mark.status))
    return GroupDetail(
        **_group(service, group, leaders).model_dump(),
        roster=[
            RosterMember(
                patient_id=m.patient_id,
                name=m.name,
                joined_at=m.joined_at,
                recent=marks[m.patient_id][-RECENT_MARKS:],
            )
            for m in members
            if m.status == "active"
        ],
        waitlist=[
            WaitingMember(patient_id=m.patient_id, name=m.name, position=i)
            for i, m in enumerate((m for m in members if m.status == "waitlisted"), start=1)
        ],
        notes_to_sign=[
            LeftMember(patient_id=pid, name=came[0].name, meetings=len(came))
            for pid, came in service.notes_to_sign(group.id, leaders).items()
            if pid not in live
        ],
        past_sessions=[
            GroupSession(
                id=s.id, group_id=s.group_id, start_at=s.start_at, end_at=s.end_at, status=s.status
            )
            for s in reversed(past)
        ],
    )


def audit_access(
    audit: AuditService, user: User, request: Request, group_id: str, access: Access
) -> None:
    for action, pairs in (
        (AuditAction.GROUP_ACCESS_GRANTED, access.granted),
        (AuditAction.GROUP_ACCESS_ENDED, access.ended),
    ):
        for leader, patient in pairs:
            audit.log(
                action,
                user,
                request,
                resource_type=ResourceType.PATIENT,
                resource_id=patient,
                patient_id=patient,
                changes={"group_id": group_id, "user_id": leader},
            )


def calendar_sessions(
    service: GroupService, start: datetime, end: datetime
) -> list[CalendarGroupSession]:
    """The meetings of groups the caller leads in ``[start, end)``, written once on first read.

    The caller audits what it shows, with :func:`sessions_shown`.
    """
    groups = {g.id: g for g in service.sessions_in(start, end)}
    rows = service.repo.sessions(list(groups), start, end)
    leaders = {gid: service.repo.leaders(gid) for gid in groups}
    active = {gid: _group(service, g, leaders[gid]).active_count for gid, g in groups.items()}
    present: Counter[str] = Counter()
    for row in rows:
        marks = service.repo.marks([row.id], leaders[row.group_id])
        present[row.id] = sum(m.status in ("present", "late") for m in marks)
    return [
        CalendarGroupSession(
            id=r.id,
            group_id=r.group_id,
            start_at=r.start_at,
            end_at=r.end_at,
            status=r.status,
            group_name=groups[r.group_id].name,
            place=groups[r.group_id].place,
            room=groups[r.group_id].room,
            present_count=present[r.id],
            active_count=active[r.group_id],
        )
        for r in rows
    ]


def sessions_shown(sessions: list[CalendarGroupSession]) -> dict[str, object]:
    """The ``group_viewed`` audit's changes for a list of meetings shown."""
    return {"group_ids": sorted({s.group_id for s in sessions}), "sessions": len(sessions)}


@router.get("/sessions")
def list_group_sessions(
    http_request: Request,
    start: datetime = Query(...),
    end: datetime = Query(...),
    service: GroupService = Depends(get_group_service),
    audit: AuditService = Depends(get_audit_service),
) -> GroupSessions:
    """The caller's group meetings in ``[start, end)``, for the calendar."""
    if start.tzinfo is None or end.tzinfo is None or not start < end <= start + MAX_RANGE:
        raise BadRequestError("Give a range of up to 62 days with time zones", code="BAD_RANGE")
    sessions = calendar_sessions(service, start, end)
    audit.log(
        AuditAction.GROUP_VIEWED,
        service.user,
        http_request,
        resource_type=ResourceType.GROUP,
        resource_id=service.user.id,
        changes=sessions_shown(sessions),
    )
    return GroupSessions(sessions=sessions)


@router.get("")
def list_groups(
    http_request: Request,
    service: GroupService = Depends(get_group_service),
    audit: AuditService = Depends(get_audit_service),
) -> GroupList:
    """Every group for an admin; the groups the caller leads for anyone else."""
    rows = service.repo.list_groups(None if service.is_admin() else service.user.id)
    groups = [_group(service, g, service.repo.leaders(g.id)) for g in rows]
    audit.log(
        AuditAction.GROUP_VIEWED,
        service.user,
        http_request,
        resource_type=ResourceType.GROUP,
        resource_id=service.user.id,
        changes={"group_ids": [g.id for g in groups]},
    )
    return GroupList(groups=groups)


@router.post("", status_code=201)
def create_group(
    body: CreateGroupRequest,
    http_request: Request,
    service: GroupService = Depends(get_group_service),
    audit: AuditService = Depends(get_audit_service),
) -> GroupDetail:
    group = service.create(body, utc_now())
    audit.log(
        AuditAction.GROUP_CREATED,
        service.user,
        http_request,
        resource_type=ResourceType.GROUP,
        resource_id=group.id,
    )
    return _detail(service, group, service.repo.leaders(group.id))


@router.get("/clients/{patient_id}")
def get_client_groups(
    patient_id: uuid.UUID,
    http_request: Request,
    service: GroupService = Depends(get_group_service),
    patients: PatientRepository = Depends(get_patient_repository),
    audit: AuditService = Depends(get_audit_service),
) -> ClientGroups:
    """The client's groups for their chart, to anyone treating them: no roster, no other member."""
    patient = visible_patient(
        patients,
        str(patient_id),
        service.user.id,
        lambda _pid: NotFoundError("Client not found", code="PATIENT_NOT_FOUND"),
    )
    groups = client_groups(service.session, patient.id, utc_now())
    for group in groups:
        audit.log(
            AuditAction.GROUP_VIEWED,
            service.user,
            http_request,
            resource_type=ResourceType.GROUP,
            resource_id=group.group_id,
            patient_id=patient.id,
            changes={"patient_ids": [patient.id]},
        )
    return ClientGroups(groups=groups)


@router.get("/{group_id}")
def get_group(
    group_id: uuid.UUID,
    http_request: Request,
    service: GroupService = Depends(get_group_service),
    audit: AuditService = Depends(get_audit_service),
) -> GroupDetail:
    """The roster with each member's last 8 marks, the waitlist in order, and past meetings."""
    group, leaders = service.open(str(group_id))
    detail = _detail(service, group, leaders)
    audit.log(
        AuditAction.GROUP_VIEWED,
        service.user,
        http_request,
        resource_type=ResourceType.GROUP,
        resource_id=group.id,
        changes={
            "patient_ids": [m.patient_id for m in detail.roster]
            + [m.patient_id for m in detail.waitlist]
        },
    )
    return detail


@router.patch("/{group_id}")
def update_group(
    group_id: uuid.UUID,
    body: UpdateGroupRequest,
    http_request: Request,
    service: GroupService = Depends(get_group_service),
    audit: AuditService = Depends(get_audit_service),
) -> GroupDetail:
    group, access = service.update(str(group_id), body, utc_now())
    audit.log(
        AuditAction.GROUP_UPDATED,
        service.user,
        http_request,
        resource_type=ResourceType.GROUP,
        resource_id=group.id,
        changes={"fields": sorted(body.model_fields_set)},
    )
    audit_access(audit, service.user, http_request, group.id, access)
    return _detail(service, group, service.repo.leaders(group.id))


@router.post("/{group_id}/end")
def end_group(
    group_id: uuid.UUID,
    http_request: Request,
    service: GroupService = Depends(get_group_service),
    audit: AuditService = Depends(get_audit_service),
) -> GroupDetail:
    group = service.end(str(group_id), utc_now())
    audit.log(
        AuditAction.GROUP_ENDED,
        service.user,
        http_request,
        resource_type=ResourceType.GROUP,
        resource_id=group.id,
    )
    return _detail(service, group, service.repo.leaders(group.id))


@router.post("/{group_id}/members")
def add_group_member(
    group_id: uuid.UUID,
    body: AddMemberRequest,
    http_request: Request,
    service: GroupService = Depends(get_group_service),
    patients: PatientRepository = Depends(get_patient_repository),
    audit: AuditService = Depends(get_audit_service),
) -> GroupDetail:
    """Active when there is room, otherwise last on the waitlist."""
    group, leaders = service.open(str(group_id))
    patient = visible_patient(
        patients,
        str(body.patient_id),
        service.user.id,
        lambda _pid: NotFoundError("Client not found", code="PATIENT_NOT_FOUND"),
    )
    status, access = service.add_member(group.id, patient.id, utc_now())
    audit.log(
        AuditAction.GROUP_MEMBER_ADDED,
        service.user,
        http_request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient.id,
        patient_id=patient.id,
        changes={"group_id": group.id, "status": status},
    )
    audit_access(audit, service.user, http_request, group.id, access)
    return _detail(service, group, leaders)


@router.delete("/{group_id}/members/{patient_id}")
def remove_group_member(
    group_id: uuid.UUID,
    patient_id: uuid.UUID,
    http_request: Request,
    service: GroupService = Depends(get_group_service),
    audit: AuditService = Depends(get_audit_service),
) -> GroupDetail:
    """The member leaves and the first on the waitlist moves up."""
    access = service.remove_member(str(group_id), str(patient_id), utc_now())
    audit.log(
        AuditAction.GROUP_MEMBER_REMOVED,
        service.user,
        http_request,
        resource_type=ResourceType.PATIENT,
        resource_id=str(patient_id),
        patient_id=str(patient_id),
        changes={"group_id": str(group_id)},
    )
    audit_access(audit, service.user, http_request, str(group_id), access)
    group, leaders = service.open(str(group_id))
    return _detail(service, group, leaders)


def _run(service: GroupService, group_id: uuid.UUID, session_id: uuid.UUID) -> RunSession:
    group, leaders, row = service.meeting(str(group_id), str(session_id))
    return RunSession(
        id=row.id,
        group_id=group.id,
        start_at=row.start_at,
        end_at=row.end_at,
        status=row.status,
        group_name=group.name,
        members=[
            SessionMember(
                patient_id=a.patient_id,
                name=a.name,
                status=a.status,
                arrived_at=a.arrived_at,
                excused_source=a.excused_source,
            )
            for a in service.roll(group.id, row, leaders)
        ],
    )


@router.get("/{group_id}/sessions/{session_id}")
def get_group_session(
    group_id: uuid.UUID,
    session_id: uuid.UUID,
    http_request: Request,
    service: GroupService = Depends(get_group_service),
    audit: AuditService = Depends(get_audit_service),
) -> RunSession:
    """One meeting with each member's mark, for the session screen."""
    result = _run(service, group_id, session_id)
    audit.log(
        AuditAction.GROUP_VIEWED,
        service.user,
        http_request,
        resource_type=ResourceType.GROUP,
        resource_id=str(group_id),
        changes={
            "group_session_id": result.id,
            "patient_ids": [m.patient_id for m in result.members],
        },
    )
    return result


@router.post("/{group_id}/sessions/{session_id}/start")
def start_group_session(
    group_id: uuid.UUID,
    session_id: uuid.UUID,
    http_request: Request,
    service: GroupService = Depends(get_group_service),
    audit: AuditService = Depends(get_audit_service),
) -> RunSession:
    started = service.start(str(group_id), str(session_id))
    result = _run(service, group_id, session_id)
    if started:  # starting or ending a meeting is a change to its group; a repeat is none
        audit.log(
            AuditAction.GROUP_UPDATED,
            service.user,
            http_request,
            resource_type=ResourceType.GROUP,
            resource_id=str(group_id),
            changes={"group_session_id": result.id, "status": result.status},
        )
    return result


@router.put("/{group_id}/sessions/{session_id}/attendance/{patient_id}")
def mark_group_attendance(
    group_id: uuid.UUID,
    session_id: uuid.UUID,
    patient_id: uuid.UUID,
    body: MarkRequest,
    http_request: Request,
    service: GroupService = Depends(get_group_service),
    audit: AuditService = Depends(get_audit_service),
) -> RunSession:
    if service.mark(str(group_id), str(session_id), str(patient_id), body.status, utc_now()):
        audit.log(
            AuditAction.GROUP_ATTENDANCE_MARKED,
            service.user,
            http_request,
            resource_type=ResourceType.PATIENT,
            resource_id=str(patient_id),
            patient_id=str(patient_id),
            changes={"group_session_id": str(session_id), "status": body.status},
        )
    return _run(service, group_id, session_id)


@router.post("/{group_id}/sessions/{session_id}/everyone-here")
def mark_everyone_here(
    group_id: uuid.UUID,
    session_id: uuid.UUID,
    http_request: Request,
    service: GroupService = Depends(get_group_service),
    audit: AuditService = Depends(get_audit_service),
) -> RunSession:
    """Marks present every member without a mark; a mark already made stays."""
    for patient in service.everyone_here(str(group_id), str(session_id), utc_now()):
        audit.log(
            AuditAction.GROUP_ATTENDANCE_MARKED,
            service.user,
            http_request,
            resource_type=ResourceType.PATIENT,
            resource_id=patient,
            patient_id=patient,
            changes={"group_session_id": str(session_id), "status": "present"},
        )
    return _run(service, group_id, session_id)


@router.post("/{group_id}/sessions/{session_id}/end")
def end_group_session(
    group_id: uuid.UUID,
    session_id: uuid.UUID,
    http_request: Request,
    service: GroupService = Depends(get_group_service),
    audit: AuditService = Depends(get_audit_service),
) -> RunSession:
    """409 ATTENDANCE_INCOMPLETE, with ``details.unmarked``, while any member is unmarked."""
    ended = service.end_meeting(str(group_id), str(session_id))
    result = _run(service, group_id, session_id)
    if ended:  # starting or ending a meeting is a change to its group; a repeat is none
        audit.log(
            AuditAction.GROUP_UPDATED,
            service.user,
            http_request,
            resource_type=ResourceType.GROUP,
            resource_id=str(group_id),
            changes={"group_session_id": result.id, "status": result.status},
        )
    return result
