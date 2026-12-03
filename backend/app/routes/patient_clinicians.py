# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who treats a client: list, add or remove a co-treating clinician, and transfer.

* ``GET /api/patients/{id}/clinicians`` — each clinician with a grant in
  force on the client, and whether the caller may change them.
* ``PUT /api/patients/{id}/clinicians/{user_id}`` — add a co-treating clinician.
* ``DELETE /api/patients/{id}/clinicians/{user_id}`` — end a non-primary
  clinician's access now. The primary is refused (409): transfer instead.
* ``POST /api/patients/{id}/transfer`` — make another clinician primary; the
  old primary stays on as co-treating or loses access.

Changes are for the practice owner, a practice admin, or the client's primary
clinician. Reading is for them and anyone else treating the client. Everyone
else gets 404, for a real client and a made-up id alike. Every grant is
written through :mod:`app.repositories.postgres.patient_clinicians`.
"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError

from ..api_errors import ConflictError, NotFoundError, UnprocessableEntityError
from ..auth.service import TenantContext, get_tenant_context, require_baa_acceptance
from ..db import get_db_session
from ..db.platform_models import PracticeRow
from ..db.practice_owner import is_owner_or_admin
from ..models import User  # noqa: TC001 — fastapi resolves the annotation at runtime
from ..models.audit import AuditAction, ResourceType
from ..models.enums import ClinicianRole
from ..portal.clinicians import clinician_name, practice_clinicians
from ..repositories.postgres.patient_clinicians import expire, grant, live_grants
from ..services import AuditService, get_audit_service
from ..utcnow import utc_now
from .users import _resolve_practice_id_for

router = APIRouter(prefix="/api/patients", tags=["patients"])


class PatientClinician(BaseModel):
    user_id: str
    name: str | None
    role: ClinicianRole


class ClinicianOption(BaseModel):
    user_id: str
    name: str


class PatientCliniciansResponse(BaseModel):
    clinicians: list[PatientClinician]
    #: Whether the caller may add, remove and transfer.
    can_manage: bool
    #: The practice's clinicians, for choosing whom to add or transfer to; empty unless can_manage.
    options: list[ClinicianOption]


class AddClinicianRequest(BaseModel):
    role: Literal[ClinicianRole.CO_TREATING]


class TransferRequest(BaseModel):
    to_user_id: uuid.UUID
    keep_previous_as_co_treating: bool = False


class _Client:
    """One client's grants as the caller is allowed to see them."""

    def __init__(self, user: User, schema: str, patient_id: uuid.UUID) -> None:
        self.session = get_db_session()
        self.patient_id = str(patient_id)
        self.members = practice_clinicians(self.session, schema)
        self.grants = live_grants(self.session, self.members, self.patient_id)
        if not self.grants:
            raise NotFoundError("Client not found", code="PATIENT_NOT_FOUND")
        self.can_manage = self.grants.get(user.id) == ClinicianRole.PRIMARY or _is_owner_or_admin(
            user
        )
        if not self.can_manage and user.id not in self.grants:
            raise NotFoundError("Client not found", code="PATIENT_NOT_FOUND")

    def require_manager(self) -> None:
        if not self.can_manage:
            raise NotFoundError("Client not found", code="PATIENT_NOT_FOUND")

    def require_member(self, user_id: str) -> None:
        if user_id not in self.members:
            raise UnprocessableEntityError(
                "That person is not a clinician in this practice", code="NOT_A_CLINICIAN"
            )

    def primary(self) -> str | None:
        return next((uid for uid, r in self.grants.items() if r == ClinicianRole.PRIMARY), None)

    def response(self) -> PatientCliniciansResponse:
        names = {uid: clinician_name(self.session, uid) for uid in self.members}
        grants = live_grants(self.session, self.members, self.patient_id)
        clinicians = [
            PatientClinician(user_id=uid, name=names[uid], role=role)
            for uid, role in grants.items()
        ]
        clinicians.sort(key=lambda c: (c.role != ClinicianRole.PRIMARY, (c.name or "").lower()))
        options = [
            ClinicianOption(user_id=uid, name=name)
            for uid, name in names.items()
            if name and self.can_manage
        ]
        options.sort(key=lambda o: o.name.lower())
        return PatientCliniciansResponse(
            clinicians=clinicians, can_manage=self.can_manage, options=options
        )


def _is_owner_or_admin(user: User) -> bool:
    practice_id = _resolve_practice_id_for(user)
    practice = get_db_session().get(PracticeRow, practice_id) if practice_id else None
    return practice is not None and is_owner_or_admin(practice, user)


def _schema(tenant_ctx: TenantContext) -> str:
    if not tenant_ctx.practice_schema:
        raise NotFoundError("Client not found", code="PATIENT_NOT_FOUND")
    return str(tenant_ctx.practice_schema)


