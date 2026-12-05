# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Group sessions: a group, its leaders and members, each weekly session and who came.

``group_sessions`` holds the leader's shared summary and has no ``patient_id``:
a member's own part lives on their ``therapy_sessions`` row and note. Its row
policy is ``rls_group_session_access`` (the group's leaders and the practice's
admins). ``groups`` and ``group_leaders`` are not row-scoped: names, times and
who leads, no clinical text. Imported by ``app.db.models`` so the tables are on
``Base``.
"""

from __future__ import annotations

from datetime import date, datetime, time  # noqa: TC003 — SQLAlchemy reads Mapped[...] at runtime

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, _sql_in_list

GROUP_KINDS = ("therapy", "education", "skills")
GROUP_PLACES = ("in_person", "video")
NOTE_SHAPES = ("summary_and_member_note", "summary_and_attendance")
GROUP_STATUSES = ("active", "ended")
LEADER_ROLES = ("lead", "co_lead")
MEMBERSHIP_STATUSES = ("active", "waitlisted", "left")
SESSION_STATUSES = ("scheduled", "in_progress", "ended", "cancelled")
SUMMARY_STATUSES = ("draft", "signed")
ATTENDANCE_STATUSES = ("present", "late", "absent", "excused")
EXCUSED_SOURCES = ("portal", "clinician")


class GroupRow(Base):
    """A group set up once: what it is, where and when it meets each week."""

    __tablename__ = "groups"
    __table_args__ = (
        CheckConstraint(f"kind IN ({_sql_in_list(GROUP_KINDS)})", name="ck_groups_kind"),
        CheckConstraint(f"place IN ({_sql_in_list(GROUP_PLACES)})", name="ck_groups_place"),
        CheckConstraint(
            f"note_shape IN ({_sql_in_list(NOTE_SHAPES)})", name="ck_groups_note_shape"
        ),
        CheckConstraint(f"status IN ({_sql_in_list(GROUP_STATUSES)})", name="ck_groups_status"),
        CheckConstraint("capacity > 0", name="ck_groups_capacity"),
        CheckConstraint("fee_cents >= 0", name="ck_groups_fee"),
        CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_groups_weekday"),
        CheckConstraint("duration_minutes > 0", name="ck_groups_duration"),
        CheckConstraint("ends_on IS NULL OR ends_on >= starts_on", name="ck_groups_dates"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    capacity: Mapped[int] = mapped_column(Integer, nullable=False)
    fee_cents: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    place: Mapped[str] = mapped_column(String(20), nullable=False)
    room: Mapped[str | None] = mapped_column(Text)
    video_link: Mapped[str | None] = mapped_column(Text)
    # 0 is Monday, as Python's ``date.weekday()`` counts.
    weekday: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    start_time: Mapped[time] = mapped_column(Time, nullable=False)
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    starts_on: Mapped[date] = mapped_column(Date, nullable=False)
    ends_on: Mapped[date | None] = mapped_column(Date)
    note_shape: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default=text("'active'"))
    created_by: Mapped[str] = mapped_column(Uuid(as_uuid=False), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class GroupLeaderRow(Base):
    """A clinician who leads a group. Leading is what lets them read its sessions."""

    __tablename__ = "group_leaders"
    __table_args__ = (
        CheckConstraint(f"role IN ({_sql_in_list(LEADER_ROLES)})", name="ck_group_leaders_role"),
    )

    group_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, index=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False)


class GroupMembershipRow(Base):
    """A client in a group, waiting for a place, or gone. One live row per client and group."""

    __tablename__ = "group_memberships"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({_sql_in_list(MEMBERSHIP_STATUSES)})",
            name="ck_group_memberships_status",
        ),
        CheckConstraint(
            "(status = 'waitlisted') = (waitlist_position IS NOT NULL)",
            name="ck_group_memberships_waitlist_position",
        ),
        CheckConstraint(
            "(status = 'left') = (left_at IS NOT NULL)", name="ck_group_memberships_left_at"
        ),
        CheckConstraint("fee_override_cents >= 0", name="ck_group_memberships_fee_override"),
        Index(
            "uq_group_memberships_live",
            "group_id",
            "patient_id",
            unique=True,
            postgresql_where=text("status <> 'left'"),
        ),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    group_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("groups.id", ondelete="CASCADE"), nullable=False
    )
    patient_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("patients.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    waitlist_position: Mapped[int | None] = mapped_column(Integer)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    left_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fee_override_cents: Mapped[int | None] = mapped_column(Integer)


class GroupSessionRow(Base):
    """One meeting of a group, with the shared summary the leader signs.

    Never holds a member's words or a recording: chart exports and the
    transcript viewer read ``therapy_sessions``, so a member's part goes there.
    """

    __tablename__ = "group_sessions"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({_sql_in_list(SESSION_STATUSES)})", name="ck_group_sessions_status"
        ),
        CheckConstraint(
            f"summary_status IN ({_sql_in_list(SUMMARY_STATUSES)})",
            name="ck_group_sessions_summary_status",
        ),
        CheckConstraint(
            "(summary_status = 'signed') = (signed_at IS NOT NULL)",
            name="ck_group_sessions_signed_at",
        ),
        CheckConstraint("end_at > start_at", name="ck_group_sessions_times"),
        UniqueConstraint("group_id", "start_at", name="uq_group_sessions_group_start"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    # No cascade: ending a group is a status, and a signed summary outlives it.
    group_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("groups.id"), nullable=False
    )
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'scheduled'")
    )
    summary_topics: Mapped[str | None] = mapped_column(Text)
    summary_exercises: Mapped[str | None] = mapped_column(Text)
    summary_plan: Mapped[str | None] = mapped_column(Text)
    summary_status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'draft'")
    )
    signed_by: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GroupAttendanceRow(Base):
    """Whether one member came to one session. Absent and excused rows are the absence record."""

    __tablename__ = "group_attendance"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({_sql_in_list(ATTENDANCE_STATUSES)})",
            name="ck_group_attendance_status",
        ),
        CheckConstraint(
            f"excused_source IS NULL OR (status = 'excused' AND excused_source IN "
            f"({_sql_in_list(EXCUSED_SOURCES)}))",
            name="ck_group_attendance_excused_source",
        ),
    )

    group_session_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("group_sessions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    patient_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("patients.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    arrived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    excused_source: Mapped[str | None] = mapped_column(String(20))
    # NULL when the client excused themselves in the portal.
    marked_by: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    marked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
