# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Where a practice's weekly copy goes: its Google Drive grant and folder.

One row per practice at most (a unique index on a constant). Imported by
``app.db.models`` so the table is on ``Base``.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 — SQLAlchemy reads Mapped[...] at runtime

from sqlalchemy import Boolean, DateTime, Index, Integer, String, Text, Uuid, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


class PracticeDriveCopyRow(Base):
    """The practice's connected Drive. ``refresh_token`` holds ciphertext, never the token."""

    __tablename__ = "practice_drive_copy"
    __table_args__ = (Index("ux_practice_drive_copy_one", text("(true)"), unique=True),)

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    connected_by_user_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), nullable=False)
    account_email: Mapped[str] = mapped_column(String(320), nullable=False)
    hosted_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    refresh_token: Mapped[str] = mapped_column(Text, nullable=False)
    folder_id: Mapped[str] = mapped_column(String(255), nullable=False)
    attestation_version: Mapped[str] = mapped_column(String(16), nullable=False)
    attested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: A code of Pablo's own, never message text from Google.
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    #: Drive file ids of the copies kept, newest first.
    kept_file_ids: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
