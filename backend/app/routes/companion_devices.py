# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The signed-in clinician's enrolled Pablo Companion installs: list and revoke."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from ..api_errors import NotFoundError
from ..auth.route_access import subscription_exempt
from ..auth.service import get_current_user
from ..models.audit import AuditAction
from ..services import AuditService, get_audit_service
from ..services.companion_device_service import (
    CompanionDeviceService,
    get_companion_device_service,
)

if TYPE_CHECKING:
    from ..models import User

router = APIRouter(prefix="/api/users", tags=["users"])


def get_companion_device_service_dep() -> CompanionDeviceService:
    """The service, as a dependency tests can override with an in-memory one."""
    return get_companion_device_service()


class CompanionDeviceItem(BaseModel):
    """One enrolled companion install, as surfaced to the dashboard.

    No PHI: ``jkt_fingerprint`` is a 12-char fragment of a public-key
    hash (a non-secret recognizer like "Mac Mini · a3f9c2e1xxxx").
    ``hostname_hash`` and the full JWK are intentionally omitted.
    """

    install_id: str
    platform: str
    os_version: str | None = None
    enrolled_at: str
    last_seen: str
    jkt_fingerprint: str | None = None


@router.get(
    "/me/devices",
    response_model=list[CompanionDeviceItem],
    dependencies=[Depends(subscription_exempt)],
)
def list_my_devices(
    user: User = Depends(get_current_user),
    device_service: CompanionDeviceService = Depends(get_companion_device_service_dep),
) -> list[CompanionDeviceItem]:
    """List the caller's enrolled (non-revoked) companion installs.

    Powers the dashboard's smart detection (render "Start Session" vs
    "Download Pablo Companion"). Not gated by ``ENABLE_LAUNCH_INTENT`` —
    independently safe (returns only the caller's own non-PHI device
    metadata) and needed even while the launch flow is dark.

    ``companion_devices`` is a platform/shared table (no RLS), so no
    tenant context is required; the ``user_id`` filter inside
    ``list_devices`` is the access-control boundary.
    """
    devices = device_service.list_devices(user.id)
    return [
        CompanionDeviceItem(
            install_id=d.install_id,
            platform=d.platform,
            os_version=d.os_version,
            enrolled_at=_iso_utc(d.enrolled_at),
            last_seen=_iso_utc(d.last_seen),
            jkt_fingerprint=d.jkt[:12] if d.jkt else None,
        )
        for d in devices
    ]


@router.delete(
    "/me/devices/{install_id}", status_code=204, dependencies=[Depends(subscription_exempt)]
)
def revoke_my_device(
    install_id: str,
    http_request: Request,
    user: User = Depends(get_current_user),
    device_service: CompanionDeviceService = Depends(get_companion_device_service_dep),
    audit: AuditService = Depends(get_audit_service),
) -> None:
    """Revoke one of the caller's own companion installs.

    Its proofs are refused from the next request, and signing in on it again
    does not re-enroll it. 404 when the caller has no active enrollment of it.
    """
    if not device_service.revoke(user.id, install_id):
        raise NotFoundError("Device not found")
    audit.log_account_security_event(
        AuditAction.COMPANION_DEVICE_REVOKED,
        user.id,
        http_request,
        changes={"install_id": install_id},
    )


def _iso_utc(value: datetime) -> str:
    """Render a datetime as ISO-8601 UTC with a trailing ``Z``."""
    return value.isoformat().replace("+00:00", "Z")
