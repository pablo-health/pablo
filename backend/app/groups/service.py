# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What the groups API may do, and what each change sets off.

A group is read and changed by its leaders and the practice's owner and
admins; anyone else gets "not found". A live member gives each leader a
co-treating grant, written by the one grant writer with the group's id as
``granted_by``, so the grant can be told apart later: a member leaving, or a
leader stepping down, ends only grants the group made, and a leader who
already treated the client keeps their own. A member who leaves keeps the
group's grant until every meeting they came to is signed, so the names in
those notes are still checked against them. Changes come back for the route
to audit.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import select

from ..api_errors import ConflictError, ForbiddenError, NotFoundError, UnprocessableEntityError
from ..away.service import clinician_zone
from ..db import read_once_as
from ..db.group_session_models import GroupRow, GroupSessionRow
from ..db.models import AppointmentRow, AppointmentTypeRow, PatientClinicianRow
from ..db.staff_guards import lock_members
from ..models.enums import ClinicianRole
from ..permissions.clinician_roles import ClinicianAction, caller_is_owner_or_admin, for_clients
from ..portal.clinicians import practice_clinicians
from ..repositories.postgres._grants import grant_in_force
from ..repositories.postgres.patient_clinicians import expire, grant, live_grants
from .repository import Attendance, Came, GroupRepository
from .schedule import Meeting, Weekly, meetings

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import tzinfo

    from sqlalchemy.orm import Session

    from ..models import User
    from ..models.groups import CreateGroupRequest, UpdateGroupRequest

GROUP_SERVICE_CODE = "90853"
CLASH_HORIZON = timedelta(weeks=12)
NOT_FOUND = "Group not found"
_WHEN = {"weekday", "start_time", "duration_minutes", "starts_on", "ends_on"}
OPEN_STATUSES = ("scheduled", "in_progress")


@dataclass
class Access:
    """Grants a change gave or ended, as (leader, client) pairs, for the audit."""

    granted: list[tuple[str, str]] = field(default_factory=list)
    ended: list[tuple[str, str]] = field(default_factory=list)


def note_shape(kind: str) -> str:
    return "summary_and_attendance" if kind == "education" else "summary_and_member_note"


def weekly(group: GroupRow) -> Weekly:
    return Weekly(
        group.weekday, group.start_time, group.duration_minutes, group.starts_on, group.ends_on
    )


