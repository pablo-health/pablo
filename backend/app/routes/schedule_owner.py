# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Whose schedule setup a request is about: the caller's own, or a colleague's.

Only the practice owner or an admin may name a colleague, and the work then
runs as that colleague so row security keeps it to the colleague's rules.
"""

from __future__ import annotations

import contextlib
import functools
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fastapi import Depends, Query

from ..api_errors import ForbiddenError, NotFoundError
from ..auth.service import TenantContext, get_current_user, get_tenant_context
from ..db import get_db_session
from ..models import User  # noqa: TC001 - FastAPI reads it at runtime
from ..portal.clinicians import practice_clinicians
from ..repositories.postgres.patient_clinicians import acting_as
from ..scheduling_engine.models.availability import AvailabilityRule, RuleType
from .users import require_practice_admin

if TYPE_CHECKING:
    from ..scheduling_engine.repositories.availability_rule import AvailabilityRuleRepository

#: The rules an owner or admin may add or remove for a colleague; the rest stay the clinician's own.
COLLEAGUE_RULE_TYPES = frozenset({RuleType.BLOCK_DATE_RANGE, RuleType.BLOCK_SPECIFIC_DATES})


@dataclass(frozen=True)
class ScheduleOwner:
    """Whose rules the request is about, and how to run as them."""

    user_id: str
    acting: Callable[[], contextlib.AbstractContextManager[object]]
    colleague: bool = False

    def check_rule_type(self, rule_type: str) -> None:
        """403 ``TIME_OFF_ONLY`` when a colleague's rule of this type is not time off."""
        if self.colleague and rule_type not in COLLEAGUE_RULE_TYPES:
            raise ForbiddenError(
                "For a colleague, only time off can be added or removed", code="TIME_OFF_ONLY"
            )

    def visible(self, rules: Iterable[AvailabilityRule]) -> list[AvailabilityRule]:
        """All of the caller's own rules, or only a colleague's time off."""
        return [r for r in rules if not self.colleague or r.rule_type in COLLEAGUE_RULE_TYPES]

    def check_deletable(self, rule_repo: AvailabilityRuleRepository, rule_id: str) -> None:
        """For a colleague: 404 if the rule is not theirs, 403 if it is not time off."""
        if self.colleague:
            rule = rule_repo.get(rule_id, self.user_id)
            if rule is None:
                raise NotFoundError(f"Rule not found: {rule_id}")
            self.check_rule_type(rule.rule_type)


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
