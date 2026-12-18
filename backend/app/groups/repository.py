# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Rows of the group tables, read and written as the group's leaders where a member is involved.

``group_memberships`` and ``group_attendance`` are row-scoped by the client's
grant. An admin running a group need not treat its members, so every read of
those rows is made as each leader in turn and joined up, and every write as
the first leader it reaches. Leaders hold a grant on each member because adding
a member gives them one (:mod:`app.groups.service`).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.dialects.postgresql import insert

from ..db import read_once_as
from ..db.group_session_models import (
    GroupAttendanceRow,
    GroupLeaderRow,
    GroupMembershipRow,
    GroupRow,
    GroupSessionRow,
)
from ..db.models import PatientRow, TherapySessionRow
from ..repositories.postgres.patient_clinicians import as_clinician

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from datetime import datetime

    from sqlalchemy import Executable, Row, Select
    from sqlalchemy.orm import Session

    from .schedule import Meeting

LIVE = ("active", "waitlisted")
ATTENDED = ("present", "late")


@dataclass(frozen=True)
class Member:
    id: str
    patient_id: str
    name: str
    status: str
    waitlist_position: int | None
    joined_at: datetime


@dataclass(frozen=True)
class Mark:
    patient_id: str
    start_at: datetime
    status: str


@dataclass(frozen=True)
class MemberMark:
    session_id: str
    start_at: datetime
    end_at: datetime
    status: str


@dataclass(frozen=True)
class Came:
    session_id: str
    patient_id: str
    name: str
    signed: bool


@dataclass(frozen=True)
class Attendance:
    patient_id: str
    name: str
    status: str | None
    arrived_at: datetime | None
    excused_source: str | None
    first: str = ""
    last: str = ""
    preferred: str | None = None


class GroupRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, group_id: str, *, lock: bool = False) -> GroupRow | None:
        statement = select(GroupRow).where(GroupRow.id == group_id)
        if lock:
            statement = statement.with_for_update()
        return self.session.execute(statement).scalar_one_or_none()

    def list_groups(self, leader_id: str | None) -> Sequence[GroupRow]:
        """Every group, or only those *leader_id* leads; by name."""
        statement = select(GroupRow).order_by(func.lower(GroupRow.name))
        if leader_id is not None:
            statement = statement.where(GroupRow.id.in_(self._led_by(leader_id)))
        return self.session.execute(statement).scalars().all()

    def _led_by(self, user_id: str) -> Select[tuple[str]]:
        return select(GroupLeaderRow.group_id).where(GroupLeaderRow.user_id == user_id)

    def leaders(self, group_id: str) -> dict[str, str]:
        """Leader user id to role, the lead first."""
        rows = self.session.execute(
            select(GroupLeaderRow.user_id, GroupLeaderRow.role)
            .where(GroupLeaderRow.group_id == group_id)
            .order_by(GroupLeaderRow.role.desc(), GroupLeaderRow.user_id)
        ).all()
        return {str(user_id): role for user_id, role in rows}

    def set_leaders(self, group_id: str, leaders: dict[str, str]) -> None:
        self.session.execute(delete(GroupLeaderRow).where(GroupLeaderRow.group_id == group_id))
        self.session.add_all(
            GroupLeaderRow(group_id=group_id, user_id=user_id, role=role)
            for user_id, role in leaders.items()
        )
        self.session.flush()

    def other_groups_with(self, leader_id: str, patient_id: str, group_id: str) -> list[str]:
        """Other live groups *leader_id* leads where the client is a live member, by id."""
        statement = (
            select(GroupMembershipRow.group_id)
            .join(GroupRow, GroupRow.id == GroupMembershipRow.group_id)
            .where(
                GroupMembershipRow.patient_id == patient_id,
                GroupMembershipRow.status.in_(LIVE),
                GroupMembershipRow.group_id != group_id,
                GroupMembershipRow.group_id.in_(self._led_by(leader_id)),
                GroupRow.status == "active",
            )
        )
        rows = read_once_as(
            self.session, principal="app.current_user_id", value=leader_id, statement=statement
        )
        return sorted(str(row[0]) for row in rows)

    def other_groups_came_to(self, leader_id: str, patient_id: str, group_id: str) -> list[str]:
        """Other groups *leader_id* leads, ended or not, with a meeting the client came to."""
        statement = (
            select(GroupSessionRow.group_id)
            .join(GroupAttendanceRow, GroupAttendanceRow.group_session_id == GroupSessionRow.id)
            .where(
                GroupAttendanceRow.patient_id == patient_id,
                GroupAttendanceRow.status.in_(ATTENDED),
                GroupSessionRow.status != "cancelled",
                GroupSessionRow.group_id != group_id,
                GroupSessionRow.group_id.in_(self._led_by(leader_id)),
            )
            .distinct()
        )
        rows = read_once_as(
            self.session, principal="app.current_user_id", value=leader_id, statement=statement
        )
        return sorted(str(row[0]) for row in rows)

    def members(self, group_id: str, leader_ids: Iterable[str]) -> list[Member]:
        """The group's live members, as its leaders see them: active by join, then the waitlist."""
        statement = (
            select(
                GroupMembershipRow.id,
                GroupMembershipRow.patient_id,
                PatientRow.preferred_name,
                PatientRow.first_name,
                PatientRow.last_name,
                GroupMembershipRow.status,
                GroupMembershipRow.waitlist_position,
                GroupMembershipRow.joined_at,
            )
            .join(PatientRow, PatientRow.id == GroupMembershipRow.patient_id)
            .where(GroupMembershipRow.group_id == group_id, GroupMembershipRow.status.in_(LIVE))
        )
        found: dict[str, Member] = {}
        for row in self._read_as(leader_ids, statement):
            first = row[2] or row[3]
            found[str(row[0])] = Member(
                str(row[0]), str(row[1]), f"{first} {row[4]}", row[5], row[6], row[7]
            )
        return sorted(
            found.values(),
            key=lambda m: (m.status != "active", m.waitlist_position or 0, m.joined_at),
        )

    def add_member(
        self,
        group_id: str,
        patient_id: str,
        status: str,
        waitlist_position: int | None,
        now: datetime,
    ) -> None:
        """Insert as the caller, who must hold a grant on the client."""
        self.session.add(
            GroupMembershipRow(
                id=str(uuid.uuid4()),
                group_id=group_id,
                patient_id=patient_id,
                status=status,
                waitlist_position=waitlist_position,
                joined_at=now,
            )
        )
        self.session.flush()

    def set_member(self, membership_id: str, leader_ids: Iterable[str], **values: object) -> bool:
        """Change one membership, written as the first leader who can see it."""
        statement = (
            update(GroupMembershipRow)
            .where(GroupMembershipRow.id == membership_id)
            .values(**values)
            .returning(GroupMembershipRow.id)
        )
        return any(as_clinician(self.session, leader, statement) for leader in leader_ids)

    def materialise(self, group_id: str, meetings: Iterable[Meeting]) -> None:
        """One ``group_sessions`` row per meeting; a meeting already written is left as it is."""
        values = [
            {
                "id": str(uuid.uuid4()),
                "group_id": group_id,
                "start_at": m.start_at,
                "end_at": m.end_at,
            }
            for m in meetings
        ]
        if values:
            self.session.execute(
                insert(GroupSessionRow)
                .values(values)
                .on_conflict_do_nothing(constraint="uq_group_sessions_group_start")
            )

    def drop_unstarted(self, group_id: str, leader_ids: Iterable[str], now: datetime) -> None:
        """Delete meetings not yet started that hold nothing but excuses: no other mark, note
        or summary. An excuse goes with its meeting, so a moved time can be excused again."""
        ids = (
            self.session.execute(
                select(GroupSessionRow.id).where(
                    GroupSessionRow.group_id == group_id,
                    GroupSessionRow.start_at > now,
                    GroupSessionRow.status == "scheduled",
                    GroupSessionRow.summary_topics.is_(None),
                    GroupSessionRow.summary_exercises.is_(None),
                    GroupSessionRow.summary_plan.is_(None),
                    GroupSessionRow.signed_at.is_(None),
                )
            )
            .scalars()
            .all()
        )
        if not ids:
            return
        leaders = list(leader_ids)
        holding = (
            select(GroupAttendanceRow.group_session_id).where(
                GroupAttendanceRow.group_session_id.in_(ids),
                GroupAttendanceRow.status != "excused",
            ),
            select(TherapySessionRow.group_session_id).where(
                TherapySessionRow.group_session_id.in_(ids)
            ),
        )
        used = {str(row[0]) for statement in holding for row in self._read_as(leaders, statement)}
        unused = [i for i in ids if str(i) not in used]
        if unused:
            self.session.execute(delete(GroupSessionRow).where(GroupSessionRow.id.in_(unused)))

    def sessions(
        self, group_ids: Iterable[str], start: datetime | None, end: datetime | None
    ) -> Sequence[GroupSessionRow]:
        statement = select(GroupSessionRow).where(GroupSessionRow.group_id.in_(list(group_ids)))
        if start is not None:
            statement = statement.where(GroupSessionRow.end_at > start)
        if end is not None:
            statement = statement.where(GroupSessionRow.start_at < end)
        return self.session.execute(statement.order_by(GroupSessionRow.start_at)).scalars().all()

    def session_of(
        self, group_id: str, session_id: str, *, lock: bool = False
    ) -> GroupSessionRow | None:
        statement = select(GroupSessionRow).where(
            GroupSessionRow.id == session_id, GroupSessionRow.group_id == group_id
        )
        if lock:
            statement = statement.with_for_update()
        return self.session.execute(statement).scalar_one_or_none()

    def attendance(self, session_id: str, leader_ids: Iterable[str]) -> dict[str, Attendance]:
        """Each mark on one session by client, as the leaders see it."""
        statement = (
            select(
                GroupAttendanceRow.patient_id,
                PatientRow.preferred_name,
                PatientRow.first_name,
                PatientRow.last_name,
                GroupAttendanceRow.status,
                GroupAttendanceRow.arrived_at,
                GroupAttendanceRow.excused_source,
            )
            .join(PatientRow, PatientRow.id == GroupAttendanceRow.patient_id)
            .where(GroupAttendanceRow.group_session_id == session_id)
        )
        return {
            str(row[0]): Attendance(
                str(row[0]),
                f"{row[1] or row[2]} {row[3]}",
                status=row[4],
                arrived_at=row[5],
                excused_source=row[6],
                first=row[2],
                last=row[3],
                preferred=row[1],
            )
            for row in self._read_as(leader_ids, statement)
        }

    def set_mark(self, session_id: str, patient_id: str, writer: str, **values: object) -> None:
        """Write one member's mark, replacing any, as *writer*, who must hold a grant on them."""
        statement = (
            insert(GroupAttendanceRow)
            .values(group_session_id=session_id, patient_id=patient_id, **values)
            .on_conflict_do_update(
                index_elements=[GroupAttendanceRow.group_session_id, GroupAttendanceRow.patient_id],
                set_=values,
            )
            .returning(GroupAttendanceRow.patient_id)
        )
        as_clinician(self.session, writer, statement)

    def cancelled_starts(self, group_id: str) -> set[datetime]:
        rows = self.session.execute(
            select(GroupSessionRow.start_at).where(
                GroupSessionRow.group_id == group_id, GroupSessionRow.status == "cancelled"
            )
        ).scalars()
        return set(rows)

    def came(self, group_id: str, leader_ids: Iterable[str]) -> list[Came]:
        """Who came to each meeting not cancelled, and whether their note is signed."""
        signed = exists().where(
            TherapySessionRow.group_session_id == GroupAttendanceRow.group_session_id,
            TherapySessionRow.patient_id == GroupAttendanceRow.patient_id,
        )
        statement = (
            select(
                GroupAttendanceRow.group_session_id,
                GroupAttendanceRow.patient_id,
                PatientRow.preferred_name,
                PatientRow.first_name,
                PatientRow.last_name,
                signed,
            )
            .join(GroupSessionRow, GroupSessionRow.id == GroupAttendanceRow.group_session_id)
            .join(PatientRow, PatientRow.id == GroupAttendanceRow.patient_id)
            .where(
                GroupSessionRow.group_id == group_id,
                GroupSessionRow.status != "cancelled",
                GroupAttendanceRow.status.in_(ATTENDED),
            )
        )
        found = {
            (str(row[0]), str(row[1])): Came(
                str(row[0]), str(row[1]), f"{row[2] or row[3]} {row[4]}", row[5]
            )
            for row in self._read_as(leader_ids, statement)
        }
        return list(found.values())

    def marks(self, session_ids: Sequence[str], leader_ids: Iterable[str]) -> list[Mark]:
        """Attendance on these sessions, as the leaders see it, oldest first."""
        if not session_ids:
            return []
        statement = (
            select(
                GroupAttendanceRow.group_session_id,
                GroupAttendanceRow.patient_id,
                GroupSessionRow.start_at,
                GroupAttendanceRow.status,
            )
            .join(GroupSessionRow, GroupSessionRow.id == GroupAttendanceRow.group_session_id)
            .where(GroupAttendanceRow.group_session_id.in_(list(session_ids)))
        )
        found = {
            (str(row[0]), str(row[1])): Mark(str(row[1]), row[2], row[3])
            for row in self._read_as(leader_ids, statement)
        }
        return sorted(found.values(), key=lambda m: m.start_at)

    def member_marks(
        self, group_id: str, patient_id: str, leader_ids: Iterable[str]
    ) -> list[MemberMark]:
        """One client's marks in one group, as the leaders see them, oldest first."""
        statement = (
            select(
                GroupSessionRow.id,
                GroupSessionRow.start_at,
                GroupSessionRow.end_at,
                GroupAttendanceRow.status,
            )
            .join(GroupSessionRow, GroupSessionRow.id == GroupAttendanceRow.group_session_id)
            .where(
                GroupSessionRow.group_id == group_id,
                GroupAttendanceRow.patient_id == patient_id,
            )
        )
        found = {
            str(row[0]): MemberMark(str(row[0]), row[1], row[2], row[3])
            for row in self._read_as(leader_ids, statement)
        }
        return sorted(found.values(), key=lambda m: m.start_at)

    def meetings_as(
        self, group_id: str, leader_ids: Iterable[str], start: datetime, end: datetime
    ) -> dict[datetime, tuple[str, str]]:
        """Meetings written for ``[start, end)`` by start, as (id, status), read as the leaders."""
        statement = select(
            GroupSessionRow.start_at, GroupSessionRow.id, GroupSessionRow.status
        ).where(
            GroupSessionRow.group_id == group_id,
            GroupSessionRow.end_at > start,
            GroupSessionRow.start_at < end,
        )
        return {row[0]: (str(row[1]), row[2]) for row in self._read_as(leader_ids, statement)}

    def _read_as(self, leader_ids: Iterable[str], statement: Executable) -> list[Row[Any]]:
        rows: list[Row[Any]] = []
        for leader in leader_ids:
            rows.extend(
                read_once_as(
                    self.session, principal="app.current_user_id", value=leader, statement=statement
                )
            )
        return rows
