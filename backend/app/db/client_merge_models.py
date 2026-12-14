# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The merge ledger: one row per merge of two client records, and what it moved.

``client_merge_moves`` holds the old values the owner's undo needs, so it is
pruned once undo has closed (``app.jobs.client_merge_prune``); the header row
stays. Row policies come from ``rls_inference.client_merge``. Imported by
``app.db.models`` so the tables are on ``Base``.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 — SQLAlchemy reads Mapped[...] at runtime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, _sql_in_list

MERGE_STATES = ("done", "undone")
UNDO_CLOSED_REASONS = ("claim_submitted",)
MOVE_KINDS = ("moved", "updated", "deleted", "inserted")


class ClientMergeRow(Base):
    """One merge: the record that stayed, the one merged into it, and both before."""

    __tablename__ = "client_merges"
    __table_args__ = (
        CheckConstraint(f"state IN ({_sql_in_list(MERGE_STATES)})", name="ck_client_merges_state"),
        CheckConstraint(
            f"undo_closed_reason IS NULL OR undo_closed_reason IN "
            f"({_sql_in_list(UNDO_CLOSED_REASONS)})",
            name="ck_client_merges_undo_closed_reason",
        ),
        CheckConstraint("survivor_id <> merged_id", name="ck_client_merges_two_records"),
        # A record is merged away at most once at a time; an undone merge frees it.
        Index(
            "ux_client_merges_merged_done",
            "merged_id",
            unique=True,
            postgresql_where=text("state = 'done'"),
        ),
        Index("ix_client_merges_survivor", "survivor_id"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    survivor_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("patients.id", ondelete="CASCADE"), nullable=False
    )
    merged_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("patients.id", ondelete="CASCADE"), nullable=False
    )
    merged_by: Mapped[str] = mapped_column(Uuid(as_uuid=False), nullable=False)
    merged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    survivor_before: Mapped[dict] = mapped_column(JSONB, nullable=False)
    merged_before: Mapped[dict] = mapped_column(JSONB, nullable=False)
    survivor_after: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    #: field name -> 'survivor' or 'merged': which record each kept value came from.
    field_sources: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    state: Mapped[str] = mapped_column(String(8), nullable=False)
    #: True only inside the transaction that is moving rows; the RLS move arm reads it.
    moving: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    undo_closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    undo_closed_reason: Mapped[str | None] = mapped_column(String(32))
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    undone_by: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))


class ClientMergeMoveRow(Base):
    """One row the merge changed, with what it held before, in the order it was changed."""

    __tablename__ = "client_merge_moves"
    __table_args__ = (
        CheckConstraint(f"kind IN ({_sql_in_list(MOVE_KINDS)})", name="ck_client_merge_moves_kind"),
        UniqueConstraint("merge_id", "seq", name="uq_client_merge_moves_seq"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    merge_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("client_merges.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    table_name: Mapped[str] = mapped_column(String(63), nullable=False)
    pk: Mapped[dict] = mapped_column(JSONB, nullable=False)
    column_name: Mapped[str] = mapped_column(String(63), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    #: The old values, or the whole row for a deleted one.
    before: Mapped[dict | None] = mapped_column(JSONB)
    #: What an update wrote, so undo restores only values nobody has edited since.
    after: Mapped[dict | None] = mapped_column(JSONB)
