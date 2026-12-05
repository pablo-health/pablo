# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""group sessions: groups, leaders, memberships, weekly sessions, attendance

Five tables, a ``group_session_id`` on ``therapy_sessions`` and
``patient_charges``, the ``missed_session_fee`` charge kind and
``scheduling_policy.missed_session_fee_cents``. Additive, and a no-op over a
schema built from the template. Row-level security comes from the template
pass after the chain.

Revision ID: 56ef301fe4ee
Revises: c3f8a1d6e924
Create Date: 2026-12-04
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "56ef301fe4ee"
down_revision: str | Sequence[str] | None = "c3f8a1d6e924"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = sa.Uuid(as_uuid=False)
_TS = sa.DateTime(timezone=True)

_CHARGE_KINDS = (
    "session",
    "copay",
    "payment",
    "patient_resp",
    "contractual_adjustment",
    "write_off",
    "credit",
)


def _set_charge_kinds(kinds: tuple[str, ...]) -> None:
    listed = ", ".join(f"'{kind}'" for kind in kinds)
    op.execute("ALTER TABLE patient_charges DROP CONSTRAINT IF EXISTS ck_patient_charges_kind")
    op.execute(
        "ALTER TABLE patient_charges ADD CONSTRAINT ck_patient_charges_kind "
        f"CHECK (kind IN ({listed}))"
    )


