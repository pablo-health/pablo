# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Connect, read and disconnect the practice's Google Drive for its weekly copy.

Any administrator reads the status; connecting and disconnecting also need
the hardware-key step-up. Google sends the administrator back to the Export
settings page, which hands the code and state to the callback under the same
signed-in session, so the state is checked against the person spending it.
"""

from __future__ import annotations

import logging
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request, Response, status
from pydantic import BaseModel

from ..api_errors import (
    BadRequestError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    UnprocessableEntityError,
)
from ..auth.route_access import subscription_exempt
from ..auth.service import get_tenant_context
from ..calendar_providers.oauth_state import (
    OAuthStateError,
    mint_state,
    state_nonce,
    verify_state,
)
from ..calendar_providers.pkce_store import (
    PkceStoreDownError,
    PkceStoreUnavailableError,
    remember_verifier,
    take_verifier,
)
from ..db import get_db_session
from ..db.drive_copy_models import PracticeDriveCopyRow
from ..drive_copy.attestation import ATTESTATION_STATEMENTS, CURRENT_ATTESTATION_VERSION
from ..drive_copy.google_drive import (
    DriveError,
    GoogleDriveClient,
    code_challenge,
    folder_url,
    new_code_verifier,
)
from ..drive_copy.store import RECONNECT_ERROR_CODES, AlreadyConnectedError, DriveCopyStore
from ..drive_copy.token_crypto import drive_token_key, read_refresh_token
from ..models import User  # noqa: TC001 — fastapi resolves the annotation at runtime
from ..models.audit import AuditAction, ResourceType
from ..services import AuditService, get_audit_service
from ..services.token_encryption import TokenEncryptionError, derive_subkey, encrypt_tokens
from ..settings import get_settings
from ..utcnow import utc_now
from .practice_export_admin import require_practice_export_admin

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/admin/drive-copy",
    tags=["admin"],
    # A practice copies its records in any subscription state.
    dependencies=[Depends(get_tenant_context), Depends(subscription_exempt)],
)

_STATE_PURPOSE = "google-drive-oauth-state"
_RETURN_PATH = "/dashboard/settings/export"

DriveCopyState = Literal["ok", "never_run", "failing", "reconnect_needed", "off"]


class Attestation(BaseModel):
    version: str
    text: str


class DriveCopyStatus(BaseModel):
    available: bool
    connected: bool
    account_email: str | None = None
    folder_url: str | None = None
    last_success_at: str | None = None
    last_run_at: str | None = None
    status: DriveCopyState
    attestation: Attestation


class ConnectRequest(BaseModel):
    attestation_version: str


class ConnectResponse(BaseModel):
    authorization_url: str


def get_drive_client() -> GoogleDriveClient | None:
    """The deployment's Drive client, or None without a client id and a usable token key."""
    settings = get_settings()
    if not settings.google_drive_client_id:
        return None
    try:
        drive_token_key()
    except TokenEncryptionError:
        return None
    return GoogleDriveClient(
        client_id=settings.google_drive_client_id,
        client_secret=settings.google_drive_client_secret.get_secret_value(),
        base_url=settings.google_drive_base_url if settings.is_development else None,
    )


def get_drive_copy_store() -> DriveCopyStore:
    return DriveCopyStore(get_db_session())


def _redirect_uri() -> str:
    return f"{get_settings().app_url.rstrip('/')}{_RETURN_PATH}"


def _state(row: PracticeDriveCopyRow | None, available: bool) -> DriveCopyState:
    if not available:
        return "off"
    if row is not None and read_refresh_token(row.refresh_token) is None:
        return "reconnect_needed"
    if row is None or row.last_run_at is None:
        return "never_run"
    if row.last_error_code in RECONNECT_ERROR_CODES:
        return "reconnect_needed"
    return "failing" if row.consecutive_failures else "ok"


def _status(row: PracticeDriveCopyRow | None, available: bool) -> DriveCopyStatus:
    return DriveCopyStatus(
        available=available,
        connected=row is not None,
        account_email=row.account_email if row else None,
        folder_url=folder_url(row.folder_id) if row else None,
        last_success_at=row.last_success_at.isoformat() if row and row.last_success_at else None,
        last_run_at=row.last_run_at.isoformat() if row and row.last_run_at else None,
        status=_state(row, available),
        attestation=Attestation(
            version=CURRENT_ATTESTATION_VERSION,
            text=ATTESTATION_STATEMENTS[CURRENT_ATTESTATION_VERSION],
        ),
    )


def _require_client(client: GoogleDriveClient | None) -> GoogleDriveClient:
    if client is None:
        raise NotFoundError("Google Drive is not set up on this deployment", code="NOT_AVAILABLE")
    return client


def _already_connected() -> ConflictError:
    return ConflictError("Google Drive is already connected", code="ALREADY_CONNECTED")


@router.get(
    "", response_model=DriveCopyStatus, dependencies=[Depends(require_practice_export_admin)]
)
def drive_copy_status(
    client: GoogleDriveClient | None = Depends(get_drive_client),
    store: DriveCopyStore = Depends(get_drive_copy_store),
) -> DriveCopyStatus:
    """Whether the practice's Drive is connected, and how its copies are going."""
    return _status(store.get(), client is not None)