@router.get("/{patient_id}/clinicians")
def list_patient_clinicians(
    patient_id: uuid.UUID,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    tenant_ctx: TenantContext = Depends(get_tenant_context),
    audit: AuditService = Depends(get_audit_service),
) -> PatientCliniciansResponse:
    """Who treats this client, primary first."""
    client = _Client(user, _schema(tenant_ctx), patient_id)
    audit.log(
        AuditAction.PATIENT_CLINICIANS_VIEWED,
        user,
        http_request,
        resource_type=ResourceType.PATIENT,
        resource_id=client.patient_id,
        patient_id=client.patient_id,
    )
    return client.response()


@router.put("/{patient_id}/clinicians/{user_id}")
def add_patient_clinician(
    patient_id: uuid.UUID,
    user_id: uuid.UUID,
    body: AddClinicianRequest,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    tenant_ctx: TenantContext = Depends(get_tenant_context),
    audit: AuditService = Depends(get_audit_service),
) -> PatientCliniciansResponse:
    """Give a clinician of the practice co-treating access. Adding twice changes nothing."""
    client = _Client(user, _schema(tenant_ctx), patient_id)
    client.require_manager()
    target = str(user_id)
    client.require_member(target)
    held = client.grants.get(target)
    if held == ClinicianRole.PRIMARY:
        raise ConflictError(
            "This clinician is the client's primary clinician", code="ALREADY_PRIMARY"
        )
    if held != body.role:
        grant(client.session, target, [client.patient_id], body.role, user.id, utc_now())
        audit.log(
            AuditAction.PATIENT_CLINICIAN_ADDED,
            user,
            http_request,
            resource_type=ResourceType.PATIENT,
            resource_id=client.patient_id,
            patient_id=client.patient_id,
            changes={"user_id": target, "role": body.role.value, "previous_role": held},
        )
    return client.response()


@router.delete("/{patient_id}/clinicians/{user_id}")
def remove_patient_clinician(
    patient_id: uuid.UUID,
    user_id: uuid.UUID,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    tenant_ctx: TenantContext = Depends(get_tenant_context),
    audit: AuditService = Depends(get_audit_service),
) -> PatientCliniciansResponse:
    """End a non-primary clinician's access to this client now."""
    client = _Client(user, _schema(tenant_ctx), patient_id)
    client.require_manager()
    target = str(user_id)
    held = client.grants.get(target)
    if held is None:
        raise NotFoundError("That clinician has no access to this client", code="NO_GRANT")
    if held == ClinicianRole.PRIMARY:
        raise ConflictError(
            "The primary clinician can't be removed; transfer the client instead",
            code="PRIMARY_NOT_REMOVABLE",
        )
    expire(client.session, client.patient_id, target, utc_now())
    audit.log(
        AuditAction.PATIENT_CLINICIAN_REMOVED,
        user,
        http_request,
        resource_type=ResourceType.PATIENT,
        resource_id=client.patient_id,
        patient_id=client.patient_id,
        changes={"user_id": target, "previous_role": held.value},
    )
    return client.response()


@router.post("/{patient_id}/transfer")
def transfer_patient(
    patient_id: uuid.UUID,
    body: TransferRequest,
    http_request: Request,
    user: User = Depends(require_baa_acceptance),
    tenant_ctx: TenantContext = Depends(get_tenant_context),
    audit: AuditService = Depends(get_audit_service),
) -> PatientCliniciansResponse:
    """Make another clinician of the practice this client's primary clinician."""
    client = _Client(user, _schema(tenant_ctx), patient_id)
    client.require_manager()
    receiver = str(body.to_user_id)
    client.require_member(receiver)
    previous = client.primary()
    if receiver == previous:
        return client.response()
    now = utc_now()
    try:
        # One savepoint: a 409 still commits the request, so neither write may survive alone.
        # The old primary row leaves the one-live-primary index before the new one enters it.
        with client.session.begin_nested():
            if previous is not None:
                if body.keep_previous_as_co_treating:
                    grant(
                        client.session,
                        previous,
                        [client.patient_id],
                        ClinicianRole.CO_TREATING,
                        user.id,
                        now,
                    )
                else:
                    expire(client.session, client.patient_id, previous, now)
            grant(
                client.session, receiver, [client.patient_id], ClinicianRole.PRIMARY, user.id, now
            )
    except IntegrityError as exc:
        raise ConflictError(
            "Someone else changed this client's clinicians; reload and try again",
            code="PRIMARY_CHANGED",
        ) from exc
    audit.log(
        AuditAction.PATIENT_TRANSFERRED,
        user,
        http_request,
        resource_type=ResourceType.PATIENT,
        resource_id=client.patient_id,
        patient_id=client.patient_id,
        changes={
            "from_user_id": previous,
            "to_user_id": receiver,
            "previous_kept_as": (
                ClinicianRole.CO_TREATING.value if body.keep_previous_as_co_treating else None
            ),
            "receiver_previous_role": client.grants.get(receiver),
        },
    )
    return client.response()
