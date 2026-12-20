# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""When one of the caller's services is offered, read as a week and saved whole.

Practice setup with no patient data, so not an ``AuditService`` surface. A save
replaces only the service's own hours and closed days (see ``service_when``).
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Callable
from dataclasses import asdict

from fastapi import APIRouter, Depends

from ..auth.service import TenantContext, get_tenant_context, require_active_subscription
from ..db import get_db_session
from ..models.service_when import SaveServiceWhenRequest, ServiceWhenResponse, WhenDay
from ..portal.clinicians import practice_clinicians
from ..scheduling_engine.models.availability import AvailabilityRule
from ..scheduling_engine.repositories.appointment_type import (
    AppointmentTypeRepository,  # noqa: TC001 - FastAPI reads it at runtime
)
from ..scheduling_engine.repositories.availability_rule import (
    AvailabilityRuleRepository,  # noqa: TC001 - FastAPI reads it at runtime
)
from ..scheduling_engine.services.availability import AvailabilityEngine  # noqa: TC001
from ..scheduling_engine.services.service_when import plan_when, read_when
from ..utcnow import utc_now
from ._appointment_type import own_appointment_type
from .scheduling import (
    get_appointment_type_repository,
    get_availability_engine,
    get_availability_rule_repository,
    get_savepoint,
)

router = APIRouter(
    prefix="/api/appointment-types",
    tags=["scheduling"],
    dependencies=[Depends(require_active_subscription)],
)


def practice_has_one_clinician(ctx: TenantContext = Depends(get_tenant_context)) -> bool:
    if not ctx.practice_schema:
        return True
    return len(practice_clinicians(get_db_session(), str(ctx.practice_schema))) <= 1


def _response(
    rules: list[AvailabilityRule], appointment_type_id: str, one: bool, warnings: list[str]
) -> ServiceWhenResponse:
    when = read_when(rules, appointment_type_id)
    return ServiceWhenResponse(
        days=[WhenDay.model_validate(asdict(day)) for day in when.days],
        one_clinician=one,
        warnings=warnings,
    )


@router.get("/{appointment_type_id}/when", response_model=ServiceWhenResponse)
def get_service_when(
    appointment_type_id: str,
    ctx: TenantContext = Depends(get_tenant_context),
    rule_repo: AvailabilityRuleRepository = Depends(get_availability_rule_repository),
    type_repo: AppointmentTypeRepository = Depends(get_appointment_type_repository),
    one: bool = Depends(practice_has_one_clinician),
) -> ServiceWhenResponse:
    """The service's week; 404 for a service that is not the caller's."""
    own_appointment_type(type_repo, appointment_type_id, ctx.user_id)
    return _response(rule_repo.list_by_user(ctx.user_id), appointment_type_id, one, [])


@router.put("/{appointment_type_id}/when", response_model=ServiceWhenResponse)
def save_service_when(
    appointment_type_id: str,
    request: SaveServiceWhenRequest,
    ctx: TenantContext = Depends(get_tenant_context),
    rule_repo: AvailabilityRuleRepository = Depends(get_availability_rule_repository),
    type_repo: AppointmentTypeRepository = Depends(get_appointment_type_repository),
    engine: AvailabilityEngine = Depends(get_availability_engine),
    savepoint: Callable[[], contextlib.AbstractContextManager[object]] = Depends(get_savepoint),
    one: bool = Depends(practice_has_one_clinician),
) -> ServiceWhenResponse:
    """Replace the service's week, all or nothing.

    Answers with the saved week and, for each time kept for this service only,
    what it costs the clinician's other services.
    """
    own_appointment_type(type_repo, appointment_type_id, ctx.user_id)
    rule_repo.lock_week(ctx.user_id)
    delete_ids, new_rules = plan_when(
        rule_repo.list_by_user(ctx.user_id), appointment_type_id, request.to_when()
    )
    now = utc_now()
    with savepoint():
        for rule_id in delete_ids:
            rule_repo.delete(rule_id, ctx.user_id)
        for new in new_rules:
            rule_repo.create(
                AvailabilityRule(
                    id=str(uuid.uuid4()),
                    user_id=ctx.user_id,
                    rule_type=new.rule_type,
                    enforcement=new.enforcement,
                    params=new.params,
                    appointment_type_id=appointment_type_id,
                    allow_other_types=new.allow_other_types,
                    created_at=now,
                    updated_at=now,
                )
            )
    rules = rule_repo.list_by_user(ctx.user_id)
    warnings = [
        warning
        for rule in rules
        if rule.appointment_type_id == appointment_type_id
        for warning in engine.exclusivity_warnings(rule)
    ]
    return _response(rules, appointment_type_id, one, list(dict.fromkeys(warnings)))
