# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A client's next visit: the earliest one still ahead, booked in the calendar or started.

A route that depends on :func:`get_next_visit` resolves ``get_tenant_context`` first,
in its decorator's ``dependencies``, so the repositories open the tenant's database.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .. import repositories
from ..utcnow import utc_now
from .session_service import TERMINAL_STATUSES

if TYPE_CHECKING:
    from datetime import datetime

    from ..repositories.session import TherapySessionRepository
    from ..scheduling_engine.repositories.appointment import AppointmentRepository


@dataclass(frozen=True)
class NextVisit:
    sessions: TherapySessionRepository
    appointments: AppointmentRepository

    def at(self, patient_id: str, user_id: str) -> datetime | None:
        """Read now, with the reader's grant, from both stores."""
        now = utc_now()
        # A session started from a booking carries its start as scheduled_at,
        # so taking the minimum never counts one visit twice.
        found = (
            self.sessions.get_next_session_date(
                patient_id, user_id, after=now, exclude_statuses=TERMINAL_STATUSES
            ),
            self.appointments.next_confirmed_start(user_id, patient_id, after=now),
        )
        return min((when for when in found if when is not None), default=None)


def get_next_visit() -> NextVisit:
    return NextVisit(
        repositories.get_session_repository(), repositories.get_appointment_repository()
    )
