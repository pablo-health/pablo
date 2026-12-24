# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The platform table behind idle sign-out without Redis (``app.auth.idle_session``)."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 — SQLAlchemy reads Mapped[...] at runtime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from .platform_models import PlatformBase


class IdleSessionRow(PlatformBase):
    """One sign-in's idle clock: when it was last active, and whether it idled out.

    Keyed by a hash of (subject, auth_time), so no provider user id is stored.
    ``revoked_at`` set means the sign-in idled out and stays out; a row past
    ``expires_at`` is dead weight that a new sign-in's first request deletes.

    No PHI.
    """

    __tablename__ = "idle_sessions"

    session_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_active_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
