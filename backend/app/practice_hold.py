# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""An operator's hold on one practice: its members see a notice instead of the app.

Placing and releasing go through :func:`place_hold` and :func:`release_hold`,
which write the platform audit row in the caller's transaction; the caller
commits. Nothing here touches the practice's own data.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from sqlalchemy import exists, select

from .db.middleware import SESSION_LIVENESS_PATHS
from .db.platform_models import PracticeRow
from .db.practice_hold_models import PracticeHoldRow
from .models.platform_audit import PlatformAuditAction
from .scheduling_engine.services.business_days import add_business_days, local_date
from .settings import get_settings
from .utcnow import utc_now

if TYPE_CHECKING:
    from datetime import datetime

    from fastapi import Request
    from sqlalchemy import Exists, SQLColumnExpression
    from sqlalchemy.orm import Session

    from .services.platform_audit_service import PlatformAuditService

#: The ``error.code`` of the 403 a held practice's members get.
PRACTICE_ON_HOLD = "PRACTICE_ON_HOLD"
#: ``request.state`` attribute the request middleware sets: the resolved
#: practice's active :class:`PracticeHold`, or ``None`` when it is not held.
PRACTICE_HOLD_STATE = "practice_hold"
#: The member's own hold-status read, which the notice page shows.
HOLD_STATUS_PATH = "/api/practice/hold"
#: The member's self-service step (``app.practice_hold_verification``).
HOLD_VERIFY_PATH = "/api/practice/hold/verify"
# An operator who is also a member of the held practice can still release it.
_OPERATOR_HOLD_PATH = re.compile(r"/api/admin/practices/[^/]+/hold(?:/release)?")


def reachable_while_held(path: str) -> bool:
    """Whether a held practice's member may still reach ``path``.

    Liveness polls stay open: they carry no practice data, and a refused one
    reads to a client as a lost session.
    """
    return (
        path in (HOLD_STATUS_PATH, HOLD_VERIFY_PATH)
        or path in SESSION_LIVENESS_PATHS
        or _OPERATOR_HOLD_PATH.fullmatch(path) is not None
    )


class PracticeHoldError(ValueError):
    """A hold request that cannot be carried out; the message says why."""


class PracticeNotFoundError(PracticeHoldError):
    """The practice does not exist, or has been deleted."""


class HoldConflictError(PracticeHoldError):
    """Holding a held practice, or releasing one that is not held."""


@dataclass(frozen=True)
class PracticeHold:
    id: str
    practice_id: str
    reason: str
    message: str
    later_message: str | None
    later_after_business_days: int | None
    held_at: datetime
    held_by: str
    #: Its members may release it through the deployment's verifier.
    self_service: bool = False

    def current_message(self, now: datetime | None = None) -> str:
        """``later_message`` once its business days have passed, else ``message``."""
        if self.later_message is None or self.later_after_business_days is None:
            return self.message
        tz = ZoneInfo(get_settings().practice_hold_timezone)
        last_day = add_business_days(local_date(self.held_at, tz), self.later_after_business_days)
        today = local_date(now or utc_now(), tz)
        return self.later_message if today > last_day else self.message


def _from_row(row: PracticeHoldRow) -> PracticeHold:
    return PracticeHold(
        id=row.id,
        practice_id=row.practice_id,
        reason=row.reason,
        message=row.message,
        later_message=row.later_message,
        later_after_business_days=row.later_after_business_days,
        held_at=row.held_at,
        held_by=row.held_by,
        self_service=row.self_service,
    )


def _active_row(
    session: Session, practice_id: str, *, lock: bool = False
) -> PracticeHoldRow | None:
    stmt = select(PracticeHoldRow).where(
        PracticeHoldRow.practice_id == practice_id, PracticeHoldRow.released_at.is_(None)
    )
    if lock:
        stmt = stmt.with_for_update()
    return session.execute(stmt).scalar_one_or_none()


def active_hold(session: Session, practice_id: str) -> PracticeHold | None:
    """The practice's active hold, or ``None``."""
    row = _active_row(session, practice_id)
    return None if row is None else _from_row(row)


