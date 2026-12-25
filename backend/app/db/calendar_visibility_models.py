# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""How much of colleagues' calendars each clinician sees (``app.calendar_visibility``).

Not row-scoped, like ``practice_admins``: the owner or an admin setting a
level reads every row, and each calendar request reads its own. Imported by
``app.db.models`` so the table is on ``Base``.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 — SQLAlchemy reads Mapped[...] at runtime

from sqlalchemy import CheckConstraint, DateTime, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


class ClinicianCalendarVisibilityRow(Base):
    """One clinician's level. No row reads as ``availability``."""

    __tablename__ = "clinician_calendar_visibility"
    __table_args__ = (
        CheckConstraint(
            "level IN ('off', 'availability', 'full')",
            name="ck_clinician_calendar_visibility_level",
        ),
    )

    user_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    level: Mapped[str] = mapped_column(Text, nullable=False)
    granted_by: Mapped[str] = mapped_column(Uuid(as_uuid=False), nullable=False)
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
