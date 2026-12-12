# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Coverage CSV uploads kept for a while so an import can be fixed and re-run.

Practice-level, like the import that wrote it: no client column, so it is
registered not-row-scoped and only a practice admin's routes read it.
Imported by ``app.db.models`` so the table is on ``Base``.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 — SQLAlchemy reads Mapped[...] at runtime

from sqlalchemy import DateTime, Index, Integer, String, Text, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


class CoverageUploadRow(Base):
    """One uploaded file; ``deleted_at`` is set once its object is gone."""

    __tablename__ = "coverage_uploads"
    __table_args__ = (
        Index(
            "ix_coverage_uploads_kept_until",
            "delete_after",
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    uploaded_by_user_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), nullable=False)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    object_name: Mapped[str] = mapped_column(String(512), nullable=False)
    rows_imported: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_needing_look: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: Why the file as a whole could not be read (a missing column, say), or None.
    file_problem: Mapped[str | None] = mapped_column(Text)
    delete_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
