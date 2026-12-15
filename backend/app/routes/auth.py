# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Auth-adjacent endpoints: native app code exchange (RFC 8252) and
session liveness.

The native code-exchange endpoints do NOT require authentication — they
run before the user has a JWT. The session-liveness endpoints require a
verified token but deliberately skip MFA and the idle-session touch
(see ``get_session_peek_claims``).
"""

import logging
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Request
from firebase_admin import auth as firebase_auth
from pydantic import BaseModel

from ..api_errors import BadRequestError, ForbiddenError, UnauthorizedError
from ..auth import idle_session
from ..auth.firebase_init import initialize_firebase_app
from ..auth.providers import second_factor_satisfied
from ..auth.route_security import truly_public
from ..auth.service import get_current_user_no_mfa, get_session_peek_claims
from ..auth.sign_out_everywhere import sign_out_everywhere
from ..db import arm_current_user_id, get_db_session, set_tenant_schema
from ..logging_config import bind_log_user_id
from ..models.audit import AuditAction
from ..models.companion_device import CompanionEnrollment
from ..models.user import User
from ..rate_limit import require_rate_limit
from ..repositories import IdentityRepository, get_identity_repository
from ..services import AuditService, get_audit_service
from ..services.auth_code_store import create_auth_code, exchange_auth_code
from ..services.companion_device_service import (
    DeviceRevokedError,
    InvalidDeviceJWKError,
    get_companion_device_service,
)
from ..services.session_generation_worker import resolve_tenant_schema_for_user
from ..settings import get_settings
from ..version_check import check_client_version

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])


# --- Native App Code Exchange (RFC 8252) ---

ALLOWED_NATIVE_SCHEMES = {"pablohealth", "therapyrecorder"}


def _is_valid_native_redirect_uri(uri: str) -> bool:
    """Validate that the redirect URI is an allowed native app callback."""
    try:
        parsed = urlparse(uri)
    except Exception:
        logger.debug("Failed to parse native redirect URI")
        return False
    if parsed.scheme in ALLOWED_NATIVE_SCHEMES:
        return True
    # Allow loopback for native apps (RFC 8252 Section 7.3)
    return parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1")


class CreateAuthCodeRequest(BaseModel):
    id_token: str
    refresh_token: str
    redirect_uri: str


class CreateAuthCodeResponse(BaseModel):
    code: str


class ExchangeAuthCodeRequest(BaseModel):
    code: str
    redirect_uri: str
    # Optional companion device enrollment payload. Present when the
    # native app is registering its install on first OAuth; absent for
    # legacy clients that pre-date the THERAPY-xo0o rollout. When
    # present we persist a row in platform.companion_devices and bind
    # the supplied JWK to the user — used by the DPoP middleware
    # (THERAPY-6qtr) to verify per-request proofs.
    enrollment: CompanionEnrollment | None = None


EnrollmentStatus = Literal["enrolled", "failed"]


class ExchangeAuthCodeResponse(BaseModel):
    id_token: str
    refresh_token: str
    # Outcome of the enrollment payload, so the companion can tell the
    # clinician and offer a retry instead of the failure only reaching the
    # server log. None when the request carried no payload. Sign-in
    # succeeds either way.
    enrollment: EnrollmentStatus | None = None


@router.post("/native/code", response_model=CreateAuthCodeResponse)
def create_native_code(
    request: CreateAuthCodeRequest,
    http_request: Request,
    _: None = Depends(require_rate_limit),
    _public: None = Depends(truly_public),
) -> CreateAuthCodeResponse:
    """Generate a one-time authorization code for native app auth.

    The frontend calls this after Firebase authentication succeeds,
    passing the tokens. Returns an opaque code (60s TTL, single-use)
    that the native app exchanges for tokens via /native/exchange.

    The id_token is verified server-side before issuing a code to
    prevent storing arbitrary or forged payloads.
    """
    # Block outdated desktop clients before processing auth
    check_client_version(http_request)

    if not _is_valid_native_redirect_uri(request.redirect_uri):
        raise BadRequestError("Invalid redirect_uri.")

    # Verify the Firebase id_token before issuing a code.
    initialize_firebase_app()
    try:
        decoded_token = firebase_auth.verify_id_token(request.id_token, check_revoked=True)
    except Exception as err:
        logger.warning("Native code request with invalid Firebase JWT")
        logger.debug("Firebase JWT verify error detail: %s", err)
        raise UnauthorizedError("Invalid or expired id_token.") from err

    # This path issues the native auth code without going through require_mfa,
    # so it checks the second factor here directly, using the same
    # second_factor_satisfied() the verifier uses.
    settings = get_settings()
    if (
        settings.require_mfa
        and not settings.is_development
        and not second_factor_satisfied(decoded_token)
    ):
        raise ForbiddenError("Multi-factor authentication is required", code="MFA_REQUIRED")

    code = create_auth_code(
        id_token=request.id_token,
        refresh_token=request.refresh_token,
        redirect_uri=request.redirect_uri,
        firebase_uid=decoded_token.get("uid"),
    )
    return CreateAuthCodeResponse(code=code)


@router.post("/native/exchange", response_model=ExchangeAuthCodeResponse)
def exchange_native_code(
    request: ExchangeAuthCodeRequest,
    http_request: Request,
    audit: AuditService = Depends(get_audit_service),
    _: None = Depends(require_rate_limit),
    _public: None = Depends(truly_public),
) -> ExchangeAuthCodeResponse:
    """Exchange a one-time authorization code for tokens.

    Called by the native app after receiving the code via redirect.
    Codes are single-use and expire after 60 seconds.

    If the native app includes an ``enrollment`` payload (companion
    install_id + Secure-Enclave / TPM public key), this is also the
    enrollment point: we persist a ``companion_devices`` row keyed to
    the authenticated user and the install_id. Several users may enroll
    the same install; each gets their own row. See THERAPY-xo0o.
    """
    entry = exchange_auth_code(request.code)
    if entry is None:
        raise BadRequestError("Invalid or expired authorization code.")
    # Validate redirect_uri matches what was bound at code creation
    if entry.redirect_uri != request.redirect_uri:
        raise BadRequestError("redirect_uri mismatch.")

    enrollment: EnrollmentStatus | None = None
    if request.enrollment is not None:
        enrollment = _enroll_companion_device(entry.firebase_uid, request.enrollment)

    # The recording app was opened and signed in: record it in the user's
    # own trail, and the device enrollment with it. Best-effort — a sign-in
    # must not be refused because the audit store hiccuped.
    user_id = _arm_audit_trail_for(entry.firebase_uid)
    if user_id is not None:
        try:
            audit.log_account_security_event(
                AuditAction.COMPANION_SIGNED_IN,
                user_id,
                http_request,
                changes={
                    "enrollment": enrollment or "not_requested",
                    "platform": request.enrollment.platform if request.enrollment else None,
                },
            )
            if request.enrollment is not None and enrollment == "enrolled":
                audit.log_account_security_event(
                    AuditAction.COMPANION_DEVICE_ENROLLED,
                    user_id,
                    http_request,
                    changes={
                        "install_id": request.enrollment.install_id,
                        "platform": request.enrollment.platform,
                        "key_storage": request.enrollment.key_storage,
                    },
                )
        except Exception:
            logger.warning("companion_sign_in_audit_failed user_id=%s", user_id, exc_info=True)

    return ExchangeAuthCodeResponse(
        id_token=entry.id_token,
        refresh_token=entry.refresh_token,
        enrollment=enrollment,
    )


# --- Session liveness ---


class SessionStatusResponse(BaseModel):
    """Idle-session liveness for the caller's own session.

    ``enforced`` False means the server-side idle control is off (dev
    mode / no Redis) and the client should fall back to its local
    activity clock. ``seconds_remaining`` is time left before the
    session idles out absent further authenticated requests.
    """

    enforced: bool
    active: bool
    seconds_remaining: int | None = None


def _session_status(peeked: idle_session.SessionPeek) -> SessionStatusResponse:
    return SessionStatusResponse(
        enforced=peeked.enforced,
        active=peeked.active,
        seconds_remaining=peeked.seconds_remaining,
    )


@router.get("/session", response_model=SessionStatusResponse)
def get_session_status(
    claims: dict[str, Any] = Depends(get_session_peek_claims),
) -> SessionStatusResponse:
    """Read-only session liveness check.

    Deliberately does NOT refresh the idle heartbeat — the frontend idle
    controller calls this on dashboard entry, tab restore, and on a
    poll, and the act of checking must not keep the session alive.
    """
    return _session_status(idle_session.peek(claims))


@router.post("/session/touch", response_model=SessionStatusResponse)
def touch_session(
    claims: dict[str, Any] = Depends(get_session_peek_claims),
) -> SessionStatusResponse:
    """Explicit keep-alive: refresh the idle heartbeat and report the
    resulting session state.

    Backs the idle-warning dialog's "Stay Signed In" button and the
    frontend's activity-driven keep-alive, so locally-active users
    (e.g. typing a long note with no API traffic) don't idle out
    server-side. Raises 401 IDLE_TIMEOUT if the session already
    expired — staying signed in past the window requires a fresh
    sign-in, same as any other request.
    """
    idle_session.check_and_touch(claims)
    return _session_status(idle_session.peek(claims))


@router.post("/sign-out", status_code=204)
def sign_out(
    request: Request,
    user: User = Depends(get_current_user_no_mfa),
    identity_repo: IdentityRepository = Depends(get_identity_repository),
    audit: AuditService = Depends(get_audit_service),
) -> None:
    """Sign the caller out on every device, before the frontend clears its cookies.

    An account with no Firebase identity (an OIDC deployment) has nothing to
    revoke here: its issuer ends the session.
    """
    firebase_uid = identity_repo.get_subject_id(user.id, "firebase")
    if firebase_uid is None:
        return
    sign_out_everywhere(firebase_uid)
    audit.log_account_security_event(
        AuditAction.SIGNED_OUT_EVERYWHERE, user.id, request, changes={"reason": "sign_out"}
    )


def _arm_audit_trail_for(firebase_uid: str | None) -> str | None:
    """Point this request's session at the user's own practice, for an audit write.

    Same shape as the passkey sign-in record: the route is public, so the
    request sits on the default schema until the user's practice is resolved
    and the session re-armed. Returns the internal user id, or ``None`` when
    there is no trail to write to (an unknown account, or one with no
    practice, as on a self-hosted install with no tenant). Never raises.
    """
    if firebase_uid is None:
        return None
    try:
        found = get_identity_repository().get_user_id("firebase", firebase_uid)
        if found is None:
            return None
        user_id = str(found)
        bind_log_user_id(user_id)
        schema = resolve_tenant_schema_for_user(user_id)
        if schema is None:
            logger.info("companion_sign_in_no_tenant user_id=%s", user_id)
            return None
        session = get_db_session()
        set_tenant_schema(session, schema)
        arm_current_user_id(session, user_id)
    except Exception:
        logger.warning("companion_sign_in_audit_arm_failed", exc_info=True)
        return None
    return user_id


def _enroll_companion_device(
    firebase_uid: str | None, enrollment: CompanionEnrollment
) -> EnrollmentStatus:
    """Persist a companion device row, mapping firebase_uid → pablo user_id.

    Failures here do NOT block the token exchange — a stale or invalid
    payload should not prevent the user from getting their tokens. The
    outcome is returned so the exchange response can report it: until a
    device is enrolled the web app cannot tell the companion is installed,
    so a silent failure leaves the clinician looking at a download prompt
    for an app they already have.
    """
    if firebase_uid is None:
        # Legacy in-flight code (pre-deploy) — no uid stashed; skip.
        logger.info("companion_enrollment_skipped reason=missing_firebase_uid")
        return "failed"
    try:
        pablo_user_id = get_identity_repository().resolve_or_create("firebase", firebase_uid)
        get_companion_device_service().enroll(pablo_user_id, enrollment)
    except InvalidDeviceJWKError as err:
        logger.warning(
            "companion_enrollment_rejected reason=invalid_jwk install_id=%s detail=%s",
            enrollment.install_id,
            err,
        )
    except DeviceRevokedError:
        logger.warning(
            "companion_enrollment_rejected reason=revoked install_id=%s",
            enrollment.install_id,
        )
    except Exception:
        logger.exception("companion_enrollment_failed install_id=%s", enrollment.install_id)
    else:
        return "enrolled"
    return "failed"
