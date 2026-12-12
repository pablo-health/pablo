# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What eligibility refreshes have learned about each payer, across the deployment.

Payer-level counts only (``app.claims.payer_profiles.PayerProfile``): nothing
in a row names a client or a practice, so the table has no row policy.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 — SQLAlchemy reads Mapped[...] at runtime

from sqlalchemy import DateTime, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from . import PLATFORM_SCHEMA
from .platform_models import PlatformBase


class EligibilityPayerProfileRow(PlatformBase):
    __tablename__ = "eligibility_payer_profiles"
    __table_args__ = {"schema": PLATFORM_SCHEMA}

    payer_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    profile: Mapped[dict] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
