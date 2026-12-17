# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""One client's own groups: the Groups card on their chart, and their group sessions in the portal.

A client is shown their own membership, meetings and marks, with the group's
name, place and leaders' names: never the roster, another member or a count.
Meetings and marks are read as the group's leaders, since ``group_sessions`` is
theirs, and every such read is filtered to the one client.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from ..api_errors import ConflictError, NotFoundError
from ..away.service import clinician_zone
from ..db.group_session_models import GroupMembershipRow, GroupRow, GroupSessionRow
from ..models.groups import (
    AttendanceMark,
    ClientGroup,
    PortalGroup,
    PortalGroupMark,
    PortalGroupMeeting,
)
from ..portal.clinicians import clinician_name
from ..repositories.postgres.patient_clinicians import as_clinician, live_grants
from .repository import LIVE, GroupRepository, MemberMark
from .schedule import meetings
from .service import NOT_FOUND, weekly

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

RECENT_MARKS = 8
UPCOMING = timedelta(weeks=4)


def client_groups(session: Session, patient_id: str, now: datetime) -> list[ClientGroup]:
    """The client's live memberships, read as the caller, who must hold a grant on them."""
    rows = session.execute(
        select(GroupRow, GroupMembershipRow.status, GroupMembershipRow.joined_at)
        .join(GroupMembershipRow, GroupMembershipRow.group_id == GroupRow.id)
        .where(GroupMembershipRow.patient_id == patient_id, GroupMembershipRow.status.in_(LIVE))
        .order_by(func.lower(GroupRow.name))
    ).all()
    repo = GroupRepository(session)
    return [
        ClientGroup(
            group_id=group.id,
            name=group.name,
            group_status=group.status,
            membership=status,
            joined_at=joined_at,
            recent=[
                AttendanceMark(start_at=m.start_at, status=m.status)
                for m in _past(repo.member_marks(group.id, patient_id, repo.leaders(group.id)), now)
            ],
        )
        for group, status, joined_at in rows
    ]


def portal_groups(session: Session, patient_id: str, now: datetime) -> list[PortalGroup]:
    """The active groups the calling client is an active member of, on their own session."""
    repo = GroupRepository(session)
    found = []
    for group in _own_groups(session, patient_id):
        leaders = repo.leaders(group.id)
        marks = repo.member_marks(group.id, patient_id, leaders)
        found.append(
            PortalGroup(
                group_id=group.id,
                name=group.name,
                place=group.place,
                room=group.room,
                video_link=group.video_link,
                leaders=[n for uid in leaders if (n := clinician_name(session, uid)) is not None],
                upcoming=_upcoming(repo, group, list(leaders), marks, now),
                attendance=[
                    PortalGroupMark(start_at=m.start_at, status=m.status) for m in _past(marks, now)
                ],
            )
        )
    return found


def excuse(
    session: Session, patient_id: str, group_id: str, start_at: datetime, now: datetime
) -> str | None:
    """Mark the calling client Excused, from the portal, for the meeting at *start_at*.

    Returns the meeting's id, or None when they already were. Refused once the
    meeting has started, or when the practice has marked them already.
    """
    group = next((g for g in _own_groups(session, patient_id) if g.id == group_id), None)
    if group is None:
        raise NotFoundError(NOT_FOUND, code="GROUP_NOT_FOUND")
    zone = clinician_zone(session, group.created_by)
    meeting = next(
        (
            m
            for m in meetings(weekly(group), zone, start_at, start_at + timedelta(minutes=1))
            if m.start_at == start_at
        ),
        None,
    )
    if meeting is None:
        raise NotFoundError("Group session not found", code="GROUP_SESSION_NOT_FOUND")
    if meeting.start_at <= now:
        raise ConflictError("This session has started", code="SESSION_STARTED")
    repo = GroupRepository(session)
    leaders = list(repo.leaders(group.id))
    # Written as the lead, since group_sessions is the leaders' table; the lock
    # orders this against the leader starting or marking the same meeting.
    as_clinician(
        session,
        leaders[0],
        insert(GroupSessionRow)
        .values(
            id=str(uuid.uuid4()),
            group_id=group.id,
            start_at=meeting.start_at,
            end_at=meeting.end_at,
        )
        .on_conflict_do_nothing(constraint="uq_group_sessions_group_start")
        .returning(GroupSessionRow.id),
    )
    as_clinician(
        session,
        leaders[0],
        select(GroupSessionRow.id)
        .where(GroupSessionRow.group_id == group.id, GroupSessionRow.start_at == meeting.start_at)
        .with_for_update(),
    )
    session_id, status = repo.meetings_as(group.id, leaders[:1], meeting.start_at, meeting.end_at)[
        meeting.start_at
    ]
    if status == "cancelled":
        raise NotFoundError("Group session not found", code="GROUP_SESSION_NOT_FOUND")
    if status != "scheduled":
        raise ConflictError("This session has started", code="SESSION_STARTED")
    mark = next(
        (m for m in repo.member_marks(group.id, patient_id, leaders) if m.session_id == session_id),
        None,
    )
    if mark is not None:
        if mark.status == "excused":
            return None
        raise ConflictError("The practice has already marked this session", code="ALREADY_MARKED")
    held = live_grants(session, leaders, patient_id)
    writer = next((leader for leader in leaders if leader in held), None)
    if writer is None:
        raise ConflictError(
            "No leader of this group has access to this client", code="NO_LEADER_ACCESS"
        )
    repo.set_mark(
        session_id,
        patient_id,
        writer,
        status="excused",
        arrived_at=None,
        excused_source="portal",
        marked_by=None,
        marked_at=now,
    )
    return session_id


def _own_groups(session: Session, patient_id: str) -> list[GroupRow]:
    return list(
        session.execute(
            select(GroupRow)
            .join(GroupMembershipRow, GroupMembershipRow.group_id == GroupRow.id)
            .where(
                GroupMembershipRow.patient_id == patient_id,
                GroupMembershipRow.status == "active",
                GroupRow.status == "active",
            )
            .order_by(func.lower(GroupRow.name))
        ).scalars()
    )


def _upcoming(
    repo: GroupRepository,
    group: GroupRow,
    leaders: list[str],
    marks: list[MemberMark],
    now: datetime,
) -> list[PortalGroupMeeting]:
    """Meetings ending after *now* in the next four weeks, less the cancelled and ended."""
    end = now + UPCOMING
    written = repo.meetings_as(group.id, leaders, now, end)
    by_session = {m.session_id: m for m in marks}
    found = []
    for meeting in meetings(
        weekly(group), clinician_zone(repo.session, group.created_by), now, end
    ):
        session_id, status = written.get(meeting.start_at, (None, "scheduled"))
        if status in ("cancelled", "ended"):
            continue
        mark = by_session.get(session_id) if session_id else None
        started = status != "scheduled" or meeting.start_at <= now
        found.append(
            PortalGroupMeeting(
                start_at=meeting.start_at,
                end_at=meeting.end_at,
                excused=mark is not None and mark.status == "excused",
                can_excuse=not started and mark is None,
            )
        )
    return found


def _past(marks: list[MemberMark], now: datetime) -> list[MemberMark]:
    return [m for m in marks if m.end_at <= now][-RECENT_MARKS:]
