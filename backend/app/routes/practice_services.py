# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The practice's services, for its owner and admins: who offers each, and one edit for all.

A service is named by its name and length (``?name=&minutes=``). An edit is
written to every clinician who offers it, fee and service code included, which
is what their not-yet-billed visits of it are charged at. Every write is all or
nothing. Practice setup with no patient data, so not an ``AuditService`` surface.
"""

from __future__ import annotations

import contextlib
import functools
from collections.abc import Callable
from dataclasses import asdict

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import func, select

from ..auth.service import get_current_user, require_active_subscription
from ..db import get_db_session
from ..db.models import AppointmentRow
from ..db.platform_models import PracticeRow  # noqa: TC001 - FastAPI reads it at runtime
from ..models import User  # noqa: TC001 - FastAPI reads it at runtime
from ..models.availability_week import WeekClinician
from ..models.practice_services import (
    CreatePracticeServiceRequest,
    PracticeService,
    PracticeServicesResponse,
    SetServiceCliniciansRequest,
    Upcoming,
    UpdatePracticeServiceRequest,
)
from ..models.service_when import SaveServiceWhenRequest, WhenDay
from ..portal.clinicians import practice_clinicians
from ..repositories import UserRepository, get_user_repository
from ..repositories.postgres.patient_clinicians import acting_as
from ..scheduling_engine.repositories.appointment_type import (
    AppointmentTypeRepository,  # noqa: TC001 - FastAPI reads it at runtime
)
from ..scheduling_engine.repositories.availability_rule import (
    AvailabilityRuleRepository,  # noqa: TC001 - FastAPI reads it at runtime
)
from ..services.practice_services import SHARED_FIELDS, PracticeServices, Service
from ..services.removed_appointments import UPCOMING
from ..utcnow import utc_now
from .scheduling import (
    get_appointment_type_repository,
    get_availability_rule_repository,
    get_savepoint,
)
from .users import require_practice_admin

router = APIRouter(
    prefix="/api/practice/services",
    tags=["scheduling"],
    dependencies=[Depends(require_active_subscription)],
)

Savepoint = Callable[[], contextlib.AbstractContextManager[object]]


def get_upcoming_counter() -> Callable[[str], int]:
    """Counts a type's upcoming appointments; run as the type's clinician."""

    def count(appointment_type_id: str) -> int:
        return int(
            get_db_session()
            .execute(
                select(func.count()).where(
                    AppointmentRow.appointment_type_id == appointment_type_id,
                    AppointmentRow.status.in_(UPCOMING),
                    AppointmentRow.start_at >= utc_now(),
                )
            )
            .scalar_one()
        )

    return count


def get_practice_services(
    practice: PracticeRow = Depends(require_practice_admin),
    types: AppointmentTypeRepository = Depends(get_appointment_type_repository),
    rules: AvailabilityRuleRepository = Depends(get_availability_rule_repository),
    upcoming: Callable[[str], int] = Depends(get_upcoming_counter),
) -> PracticeServices:
    """403 ``NOT_PRACTICE_ADMIN`` for anyone but the owner or an admin."""
    session = get_db_session()
    return PracticeServices(
        clinicians=practice_clinicians(session, practice.schema_name),
        acting=functools.partial(acting_as, session),
        types=types,
        rules=rules,
        upcoming=upcoming,
        now=utc_now(),
    )


def _response(service: Service) -> PracticeService:
    when = service.when()
    return PracticeService(
        name=service.copies[0].type.name,
        duration_minutes=service.key[1],
        offered_by=[c.type.user_id for c in service.copies],
        type_ids={c.type.user_id: c.type.id for c in service.copies},
        **{field: service.value(field) for field in SHARED_FIELDS},
        varies=service.varies(),
        when=None if when is None else [WhenDay.model_validate(asdict(d)) for d in when.days],
        when_varies=when is None,
    )


@router.get("", response_model=PracticeServicesResponse)
def list_practice_services(
    caller: User = Depends(get_current_user),
    services: PracticeServices = Depends(get_practice_services),
    users: UserRepository = Depends(get_user_repository),
) -> PracticeServicesResponse:
    """Every service, with who offers it. Seeds no clinician's services."""
    clinicians = [
        WeekClinician(user_id=user.id, name=user.shown_name)
        for user_id in services.clinicians
        if (user := users.get(user_id)) is not None
    ]
    clinicians.sort(key=lambda c: (c.user_id != caller.id, c.name.lower()))
    return PracticeServicesResponse(
        clinicians=clinicians, data=[_response(s) for s in services.all()]
    )


@router.post("", response_model=PracticeService, status_code=status.HTTP_201_CREATED)
def create_practice_service(
    request: CreatePracticeServiceRequest,
    services: PracticeServices = Depends(get_practice_services),
    savepoint: Savepoint = Depends(get_savepoint),
) -> PracticeService:
    """A new service for each clinician named; 409 if any of them has the name already."""
    with savepoint():
        created = services.create(request.model_dump(exclude={"user_ids"}), request.user_ids)
    return _response(created)


@router.patch("", response_model=PracticeService)
def update_practice_service(
    request: UpdatePracticeServiceRequest,
    name: str = Query(min_length=1),
    minutes: int = Query(),
    services: PracticeServices = Depends(get_practice_services),
    savepoint: Savepoint = Depends(get_savepoint),
) -> PracticeService:
    """Write the sent fields to every clinician's copy.

    409 ``FEE_VARIES`` when the copies' fees or codes differ and ``confirm`` is not set.
    """
    changes = request.model_dump(exclude_unset=True, exclude={"confirm"})
    with savepoint():
        updated = services.update(services.get(name, minutes), changes, confirm=request.confirm)
    return _response(updated)


@router.put("/clinicians", response_model=PracticeService)
def set_practice_service_clinicians(
    request: SetServiceCliniciansRequest,
    name: str = Query(min_length=1),
    minutes: int = Query(),
    services: PracticeServices = Depends(get_practice_services),
    savepoint: Savepoint = Depends(get_savepoint),
) -> PracticeService:
    """Who offers the service. 409 ``UPCOMING_APPOINTMENTS`` with the count first."""
    with savepoint():
        services.set_clinicians(services.get(name, minutes), request.user_ids, request.upcoming)
    return _response(services.get(name, minutes))


@router.put("/when", response_model=PracticeService)
def set_practice_service_when(
    request: SaveServiceWhenRequest,
    name: str = Query(min_length=1),
    minutes: int = Query(),
    services: PracticeServices = Depends(get_practice_services),
    savepoint: Savepoint = Depends(get_savepoint),
) -> PracticeService:
    """The same week for every clinician who offers the service."""
    with savepoint():
        services.set_when(services.get(name, minutes), request.to_when())
    return _response(services.get(name, minutes))


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
def delete_practice_service(
    name: str = Query(min_length=1),
    minutes: int = Query(),
    upcoming: Upcoming | None = Query(None),
    services: PracticeServices = Depends(get_practice_services),
    savepoint: Savepoint = Depends(get_savepoint),
) -> None:
    """Every clinician's copy. Booked appointments keep their time and label."""
    with savepoint():
        services.remove(services.get(name, minutes).copies, upcoming)
