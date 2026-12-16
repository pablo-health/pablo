# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The platform table behind a practice hold (``app.practice_hold``)."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 — SQLAlchemy reads Mapped[...] at runtime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from . import PLATFORM_SCHEMA
from .platform_models import PlatformBase


class PracticeHoldRow(PlatformBase):
    """An operator's hold on one practice: its members see a notice instead of the app.

    At most one active hold (``released_at IS NULL``) per practice, by a
    partial unique index; a released hold stays as the record of it. Separate
    from ``provisioning_status``, which says only whether the schema exists.
    ``app.practice_hold`` reads and writes it.

    No PHI: operator-written text and account ids.
    """

    __tablename__ = "practice_holds"

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    practice_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey(f"{PLATFORM_SCHEMA}.practices.id", ondelete="CASCADE"),
        nullable=False,
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    #: Shown instead of ``message`` once ``later_after_business_days`` have
    #: passed since ``held_at``. Both set or neither (CHECK).
    later_message: Mapped[str | None] = mapped_column(Text)
    later_after_business_days: Mapped[int | None] = mapped_column(SmallInteger)
    held_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    held_by: Mapped[str] = mapped_column(String(255), nullable=False)
    #: Its members may release it through the deployment's verifier.
    self_service: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_by: Mapped[str | None] = mapped_column(String(255))
    release_reason: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (  # type: ignore[assignment]  # PlatformBase types this dict-only; the tuple form is valid SQLAlchemy
        CheckConstraint(
            "(later_message IS NULL) = (later_after_business_days IS NULL)",
            name="ck_practice_holds_later_pair",
        ),
        CheckConstraint(
            "later_after_business_days IS NULL OR later_after_business_days >= 1",
            name="ck_practice_holds_later_after_positive",
        ),
        CheckConstraint(
            "(released_at IS NULL) = (released_by IS NULL)",
            name="ck_practice_holds_release_pair",
        ),
        Index(
            "uq_practice_holds_active",
            "practice_id",
            unique=True,
            postgresql_where=text("released_at IS NULL"),
        ),
        {"schema": PLATFORM_SCHEMA},
    )
