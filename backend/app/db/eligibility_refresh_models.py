# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The eligibility refresh: one run over the practice's clients, in passes.

A run is checked in passes (``app.claims.eligibility_refresh``); each pass is
one or more vendor batches, and each check a pass sends is one row in
``eligibility_refresh_checks``, which is what keeps a resumed pass from
sending an item twice. Imported by ``app.db.models`` so the tables are on
``Base``.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 — SQLAlchemy reads Mapped[...] at runtime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, _sql_in_list

RUN_STATUSES = ("queued", "running", "complete", "failed")
OPEN_RUN_STATUSES = ("queued", "running")
PASS_KINDS = ("primary", "carveout", "service_type", "recheck")
PASS_STATUSES = ("planned", "submitted", "complete", "failed")
ITEM_STATUSES = ("pending", "done", "failed")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({_sql_in_list(values)})"


class EligibilityRefreshRunRow(Base):
    """One refresh run. At most one is open per practice (partial unique index)."""

    __tablename__ = "eligibility_refresh_runs"
    __table_args__ = (
        CheckConstraint(_in("status", RUN_STATUSES), name="ck_eligibility_refresh_runs_status"),
        Index(
            "ux_eligibility_refresh_runs_one_open",
            text("(true)"),
            unique=True,
            postgresql_where=text(_in("status", OPEN_RUN_STATUSES)),
        ),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    started_by_user_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    check_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class EligibilityRefreshPassRow(Base):
    """One pass of a run; ``submitted`` is the checks it sent (its check count)."""

    __tablename__ = "eligibility_refresh_passes"
    __table_args__ = (
        CheckConstraint(_in("pass_kind", PASS_KINDS), name="ck_eligibility_refresh_passes_kind"),
        CheckConstraint(_in("status", PASS_STATUSES), name="ck_eligibility_refresh_passes_status"),
        UniqueConstraint("run_id", "ordinal", name="uq_eligibility_refresh_passes_ordinal"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("eligibility_refresh_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    pass_kind: Mapped[str] = mapped_column(String(20), nullable=False)
    service_type: Mapped[str] = mapped_column(String(4), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    vendor_batch_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    submitted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    poll_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_poll_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EligibilityRefreshItemRow(Base):
    """One client's coverage in a run, and the answer that stands for it.

    ``patient_id`` is native uuid so ``has_patient_access`` applies.
    """

    __tablename__ = "eligibility_refresh_items"
    __table_args__ = (
        CheckConstraint(_in("status", ITEM_STATUSES), name="ck_eligibility_refresh_items_status"),
        UniqueConstraint("run_id", "coverage_id", name="uq_eligibility_refresh_items_coverage"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("eligibility_refresh_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    coverage_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("patient_coverage.id", ondelete="CASCADE"), nullable=False
    )
    patient_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("patients.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    answered_by_pass_id: Mapped[str | None] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("eligibility_refresh_passes.id", ondelete="SET NULL")
    )
    error_code: Mapped[str | None] = mapped_column(String(40))
    error_text: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[dict | None] = mapped_column(JSONB)
    carveout_name: Mapped[str | None] = mapped_column(String(255))
    carveout_payer_id: Mapped[str | None] = mapped_column(String(80))
    carveout_member_id: Mapped[str | None] = mapped_column(String(80))


class EligibilityRefreshCheckRow(Base):
    """One request a pass sends for one item. ``batch_id`` is set once it went out."""

    __tablename__ = "eligibility_refresh_checks"
    __table_args__ = (
        CheckConstraint(_in("status", ITEM_STATUSES), name="ck_eligibility_refresh_checks_status"),
    )

    pass_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("eligibility_refresh_passes.id", ondelete="CASCADE"),
        primary_key=True,
    )
    item_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("eligibility_refresh_items.id", ondelete="CASCADE"),
        primary_key=True,
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    batch_id: Mapped[str | None] = mapped_column(String(80))
