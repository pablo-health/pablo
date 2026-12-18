# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A clinician's week of hours, read as painted blocks and saved whole.

Practice setup with no patient data, so not an ``AuditService`` surface. A save
replaces the practice-wide hours and recurring breaks and nothing else (see
``painted_week``).
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Callable
from dataclasses import asdict

from fastapi import APIRouter, Depends

from ..auth.service import TenantContext, get_tenant_context, require_active_subscription
from ..models.availability_week import SaveWeekRequest, WeekBand, WeekBlock, WeekResponse
from ..practice_locations.block_write import check_block_write
from ..practice_locations.repository import PracticeLocationRepository  # noqa: TC001
from ..repositories import UserRepository, get_user_repository
from ..scheduling_engine.models.availability import AvailabilityRule, RuleType
from ..scheduling_engine.repositories.availability_rule import (
    AvailabilityRuleRepository,  # noqa: TC001 - FastAPI reads it at runtime
)
from ..scheduling_engine.services.painted_week import (
    Block,
    block_params,
    painted_week,
    plan_week_write,
)
from ..utcnow import utc_now
from .practice_locations import get_practice_location_repository
from .scheduling import _owner_timezone, get_availability_rule_repository, get_savepoint

router = APIRouter(
    prefix="/api/availability/week",
    tags=["scheduling"],
    dependencies=[Depends(require_active_subscription)],
)


def _first_office_id(offices: PracticeLocationRepository) -> str | None:
    listed = offices.list(include_archived=True)
    return listed[0].id if listed else None


def _week(
    user_id: str,
    rule_repo: AvailabilityRuleRepository,
    offices: PracticeLocationRepository,
    users: UserRepository,
) -> WeekResponse:
    week = painted_week(rule_repo.list_by_user(user_id), _first_office_id(offices))
    user = users.get(user_id)
    return WeekResponse(
        user_id=user_id,
        name=((user.name or "").strip() or user.email) if user else "",
        timezone=str(_owner_timezone(users, user_id)),
        can_edit=True,
        repeats=week.repeats,
        week_a_start=week.week_a_start,
        blocks=[WeekBlock.model_validate(asdict(block)) for block in week.blocks],
        bands=[WeekBand.model_validate(asdict(band)) for band in week.bands],
    )


@router.get("", response_model=WeekResponse)
def get_week(
    ctx: TenantContext = Depends(get_tenant_context),
    rule_repo: AvailabilityRuleRepository = Depends(get_availability_rule_repository),
    offices: PracticeLocationRepository = Depends(get_practice_location_repository),
    users: UserRepository = Depends(get_user_repository),
) -> WeekResponse:
    """The caller's week: blocks with their places, and flexible breaks to draw over them."""
    return _week(ctx.user_id, rule_repo, offices, users)


@router.put("", response_model=WeekResponse)
def save_week(
    request: SaveWeekRequest,
    ctx: TenantContext = Depends(get_tenant_context),
    rule_repo: AvailabilityRuleRepository = Depends(get_availability_rule_repository),
    offices: PracticeLocationRepository = Depends(get_practice_location_repository),
    users: UserRepository = Depends(get_user_repository),
    savepoint: Callable[[], contextlib.AbstractContextManager[object]] = Depends(get_savepoint),
) -> WeekResponse:
    """Replace the caller's week, all or nothing.

    422 for an office that does not exist or is archived (one already on the
    week may stay), 409 for two places at once. Blocks of one place that
    overlap, or touch at one level, are stored as one.
    """
    rule_repo.lock_week(ctx.user_id)
    stored = rule_repo.list_by_user(ctx.user_id)
    # As the week reads, so a block with no office id that reads as an
    # archived first office can be saved back unchanged.
    kept = {
        block.location_id
        for block in painted_week(stored, _first_office_id(offices)).blocks
        if block.place == "office"
    }
    delete_ids, blocks = plan_week_write(
        stored, (Block(**block.model_dump()) for block in request.blocks)
    )
    now = utc_now()
    new_rules = [
        AvailabilityRule(
            id=str(uuid.uuid4()),
            user_id=ctx.user_id,
            rule_type=RuleType.WORKING_HOURS,
            enforcement=block.enforcement,
            params=block_params(block, request.week_a_start),
            created_at=now,
            updated_at=now,
        )
        for block in blocks
    ]
    for rule in new_rules:
        location_id = rule.params.get("location_id")
        rule.params = check_block_write(
            rule,
            rules=rule_repo,
            offices=offices,
            kept_location_id=location_id if location_id in kept else None,
            siblings=[other.params for other in new_rules if other is not rule],
        )
    with savepoint():
        for rule_id in delete_ids:
            rule_repo.delete(rule_id, ctx.user_id)
        for rule in new_rules:
            rule_repo.create(rule)
    return _week(ctx.user_id, rule_repo, offices, users)