def upgrade() -> None:
    op.create_table(
        "groups",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("capacity", sa.Integer(), nullable=False),
        sa.Column("fee_cents", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("place", sa.String(20), nullable=False),
        sa.Column("room", sa.Text(), nullable=True),
        sa.Column("video_link", sa.Text(), nullable=True),
        sa.Column("weekday", sa.SmallInteger(), nullable=False),
        sa.Column("start_time", sa.Time(), nullable=False),
        sa.Column("duration_minutes", sa.Integer(), nullable=False),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=True),
        sa.Column("note_shape", sa.String(30), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default=sa.text("'active'")),
        sa.Column("created_by", _UUID, nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.CheckConstraint("kind IN ('therapy', 'education', 'skills')", name="ck_groups_kind"),
        sa.CheckConstraint("place IN ('in_person', 'video')", name="ck_groups_place"),
        sa.CheckConstraint(
            "note_shape IN ('summary_and_member_note', 'summary_and_attendance')",
            name="ck_groups_note_shape",
        ),
        sa.CheckConstraint("status IN ('active', 'ended')", name="ck_groups_status"),
        sa.CheckConstraint("capacity > 0", name="ck_groups_capacity"),
        sa.CheckConstraint("fee_cents >= 0", name="ck_groups_fee"),
        sa.CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_groups_weekday"),
        sa.CheckConstraint("duration_minutes > 0", name="ck_groups_duration"),
        sa.CheckConstraint("ends_on IS NULL OR ends_on >= starts_on", name="ck_groups_dates"),
        if_not_exists=True,
    )
    op.create_table(
        "group_leaders",
        sa.Column(
            "group_id",
            _UUID,
            sa.ForeignKey("groups.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("user_id", _UUID, primary_key=True),
        sa.Column("role", sa.String(20), nullable=False),
        sa.CheckConstraint("role IN ('lead', 'co_lead')", name="ck_group_leaders_role"),
        if_not_exists=True,
    )
    op.create_index("ix_group_leaders_user_id", "group_leaders", ["user_id"], if_not_exists=True)
    op.create_table(
        "group_memberships",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column(
            "group_id", _UUID, sa.ForeignKey("groups.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "patient_id", _UUID, sa.ForeignKey("patients.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("waitlist_position", sa.Integer(), nullable=True),
        sa.Column("joined_at", _TS, nullable=False),
        sa.Column("left_at", _TS, nullable=True),
        sa.Column("fee_override_cents", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "status IN ('active', 'waitlisted', 'left')", name="ck_group_memberships_status"
        ),
        sa.CheckConstraint(
            "(status = 'waitlisted') = (waitlist_position IS NOT NULL)",
            name="ck_group_memberships_waitlist_position",
        ),
        sa.CheckConstraint(
            "(status = 'left') = (left_at IS NOT NULL)", name="ck_group_memberships_left_at"
        ),
        sa.CheckConstraint("fee_override_cents >= 0", name="ck_group_memberships_fee_override"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_group_memberships_patient_id", "group_memberships", ["patient_id"], if_not_exists=True
    )
    op.create_index(
        "uq_group_memberships_live",
        "group_memberships",
        ["group_id", "patient_id"],
        unique=True,
        postgresql_where=sa.text("status <> 'left'"),
        if_not_exists=True,
    )
    op.create_table(
        "group_sessions",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("group_id", _UUID, sa.ForeignKey("groups.id"), nullable=False),
        sa.Column("start_at", _TS, nullable=False),
        sa.Column("end_at", _TS, nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default=sa.text("'scheduled'")),
        sa.Column("summary_topics", sa.Text(), nullable=True),
        sa.Column("summary_exercises", sa.Text(), nullable=True),
        sa.Column("summary_plan", sa.Text(), nullable=True),
        sa.Column(
            "summary_status", sa.String(20), nullable=False, server_default=sa.text("'draft'")
        ),
        sa.Column("signed_by", _UUID, nullable=True),
        sa.Column("signed_at", _TS, nullable=True),
        sa.CheckConstraint(
            "status IN ('scheduled', 'in_progress', 'ended', 'cancelled')",
            name="ck_group_sessions_status",
        ),
        sa.CheckConstraint(
            "summary_status IN ('draft', 'signed')", name="ck_group_sessions_summary_status"
        ),
        sa.CheckConstraint(
            "(summary_status = 'signed') = (signed_at IS NOT NULL)",
            name="ck_group_sessions_signed_at",
        ),
        sa.CheckConstraint("end_at > start_at", name="ck_group_sessions_times"),
        sa.UniqueConstraint("group_id", "start_at", name="uq_group_sessions_group_start"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_group_sessions_start_at", "group_sessions", ["start_at"], if_not_exists=True
    )
    op.create_table(
        "group_attendance",
        sa.Column(
            "group_session_id",
            _UUID,
            sa.ForeignKey("group_sessions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "patient_id",
            _UUID,
            sa.ForeignKey("patients.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("arrived_at", _TS, nullable=True),
        sa.Column("excused_source", sa.String(20), nullable=True),
        sa.Column("marked_by", _UUID, nullable=True),
        sa.Column("marked_at", _TS, nullable=False),
        sa.CheckConstraint(
            "status IN ('present', 'late', 'absent', 'excused')",
            name="ck_group_attendance_status",
        ),
        sa.CheckConstraint(
            "excused_source IS NULL OR (status = 'excused' AND excused_source IN "
            "('portal', 'clinician'))",
            name="ck_group_attendance_excused_source",
        ),
        if_not_exists=True,
    )
    op.create_index(
        "ix_group_attendance_patient_id", "group_attendance", ["patient_id"], if_not_exists=True
    )

    op.add_column(
        "therapy_sessions",
        sa.Column(
            "group_session_id",
            _UUID,
            sa.ForeignKey(
                "group_sessions.id",
                name="therapy_sessions_group_session_id_fkey",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        if_not_exists=True,
    )
    op.create_index(
        "ix_therapy_sessions_group_session_id",
        "therapy_sessions",
        ["group_session_id"],
        if_not_exists=True,
    )
    op.add_column(
        "patient_charges",
        sa.Column("group_session_id", _UUID, nullable=True),
        if_not_exists=True,
    )
    _set_charge_kinds((*_CHARGE_KINDS, "missed_session_fee"))
    op.add_column(
        "scheduling_policy",
        sa.Column("missed_session_fee_cents", sa.Integer(), nullable=True),
        if_not_exists=True,
    )
    op.execute(
        "ALTER TABLE scheduling_policy DROP CONSTRAINT IF EXISTS ck_scheduling_policy_missed_fee"
    )
    op.execute(
        "ALTER TABLE scheduling_policy ADD CONSTRAINT ck_scheduling_policy_missed_fee "
        "CHECK (missed_session_fee_cents >= 0)"
    )


def downgrade() -> None:
    op.drop_column("scheduling_policy", "missed_session_fee_cents")
    # Narrowing fails while a missed-session fee row exists: refusing beats
    # deleting a record of money.
    _set_charge_kinds(_CHARGE_KINDS)
    op.drop_column("patient_charges", "group_session_id")
    op.drop_index("ix_therapy_sessions_group_session_id", table_name="therapy_sessions")
    op.drop_column("therapy_sessions", "group_session_id")
    op.drop_table("group_attendance")
    op.drop_table("group_sessions")
    op.drop_table("group_memberships")
    op.drop_table("group_leaders")
    op.drop_table("groups")