def is_held(practice_id: SQLColumnExpression[str | None] | str) -> Exists:
    """SQL: the practice has an active hold. For the public doors' own queries."""
    return exists().where(
        PracticeHoldRow.practice_id == practice_id, PracticeHoldRow.released_at.is_(None)
    )


def _required(value: str, what: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise PracticeHoldError(f"A {what} is required.")
    return cleaned


def _practice(session: Session, practice_id: str) -> PracticeRow:
    practice = session.get(PracticeRow, practice_id)
    if practice is None or practice.deleted_at is not None:
        raise PracticeNotFoundError(f"No practice found with id {practice_id}.")
    return practice


def place_hold(  # noqa: PLR0913 — every field of the hold is the caller's to give
    session: Session,
    practice_id: str,
    *,
    reason: str,
    by: str,
    audit: PlatformAuditService,
    message: str | None = None,
    later_message: str | None = None,
    later_after_business_days: int | None = None,
    self_service: bool = False,
    request: Request | None = None,
) -> PracticeHold:
    """Hold the practice. Messages left out take the deployment's defaults.

    A later message and its business days come together: from the caller, or
    both from the deployment. ``self_service`` lets its members release it
    through the deployment's verifier, when one is registered.
    """
    reason = _required(reason, "reason")
    practice = _practice(session, practice_id)
    if (later_message is None) != (later_after_business_days is None):
        raise PracticeHoldError("Give both the later message and its business days, or neither.")
    if later_after_business_days is not None and later_after_business_days < 1:
        raise PracticeHoldError("Business days must be 1 or more.")
    settings = get_settings()
    if later_message is None:
        later_message = settings.practice_hold_later_message
        later_after_business_days = settings.practice_hold_later_after_business_days
    if _active_row(session, practice_id, lock=True) is not None:
        raise HoldConflictError(f"Practice {practice_id} is already on hold.")
    row = PracticeHoldRow(
        id=str(uuid.uuid4()),
        practice_id=practice_id,
        reason=reason,
        message=_required(message or settings.practice_hold_message, "message"),
        later_message=None if later_message is None else _required(later_message, "later message"),
        later_after_business_days=later_after_business_days,
        held_at=utc_now(),
        held_by=by,
        self_service=self_service,
    )
    session.add(row)
    session.flush()
    audit.log_tenant_action(
        PlatformAuditAction.PRACTICE_HOLD_PLACED,
        actor_user_id=by,
        tenant_schema=practice.schema_name,
        tenant_id=practice_id,
        request=request,
        details={"hold_id": row.id, "reason": reason, "self_service": self_service},
    )
    return _from_row(row)


def release_hold(  # noqa: PLR0913 — FastAPI-free, so every input is a keyword
    session: Session,
    practice_id: str,
    *,
    reason: str,
    by: str,
    audit: PlatformAuditService,
    verifier: str | None = None,
    hold_id: str | None = None,
    request: Request | None = None,
) -> PracticeHold:
    """Release the practice's active hold; its members have the app back on their next request.

    ``verifier`` names the deployment's verifier when it granted the release.
    ``hold_id``, when given, must be the active hold's, or nothing is released.
    """
    reason = _required(reason, "reason")
    practice = _practice(session, practice_id)
    row = _active_row(session, practice_id, lock=True)
    if row is None:
        raise HoldConflictError(f"Practice {practice_id} is not on hold.")
    if hold_id is not None and row.id != hold_id:
        raise HoldConflictError(f"Practice {practice_id} is on a different hold now.")
    row.released_at = utc_now()
    row.released_by = by
    row.release_reason = reason
    session.flush()
    audit.log_tenant_action(
        PlatformAuditAction.PRACTICE_HOLD_RELEASED,
        actor_user_id=by,
        tenant_schema=practice.schema_name,
        tenant_id=practice_id,
        request=request,
        details={"hold_id": row.id, "reason": reason}
        | ({} if verifier is None else {"verifier": verifier}),
    )
    return _from_row(row)
