# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The practice's offices: listed for every clinician, changed by the owner or an admin.

Practice setup with no patient data, as ``practice_billing``, so not an
``AuditService`` surface. Offices are archived, never deleted.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, status

from .. import repositories
from ..api_errors import ConflictError, NotFoundError
from ..auth.service import get_tenant_context, require_active_subscription
from ..models.practice_locations import (
    CreateLocationRequest,
    LocationListResponse,
    LocationResponse,
    UpdateLocationRequest,
)
from ..practice_locations.model import LocationNameTakenError, PracticeLocation
from ..practice_locations.repository import PracticeLocationRepository  # noqa: TC001
from ..utcnow import utc_now
from .users import require_practice_admin

router = APIRouter(
    prefix="/api/practice/locations",
    tags=["practice"],
    dependencies=[Depends(require_active_subscription), Depends(get_tenant_context)],
)

OFFICE_NAME_TAKEN = "Another office already has that name."


def get_practice_location_repository() -> PracticeLocationRepository:
    """The practice's offices, in the schema the route's tenant context chose."""
    return repositories.get_practice_location_repository()


def _response(location: PracticeLocation) -> LocationResponse:
    return LocationResponse.model_validate(location, from_attributes=True)


def _office(repo: PracticeLocationRepository, location_id: str) -> PracticeLocation:
    location = repo.get(location_id)
    if location is None:
        raise NotFoundError(f"Office not found: {location_id}")
    return location


def _save(repo: PracticeLocationRepository, location: PracticeLocation) -> LocationResponse:
    location.updated_at = utc_now()
    try:
        return _response(repo.save(location))
    except LocationNameTakenError as e:
        raise ConflictError(OFFICE_NAME_TAKEN) from e


@router.get("", response_model=LocationListResponse)
def list_locations(
    include_archived: bool = Query(False),
    repo: PracticeLocationRepository = Depends(get_practice_location_repository),
) -> LocationListResponse:
    """The practice's offices by position. A practice with none gets its first here."""
    repo.ensure_first_office()
    offices = repo.list(include_archived=include_archived)
    active = sum(1 for office in offices if office.active)
    return LocationListResponse(
        data=[_response(office) for office in offices],
        total=len(offices),
        choose_office=active > 1,
    )


@router.post(
    "",
    response_model=LocationResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_practice_admin)],
)
def create_location(
    request: CreateLocationRequest,
    repo: PracticeLocationRepository = Depends(get_practice_location_repository),
) -> LocationResponse:
    """Add an office after the last one."""
    repo.ensure_first_office()
    now = utc_now()
    last = max((office.position for office in repo.list(include_archived=True)), default=0)
    location = PracticeLocation(
        id=str(uuid.uuid4()),
        position=last + 1,
        created_at=now,
        updated_at=now,
        **request.model_dump(),
    )
    return _save(repo, location)


@router.patch(
    "/{location_id}",
    response_model=LocationResponse,
    dependencies=[Depends(require_practice_admin)],
)
def update_location(
    location_id: str,
    request: UpdateLocationRequest,
    repo: PracticeLocationRepository = Depends(get_practice_location_repository),
) -> LocationResponse:
    """Rename an office or change its address, colour or icon."""
    location = _office(repo, location_id)
    for name, value in request.model_dump(exclude_unset=True).items():
        setattr(location, name, value)
    return _save(repo, location)


@router.post(
    "/{location_id}/archive",
    response_model=LocationResponse,
    dependencies=[Depends(require_practice_admin)],
)
def archive_location(
    location_id: str,
    repo: PracticeLocationRepository = Depends(get_practice_location_repository),
) -> LocationResponse:
    """Stop offering the office in person. Its hours stay; video from it goes on."""
    location = _office(repo, location_id)
    if location.archived_at is None:
        location.archived_at = utc_now()
    return _save(repo, location)


@router.post(
    "/{location_id}/unarchive",
    response_model=LocationResponse,
    dependencies=[Depends(require_practice_admin)],
)
def unarchive_location(
    location_id: str,
    repo: PracticeLocationRepository = Depends(get_practice_location_repository),
) -> LocationResponse:
    """Bring an archived office back. 409 if an active office took its name meanwhile."""
    location = _office(repo, location_id)
    location.archived_at = None
    return _save(repo, location)