class GroupService:
    def __init__(self, session: Session, user: User, schema: str) -> None:
        self.session = session
        self.user = user
        self.schema = schema
        self.repo = GroupRepository(session)

    # -- who may ----------------------------------------------------------

    def is_admin(self) -> bool:
        return caller_is_owner_or_admin(self.user)

    def open(self, group_id: str, *, lock: bool = False) -> tuple[GroupRow, dict[str, str]]:
        """The group and its leaders, when the caller may run it; else 404."""
        group = self.repo.get(group_id, lock=lock)
        if group is None:
            raise NotFoundError(NOT_FOUND, code="GROUP_NOT_FOUND")
        leaders = self.repo.leaders(group_id)
        if self.user.id not in leaders and not self.is_admin():
            raise NotFoundError(NOT_FOUND, code="GROUP_NOT_FOUND")
        return group, leaders

    def zone(self, group: GroupRow) -> tzinfo:
        """The calendar the group meets on: its creator's, fixed so meetings never move."""
        return clinician_zone(self.session, group.created_by)

    # -- the group --------------------------------------------------------

    def create(self, body: CreateGroupRequest, now: datetime) -> GroupRow:
        leaders = self._leaders(body.leader_ids or [uuid.UUID(self.user.id)])
        if self.user.id not in leaders and not self.is_admin():
            raise UnprocessableEntityError(
                "You can set up a group you lead", code="CALLER_NOT_LEADER"
            )
        zone = clinician_zone(self.session, self.user.id)
        group = GroupRow(
            id=str(uuid.uuid4()),
            name=body.name.strip(),
            kind=body.kind,
            note_shape=note_shape(body.kind),
            capacity=body.capacity,
            fee_cents=body.fee_cents if body.fee_cents is not None else self._group_fee(),
            place=body.place,
            room=body.room,
            video_link=body.video_link,
            weekday=body.weekday,
            start_time=body.start_time,
            duration_minutes=body.duration_minutes,
            starts_on=body.starts_on or now.astimezone(zone).date(),
            ends_on=body.ends_on,
            status="active",
            created_by=self.user.id,
            created_at=now,
            updated_at=now,
        )
        self._check_dates(group)
        self._reject_clash(group, leaders, now)
        self.session.add(group)
        self.session.flush()
        self.repo.set_leaders(group.id, leaders)
        return group

    def update(
        self, group_id: str, body: UpdateGroupRequest, now: datetime
    ) -> tuple[GroupRow, Access]:
        group, before = self.open(group_id, lock=True)
        self._require_active(group)
        leaders = self._leaders(body.leader_ids) if body.leader_ids is not None else before
        patients = [m.patient_id for m in self.repo.members(group.id, before)]
        new_access = self._new_access(leaders.keys() - before.keys(), patients)
        changes = body.model_dump(exclude_unset=True, exclude={"leader_ids"})
        for name, value in changes.items():
            setattr(group, name, value.strip() if name == "name" else value)
        if "kind" in changes:
            group.note_shape = note_shape(group.kind)
        self._check_dates(group)
        if leaders.keys() != before.keys() or changes.keys() & _WHEN:
            self._reject_clash(group, leaders, now)
        if changes.keys() & _WHEN:
            self.repo.drop_unstarted(group.id, before, now)
        group.updated_at = now
        access = Access(granted=self._give(group.id, new_access, now))
        if leaders != before:
            # A leader who steps down loses the grant on held leavers too: they sign nothing now.
            held = self.notes_to_sign(group.id, before).keys() - set(patients)
            self.repo.set_leaders(group.id, leaders)
            for leader in before.keys() - leaders.keys():
                for patient in [*patients, *sorted(held)]:
                    access.ended += self._take(group.id, [leader], patient, now)
        if "capacity" in changes:
            self._fill(group, leaders)
        self.session.flush()
        return group, access

    def replace_leader(
        self, group_id: str, leaver_id: str, replacement_id: str | None, now: datetime
    ) -> Access:
        """Take a departing clinician off the leaders, *replacement_id* in their place.

        Grants come before the caller ends the leaver's: they are read through the leaver's.
        A leader already gone from the practice is dropped too.
        """
        group, before = self.open(group_id, lock=True)
        in_practice = set(practice_clinicians(self.session, self.schema))
        ids = [replacement_id if uid == leaver_id else uid for uid in before if uid in in_practice]
        leaders = self._leaders(uuid.UUID(uid) for uid in ids if uid is not None)
        live = [m.patient_id for m in self.repo.members(group.id, before)]
        held = sorted(self.notes_to_sign(group.id, before).keys() - set(live))
        added = {uid: role for uid, role in leaders.items() if uid not in before}
        new_access = self._new_access(added, [*live, *held])
        if added:
            self._reject_clash(group, added, now)
        access = Access(granted=self._give(group.id, new_access, now))
        self.repo.set_leaders(group.id, leaders)
        return access

    def end(self, group_id: str, now: datetime) -> GroupRow:
        """Stop meeting. Members and grants stay, for notes still to be signed."""
        group, leaders = self.open(group_id, lock=True)
        group.status = "ended"
        self.repo.drop_unstarted(group.id, leaders, now)
        group.updated_at = now
        self.session.flush()
        return group

    # -- members ----------------------------------------------------------

    def add_member(self, group_id: str, patient_id: str, now: datetime) -> tuple[str, Access]:
        """Active when there is room, else last on the waitlist. Returns the status given."""
        group, leaders = self.open(group_id, lock=True)
        self._require_active(group)
        members = self.repo.members(group.id, leaders)
        if any(m.patient_id == patient_id for m in members):
            raise ConflictError("This client is already in the group", code="ALREADY_MEMBER")
        active = sum(m.status == "active" for m in members)
        waiting = [m.waitlist_position or 0 for m in members if m.status == "waitlisted"]
        new_access = self._new_access(leaders, [patient_id])
        access = Access(granted=self._give(group.id, new_access, now))
        if active < group.capacity:
            self.repo.add_member(group.id, patient_id, "active", None, now)
            return "active", access
        self.repo.add_member(group.id, patient_id, "waitlisted", max(waiting, default=0) + 1, now)
        return "waitlisted", access

    def remove_member(self, group_id: str, patient_id: str, now: datetime) -> Access:
        """The member leaves; the first on the waitlist takes a freed place."""
        group, leaders = self.open(group_id, lock=True)
        member = next(
            (m for m in self.repo.members(group.id, leaders) if m.patient_id == patient_id), None
        )
        if member is None:
            raise NotFoundError("This client is not in the group", code="NOT_A_MEMBER")
        self.repo.set_member(member.id, leaders, status="left", left_at=now, waitlist_position=None)
        access = Access(ended=self.release(group.id, leaders, [patient_id], now))
        self._fill(group, leaders)
        return access

    def notes_to_sign(self, group_id: str, leaders: dict[str, str]) -> dict[str, list[Came]]:
        """Each client who came to a meeting with a note not yet signed, and those meetings."""
        came = self.repo.came(group_id, leaders)
        unsigned = {c.session_id for c in came if not c.signed}
        held: dict[str, list[Came]] = defaultdict(list)
        for c in came:
            if c.session_id in unsigned:
                held[c.patient_id].append(c)
        return held

    def release(
        self, group_id: str, leaders: dict[str, str], patient_ids: Iterable[str], now: datetime
    ) -> list[tuple[str, str]]:
        """End the group's grants on clients who left once every meeting they came to is signed."""
        live = {m.patient_id for m in self.repo.members(group_id, leaders)}
        held = self.notes_to_sign(group_id, leaders)
        ended: list[tuple[str, str]] = []
        for patient_id in patient_ids:
            if patient_id not in live and patient_id not in held:
                ended += self._take(group_id, leaders, patient_id, now)
        return ended

    def _fill(self, group: GroupRow, leaders: dict[str, str]) -> None:
        members = self.repo.members(group.id, leaders)
        room = group.capacity - sum(m.status == "active" for m in members)
        for member in [m for m in members if m.status == "waitlisted"][: max(room, 0)]:
            self.repo.set_member(member.id, leaders, status="active", waitlist_position=None)

    # -- leaders' chart access -------------------------------------------

    def _new_access(self, leaders: Iterable[str], patients: list[str]) -> list[tuple[str, str]]:
        """(leader, client) pairs a change would grant; 403 unless the caller may grant each."""
        ids = list(leaders)
        pairs = []
        for patient in patients:
            held = live_grants(self.session, ids, patient)
            pairs += [(leader, patient) for leader in ids if leader not in held]
        permissions = for_clients(self.user, {patient for _, patient in pairs})
        if not all(p.may(ClinicianAction.GRANT_ACCESS) for p in permissions.values()):
            raise ForbiddenError(
                "Only the client's primary clinician or a practice admin can give another "
                "leader access to this client.",
                code="GROUP_ACCESS_NOT_ALLOWED",
            )
        return pairs

    def _give(
        self, group_id: str, pairs: list[tuple[str, str]], now: datetime
    ) -> list[tuple[str, str]]:
        lock_members(self.session, self.schema, (leader for leader, _ in pairs))
        for leader, patient in pairs:
            grant(self.session, leader, [patient], ClinicianRole.CO_TREATING, group_id, now)
        return pairs

    def _take(
        self, group_id: str, leaders: Iterable[str], patient: str, now: datetime
    ) -> list[tuple[str, str]]:
        """End the group's grant for each leader, or hand it on to another group they lead."""
        ended: list[tuple[str, str]] = []
        leaders = list(leaders)
        lock_members(self.session, self.schema, leaders)
        for leader in leaders:
            if not self._holds_group_grant(leader, patient, group_id):
                continue
            others = self.repo.other_groups_with(leader, patient, group_id) or [
                g
                for g in self.repo.other_groups_came_to(leader, patient, group_id)
                if patient in self.notes_to_sign(g, self.repo.leaders(g))
            ]
            if others:
                # Live groups first; a group holding a leaver ends it once its notes are signed.
                grant(self.session, leader, [patient], ClinicianRole.CO_TREATING, others[0], now)
            elif expire(self.session, patient, leader, now):
                ended.append((leader, patient))
        return ended

    def _holds_group_grant(self, leader: str, patient: str, group_id: str) -> bool:
        rows = read_once_as(
            self.session,
            principal="app.current_user_id",
            value=leader,
            statement=select(PatientClinicianRow.patient_id).where(
                PatientClinicianRow.patient_id == patient,
                PatientClinicianRow.user_id == leader,
                PatientClinicianRow.granted_by == group_id,
                PatientClinicianRow.role == ClinicianRole.CO_TREATING.value,
                grant_in_force(),
            ),
        )
        return bool(rows)

    # -- meetings ---------------------------------------------------------

    def sessions_in(self, start: datetime, end: datetime) -> list[GroupRow]:
        """Write the caller's active groups' meetings in range once; returns those groups."""
        groups = [g for g in self.repo.list_groups(self.user.id) if g.status == "active"]
        for group in groups:
            self.repo.materialise(group.id, meetings(weekly(group), self.zone(group), start, end))
        self.session.flush()
        return groups

    def _reject_clash(self, group: GroupRow, leaders: dict[str, str], now: datetime) -> None:
        """409 naming the first meeting in the next 12 weeks a leader has an appointment over."""
        zone = self.zone(group)
        cancelled = self.repo.cancelled_starts(group.id)
        ahead = [
            m
            for m in meetings(weekly(group), zone, now, now + CLASH_HORIZON)
            if m.start_at not in cancelled
        ]
        if not ahead:
            return
        for leader in leaders:
            booked = read_once_as(
                self.session,
                principal="app.current_user_id",
                value=leader,
                statement=select(AppointmentRow.start_at, AppointmentRow.end_at).where(
                    AppointmentRow.user_id == leader,
                    AppointmentRow.status != "cancelled",
                    AppointmentRow.start_at < ahead[-1].end_at,
                    AppointmentRow.end_at > ahead[0].start_at,
                ),
            )
            clash = _first_clash(ahead, [(row[0], row[1]) for row in booked])
            if clash is not None:
                when = clash.start_at.astimezone(zone)
                raise ConflictError(
                    f"A leader has an appointment on {when:%A %-d %B %Y} at "
                    f"{when:%-I:%M %p}, when this group meets",
                    code="LEADER_BOOKED",
                )

    # -- running a meeting ------------------------------------------------

    def meeting(
        self, group_id: str, session_id: str, *, lock: bool = False
    ) -> tuple[GroupRow, dict[str, str], GroupSessionRow]:
        """The group, its leaders and one of its meetings, when the caller may run it; else 404."""
        group, leaders = self.open(group_id)
        row = self.repo.session_of(group.id, session_id, lock=lock)
        if row is None:
            raise NotFoundError("Group session not found", code="GROUP_SESSION_NOT_FOUND")
        return group, leaders, row

    def roll(
        self, group_id: str, row: GroupSessionRow, leaders: dict[str, str]
    ) -> list[Attendance]:
        """Each active member with their mark (None when unmarked), then the marked who left.

        A closed meeting is its marks alone: who joined the group later was never in it.
        """
        marks = self.repo.attendance(row.id, leaders)
        if row.status not in OPEN_STATUSES:
            return sorted(marks.values(), key=lambda a: a.name)
        active = [m for m in self.repo.members(group_id, leaders) if m.status == "active"]
        roll = [
            marks.pop(m.patient_id, Attendance(m.patient_id, m.name, None, None, None))
            for m in active
        ]
        return roll + sorted(marks.values(), key=lambda a: a.name)

    def start(self, group_id: str, session_id: str) -> bool:
        """Scheduled to in progress; False when it already was."""
        _, _, row = self.meeting(group_id, session_id, lock=True)
        if row.status not in OPEN_STATUSES:
            raise ConflictError(f"This session is {row.status}", code="SESSION_NOT_SCHEDULED")
        if row.status == "in_progress":
            return False
        row.status = "in_progress"
        self.session.flush()
        return True

    def mark(
        self, group_id: str, session_id: str, patient_id: str, status: str, now: datetime
    ) -> bool:
        """Set one member's mark; False when it already was (a second Late keeps its time)."""
        group, leaders, row = self.meeting(group_id, session_id, lock=True)
        self._require_open(row)
        roll = {a.patient_id: a for a in self.roll(group.id, row, leaders)}
        before = roll.get(patient_id)
        if before is None:
            raise NotFoundError("This client is not in the group", code="NOT_A_MEMBER")
        if before.status == status:
            return False
        self._write_mark(row.id, patient_id, leaders, status, now)
        return True

    def everyone_here(self, group_id: str, session_id: str, now: datetime) -> list[str]:
        """Mark present every active member without a mark; returns them. Never overwrites."""
        group, leaders, row = self.meeting(group_id, session_id, lock=True)
        self._require_open(row)
        unmarked = [a.patient_id for a in self.roll(group.id, row, leaders) if a.status is None]
        for patient_id in unmarked:
            self._write_mark(row.id, patient_id, leaders, "present", now)
        return unmarked

    def end_meeting(self, group_id: str, session_id: str) -> bool:
        """In progress to ended, False when it already was; 409 naming each member unmarked."""
        group, leaders, row = self.meeting(group_id, session_id, lock=True)
        if row.status == "ended":
            return False
        if row.status != "in_progress":
            raise ConflictError("Start the session first", code="SESSION_NOT_STARTED")
        unmarked = [a for a in self.roll(group.id, row, leaders) if a.status is None]
        if unmarked:
            raise ConflictError(
                "Mark who came before ending: " + ", ".join(a.name for a in unmarked),
                code="ATTENDANCE_INCOMPLETE",
                details={
                    "unmarked": [{"patient_id": a.patient_id, "name": a.name} for a in unmarked]
                },
            )
        row.status = "ended"
        self.session.flush()
        return True

    def _write_mark(
        self, session_id: str, patient_id: str, leaders: dict[str, str], status: str, now: datetime
    ) -> None:
        held = live_grants(self.session, list(leaders), patient_id)
        writer = next((leader for leader in leaders if leader in held), None)
        if writer is None:
            raise ConflictError(
                "No leader of this group has access to this client", code="NO_LEADER_ACCESS"
            )
        self.repo.set_mark(
            session_id,
            patient_id,
            writer,
            status=status,
            arrived_at=now if status == "late" else None,
            excused_source="clinician" if status == "excused" else None,
            marked_by=self.user.id,
            marked_at=now,
        )

    # -- checks -----------------------------------------------------------

    def _leaders(self, ids: Iterable[uuid.UUID]) -> dict[str, str]:
        members = set(practice_clinicians(self.session, self.schema))
        leaders: dict[str, str] = {}
        for user_id in map(str, ids):
            if user_id not in members:
                raise UnprocessableEntityError(
                    "A leader must be a clinician in this practice", code="NOT_A_CLINICIAN"
                )
            leaders.setdefault(user_id, "co_lead" if leaders else "lead")
        return leaders

    def _group_fee(self) -> int:
        fee = self.session.execute(
            select(AppointmentTypeRow.default_fee_cents)
            .where(
                AppointmentTypeRow.user_id == self.user.id,
                AppointmentTypeRow.cpt == GROUP_SERVICE_CODE,
                AppointmentTypeRow.default_fee_cents.is_not(None),
            )
            .order_by(AppointmentTypeRow.name)
            .limit(1)
        ).scalar_one_or_none()
        return fee or 0

    @staticmethod
    def _check_dates(group: GroupRow) -> None:
        if group.ends_on is not None and group.ends_on < group.starts_on:
            raise UnprocessableEntityError(
                "The last date is before the first", code="ENDS_BEFORE_START"
            )

    @staticmethod
    def _require_open(row: GroupSessionRow) -> None:
        if row.status not in OPEN_STATUSES:
            raise ConflictError(f"This session is {row.status}", code="SESSION_CLOSED")

    @staticmethod
    def _require_active(group: GroupRow) -> None:
        if group.status != "active":
            raise ConflictError("This group has ended", code="GROUP_ENDED")


def _first_clash(ahead: list[Meeting], booked: list[tuple[datetime, datetime]]) -> Meeting | None:
    for meeting in ahead:
        if any(start < meeting.end_at and end > meeting.start_at for start, end in booked):
            return meeting
    return None


def meeting_led_by(
    session: Session, user_id: str, start: datetime, end: datetime
) -> datetime | None:
    """Start of a live meeting of an active group *user_id* leads, overlapping ``[start, end)``."""
    repo = GroupRepository(session)
    for group in repo.list_groups(user_id):
        if group.status != "active":
            continue
        cancelled = repo.cancelled_starts(group.id)
        zone = clinician_zone(session, group.created_by)
        for meeting in meetings(weekly(group), zone, start, end):
            if meeting.start_at not in cancelled:
                return meeting.start_at
    return None
