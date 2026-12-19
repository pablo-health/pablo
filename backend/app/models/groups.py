# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Requests and responses of the groups API (``app.routes.groups``)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from .notes import NoteSignerFields

Kind = Literal["therapy", "education", "skills"]
Place = Literal["in_person", "video"]
AttendanceStatus = Literal["present", "late", "absent", "excused"]


class _GroupFields(BaseModel):
    room: str | None = Field(default=None, max_length=200)
    video_link: str | None = Field(default=None, max_length=2000)
    ends_on: date | None = None


class CreateGroupRequest(_GroupFields):
    name: str = Field(min_length=1, max_length=200)
    weekday: int = Field(ge=0, le=6, description="0 is Monday")
    start_time: time
    kind: Kind = "therapy"
    place: Place = "in_person"
    capacity: int = Field(default=8, ge=1, le=200)
    duration_minutes: int = Field(default=90, ge=5, le=600)
    #: When omitted, the fee of the caller's group visit type, else 0.
    fee_cents: int | None = Field(default=None, ge=0)
    #: When omitted, today on the group's calendar.
    starts_on: date | None = None
    #: The first leads; the rest co-lead. When omitted, the caller leads.
    leader_ids: list[uuid.UUID] | None = Field(default=None, min_length=1, max_length=10)


class UpdateGroupRequest(_GroupFields):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    weekday: int | None = Field(default=None, ge=0, le=6)
    start_time: time | None = None
    kind: Kind | None = None
    place: Place | None = None
    capacity: int | None = Field(default=None, ge=1, le=200)
    duration_minutes: int | None = Field(default=None, ge=5, le=600)
    fee_cents: int | None = Field(default=None, ge=0)
    starts_on: date | None = None
    leader_ids: list[uuid.UUID] | None = Field(default=None, min_length=1, max_length=10)

    @model_validator(mode="after")
    def _no_nulls(self) -> UpdateGroupRequest:
        nullable = {"room", "video_link", "ends_on"}
        for field in self.model_fields_set - nullable:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be empty")
        return self


class AddMemberRequest(BaseModel):
    patient_id: uuid.UUID


class GroupLeader(BaseModel):
    user_id: str
    name: str | None
    role: str


class Group(BaseModel):
    id: str
    name: str
    kind: str
    note_shape: str
    status: str
    capacity: int
    fee_cents: int
    place: str
    room: str | None
    video_link: str | None
    weekday: int
    start_time: time
    #: The IANA zone ``weekday`` and ``start_time`` are kept in.
    time_zone: str
    duration_minutes: int
    starts_on: date
    ends_on: date | None
    leaders: list[GroupLeader]
    active_count: int
    waitlist_count: int


class AttendanceMark(BaseModel):
    start_at: datetime
    status: str


class RosterMember(BaseModel):
    patient_id: str
    name: str
    joined_at: datetime
    #: The last 8 marks, oldest first.
    recent: list[AttendanceMark]


class WaitingMember(BaseModel):
    patient_id: str
    name: str
    position: int


class LeftMember(BaseModel):
    patient_id: str
    name: str
    #: Meetings they came to whose notes are not all signed.
    meetings: int


class GroupSession(BaseModel):
    id: str
    group_id: str
    start_at: datetime
    end_at: datetime
    status: str


class GroupDetail(Group):
    roster: list[RosterMember]
    waitlist: list[WaitingMember]
    #: Clients who left whose leaders keep the group's access until these notes are signed.
    notes_to_sign: list[LeftMember]
    past_sessions: list[GroupSession]


class GroupList(BaseModel):
    groups: list[Group]


class CalendarGroupSession(GroupSession):
    group_name: str
    place: str
    room: str | None
    present_count: int
    active_count: int


class GroupSessions(BaseModel):
    sessions: list[CalendarGroupSession]


class MarkRequest(BaseModel):
    status: AttendanceStatus


class SessionMember(BaseModel):
    patient_id: str
    name: str
    #: present, late, absent or excused; None until marked.
    status: str | None
    arrived_at: datetime | None
    #: "portal" when the client excused themselves.
    excused_source: str | None


class RunSession(GroupSession):
    group_name: str
    #: Active members in join order, then anyone marked who has since left.
    members: list[SessionMember]


_LINE = Field(default="", max_length=4000)


class SummaryRequest(BaseModel):
    topics: str = _LINE
    exercises: str = _LINE
    plan: str = _LINE


class MemberLinesRequest(BaseModel):
    """Took part, Response, Plan. ``as_written`` keeps them as the note, undrafted."""

    participation: str = _LINE
    response: str = _LINE
    plan: str = _LINE
    as_written: bool = False


class ResolveNameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    #: "replace" puts "a group member" in its place; "different_person" keeps it.
    resolution: Literal["replace", "different_person"]


class SignGroupNotesRequest(NoteSignerFields):
    #: The members whose notes are signed now; anyone else is held back.
    patient_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)


class GroupSummaryView(BaseModel):
    topics: str
    exercises: str
    plan: str
    #: draft or signed.
    status: str
    #: Members' names found in the summary; signing waits until there are none.
    names_found: list[str]


class MemberNoteView(BaseModel):
    patient_id: str
    name: str
    #: present or late.
    attendance: str
    note_id: str | None
    participation: str
    response: str
    plan: str
    #: Other members' names found in this note.
    names_found: list[str]
    #: Names confirmed as someone else, not asked again.
    different_person: list[str]
    #: Risk or crisis words: not drafted, and signed only once saved as written.
    left_for_leader: bool
    signed: bool


class GroupNotesView(BaseModel):
    group_session_id: str
    #: summary_and_member_note, or summary_and_attendance (a member's lines are optional).
    note_shape: str
    summary: GroupSummaryView
    #: Present and late members, by name.
    members: list[MemberNoteView]


class ClientGroup(BaseModel):
    """One group on a client's chart: which, since when, and their last 8 marks."""

    group_id: str
    name: str
    group_status: str
    #: ``active`` or ``waitlisted``.
    membership: str
    joined_at: datetime
    recent: list[AttendanceMark]


class ClientGroups(BaseModel):
    groups: list[ClientGroup]


# The portal's view. Fields are listed rather than inherited: a client sees the
# group's name, time, place and leaders, and never the roster or a count.


class PortalGroupMeeting(BaseModel):
    start_at: datetime
    end_at: datetime
    excused: bool
    #: False once the meeting has started or the client is already marked.
    can_excuse: bool


class PortalGroupMark(BaseModel):
    start_at: datetime
    status: str


class PortalGroup(BaseModel):
    group_id: str
    name: str
    place: str
    room: str | None
    video_link: str | None
    leaders: list[str]
    upcoming: list[PortalGroupMeeting]
    #: The client's own last 8 marks, oldest first.
    attendance: list[PortalGroupMark]


class PortalGroups(BaseModel):
    groups: list[PortalGroup]


class ExcuseRequest(BaseModel):
    start_at: AwareDatetime
