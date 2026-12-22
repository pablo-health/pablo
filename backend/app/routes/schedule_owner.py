# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Whose schedule setup a request is about: the caller's own, or a colleague's.

Only the practice owner or an admin may name a colleague, and the work then
runs as that colleague so row security keeps it to the colleague's rules.
"""

from __future__ import annotations

import contextlib
import functools
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Depends, Query

from ..api_errors import NotFoundError
from ..auth.service import TenantContext, get_current_user, get_tenant_context
from ..db import get_db_session
from ..models import User  # noqa: TC001 - FastAPI reads it at runtime
from ..portal.clinicians import practice_clinicians
from ..repositories.postgres.patient_clinicians import acting_as
from .users import require_practice_admin


@dataclass(frozen=True)
class ScheduleOwner:
    """Whose rules the request is about, and how to run as them."""

    user_id: str
    acting: Callable[[], contextlib.AbstractContextManager[object]]
    colleague: bool = False


def get_schedule_owner(
    user_id: str | None = Query(None, description="A colleague's; omitted for your own"),
    ctx: TenantContext = Depends(get_tenant_context),
    caller: User = Depends(get_current_user),
) -> ScheduleOwner:
    """The caller, or a colleague when the caller owns the practice or is its admin.

    403 ``NOT_PRACTICE_ADMIN`` before 404 ``NOT_A_CLINICIAN``, so a clinician
    who may not look learns nothing about which ids are in the practice.
    """
    if user_id is None or user_id == ctx.user_id:
        return ScheduleOwner(ctx.user_id, contextlib.nullcontext)
    practice = require_practice_admin(caller)
    session = get_db_session()
    if user_id not in practice_clinicians(session, practice.schema_name):
        raise NotFoundError("No clinician with that id in this practice", code="NOT_A_CLINICIAN")
    return ScheduleOwner(user_id, functools.partial(acting_as, session, user_id), colleague=True)
