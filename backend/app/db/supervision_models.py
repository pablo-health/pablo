# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Supervision inside the practice: who supervises whom, and notes awaiting co-signature.

Imported by ``app.db.models`` so the tables are on ``Base``. See
:mod:`app.supervision` for the rules.
"""

from __future__ import annotations

from datetime import date, datetime  # noqa: TC003 — SQLAlchemy reads Mapped[...] at runtime

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


class SupervisionPairingRow(Base):
    """A supervisor and a supervisee, from ``starts_on`` through ``ends_on`` (open when null).

    Not row-scoped, like ``practice_admins``: the owner or an admin who records
    a pairing reads every row, and a note's author is checked against theirs.
    ``ended_at`` is when someone ended it early; the dates stay as recorded.
    """

    __tablename__ = "supervision_pairings"
    __table_args__ = (
        CheckConstraint(
            "supervisor_user_id <> supervisee_user_id",
            name="ck_supervision_pairings_two_people",
        ),
        CheckConstraint(
            "ends_on IS NULL OR ends_on >= starts_on",
            name="ck_supervision_pairings_dates",
        ),
        Index("ix_supervision_pairings_supervisee", "supervisee_user_id"),
        Index("ix_supervision_pairings_supervisor", "supervisor_user_id"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    supervisor_user_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), nullable=False)
    supervisee_user_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), nullable=False)
    starts_on: Mapped[date] = mapped_column(Date, nullable=False)
    ends_on: Mapped[date | None] = mapped_column(Date)
    created_by: Mapped[str] = mapped_column(Uuid(as_uuid=False), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_by: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NoteCosignRow(Base):
    """Where a supervisee's signed note stands with their supervisor.

    One row per note (``note_id``). ``awaiting``: in the supervisor's queue. ``returned``:
    sent back with ``comment``; the author answers with an addendum and
    resubmits. ``cosigned``: the co-signature is the ``cosign`` row in
    ``note_signatures``. Readable exactly when the note is (a note child).
    """

    __tablename__ = "note_cosigns"
    __table_args__ = (
        CheckConstraint(
            "state IN ('awaiting', 'returned', 'cosigned')",
            name="ck_note_cosigns_state",
        ),
        UniqueConstraint("note_id", name="uq_note_cosigns_note"),
        Index("ix_note_cosigns_supervisor_state", "supervisor_user_id", "state"),
    )

    # An ``id`` key, not ``note_id``: the row-policy planner visits only tables with one.
    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    note_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("notes.id", ondelete="CASCADE"), nullable=False
    )
    pairing_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), nullable=False)
    supervisor_user_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    comment: Mapped[str | None] = mapped_column(Text)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