@router.post("/connect", response_model=ConnectResponse)
def drive_copy_connect(
    body: ConnectRequest,
    admin: User = Depends(require_practice_export_admin),
    client: GoogleDriveClient | None = Depends(get_drive_client),
    store: DriveCopyStore = Depends(get_drive_copy_store),
) -> ConnectResponse:
    """Start the connect: where to send the administrator to approve it at Google."""
    drive = _require_client(client)
    if body.attestation_version != CURRENT_ATTESTATION_VERSION:
        raise UnprocessableEntityError(
            "The agreement wording has changed; read it again", code="ATTESTATION_OUTDATED"
        )
    if store.get() is not None:
        raise _already_connected()
    state = mint_state(derive_subkey(_STATE_PURPOSE), admin.id)
    verifier = new_code_verifier()
    remember_verifier(state_nonce(state), verifier)
    return ConnectResponse(
        authorization_url=drive.authorization_url(
            redirect_uri=_redirect_uri(), state=state, challenge=code_challenge(verifier)
        )
    )


def _drive_error(exc: DriveError) -> BadRequestError | ServiceUnavailableError:
    if exc.code == "GOOGLE_UNREACHABLE":
        return ServiceUnavailableError("Google could not be reached", code=exc.code)
    return BadRequestError("Google did not complete the connection", code=exc.code)


@router.get("/callback", response_model=DriveCopyStatus)
def drive_copy_callback(
    request: Request,
    code: str = Query(..., description="The authorization code Google returned"),
    state: str = Query("", description="The state minted when the connect started"),
    admin: User = Depends(require_practice_export_admin),
    client: GoogleDriveClient | None = Depends(get_drive_client),
    store: DriveCopyStore = Depends(get_drive_copy_store),
    audit: AuditService = Depends(get_audit_service),
) -> DriveCopyStatus:
    """Finish the connect: check the state, keep the grant, make the copies folder.

    A personal Google account (no hosted domain) is refused and nothing is
    stored; the grant it just made is withdrawn.
    """
    drive = _require_client(client)
    key = drive_token_key()
    try:
        verify_state(derive_subkey(_STATE_PURPOSE), state, admin.id)
        # Taken once, so a replayed state finds nothing here.
        verifier = take_verifier(state_nonce(state))
    except OAuthStateError as exc:
        logger.warning("drive_copy_callback_rejected_state")
        raise BadRequestError("Invalid state", code="INVALID_STATE") from exc
    except PkceStoreDownError:
        raise
    except PkceStoreUnavailableError as exc:
        raise BadRequestError(
            "This connection attempt expired. Connect again.", code="CONNECT_EXPIRED"
        ) from exc
    if store.get() is not None:
        raise _already_connected()

    try:
        grant = drive.exchange_code(code=code, redirect_uri=_redirect_uri(), verifier=verifier)
    except DriveError as exc:
        raise _drive_error(exc) from exc
    if grant.hosted_domain is None:
        drive.revoke(grant.refresh_token)
        raise UnprocessableEntityError(
            "This needs a Google Workspace account", code="WORKSPACE_ACCOUNT_REQUIRED"
        )
    try:
        folder_id = drive.create_folder(grant.access_token)
    except DriveError as exc:
        drive.revoke(grant.refresh_token)
        raise _drive_error(exc) from exc

    row = PracticeDriveCopyRow(
        id=str(uuid4()),
        connected_by_user_id=admin.id,
        account_email=grant.account_email,
        hosted_domain=grant.hosted_domain,
        refresh_token=encrypt_tokens({"refresh_token": grant.refresh_token}, key=key),
        folder_id=folder_id,
        attestation_version=CURRENT_ATTESTATION_VERSION,
        attested_at=utc_now(),
        enabled=True,
        consecutive_failures=0,
        kept_file_ids=[],
    )
    try:
        store.add(row)
    except AlreadyConnectedError as exc:
        drive.revoke(grant.refresh_token)
        raise _already_connected() from exc
    audit.log(
        AuditAction.DRIVE_COPY_CONNECTED,
        admin,
        request,
        resource_type=ResourceType.DRIVE_COPY,
        resource_id=row.id,
        changes={
            "account_email": grant.account_email,
            "hosted_domain": grant.hosted_domain,
            "folder_id": folder_id,
            "attestation_statement_version": CURRENT_ATTESTATION_VERSION,
            "attestation_statement": ATTESTATION_STATEMENTS[CURRENT_ATTESTATION_VERSION],
        },
    )
    logger.info("drive_copy_connected")
    return _status(row, available=True)


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
def drive_copy_disconnect(
    request: Request,
    admin: User = Depends(require_practice_export_admin),
    client: GoogleDriveClient | None = Depends(get_drive_client),
    store: DriveCopyStore = Depends(get_drive_copy_store),
    audit: AuditService = Depends(get_audit_service),
) -> Response:
    """Withdraw the grant at Google (best effort) and forget it. Copies in Drive stay."""
    row = store.get()
    if row is None:
        raise NotFoundError("Google Drive is not connected", code="NOT_CONNECTED")
    revoked = False
    if client is not None:
        token = read_refresh_token(row.refresh_token)
        if token is None:
            logger.warning("drive_copy_token_unreadable; disconnecting without revoke")
        else:
            revoked = client.revoke(token)
    store.delete()
    audit.log(
        AuditAction.DRIVE_COPY_DISCONNECTED,
        admin,
        request,
        resource_type=ResourceType.DRIVE_COPY,
        resource_id=row.id,
        changes={"revoked_at_google": revoked},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
