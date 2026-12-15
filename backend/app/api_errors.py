# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Typed API error hierarchy and FastAPI exception handlers.

Routes raise these (or service exceptions that inherit from them), and a
single handler emits the standard JSON envelope:

    {"error": {"code": "...", "message": "...", "details": {...}}}

This replaces the inline `raise HTTPException(detail={"error": ...})`
boilerplate that was scattered across the routes layer.
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .logging_config import (
    LOG_HTTP_REQUEST_EXTRA,
    LogHttpRequest,
    RequestLogIdentity,
    record_log_outcome,
)
from .request_context import extract_request_context

_auth_logger = logging.getLogger("pablo.auth")
_logger = logging.getLogger("pablo.unhandled")

#: Sent when the request carried no credential at all. Not a code any raiser
#: uses — this module infers it, because the distinction it draws is the one
#: that separates an attacker from a browser (see :func:`_log_auth_failed`).
NO_CREDENTIALS = "NO_CREDENTIALS"

# Codes that look like "auth failed" but are expected, benign session
# states rather than a brute-force / bad-token signal — excluded from the
# auth_failed counter so the spike alert isn't polluted by ordinary users:
#   - MFA_REQUIRED: the first-login state before MFA enrolment.
#   - IDLE_TIMEOUT: the activity heartbeat lapsed; the session aged out.
#   - TOKEN_EXPIRED: the client fell behind on ID-token refresh. An expired
#     token carries no attack value (it is rejected on its own), and a
#     single dashboard load fans out enough parallel requests to trip the
#     per-IP spike threshold by itself the moment the token expires.
#   - NO_CREDENTIALS: nothing was presented to reject. A browser opening the
#     app asks "am I signed in?" before it can know, and the answer is a 401;
#     counting that as an attack counts the front door for being a door.
#   - FEATURE_NOT_ENABLED / SUBSCRIPTION_REQUIRED: authorisation denials about
#     ENTITLEMENT, not identity. The caller proved who they are and was told
#     this feature is not theirs, which is a gate working, not a credential
#     being guessed.
#   - EMAIL_NOT_VERIFIED: a valid token for an address the provider has not
#     verified yet. The person is who they say they are and is being asked
#     to verify, the same first-login class as MFA_REQUIRED. Every practice
#     route refuses the session with this code, so one dashboard load fans
#     out enough parallel 403s (each retried once with a fresh token) to pass
#     the per-IP spike threshold from a single browser: 38 in 90 seconds
#     paged the brute-force alert on 2026-11-01.
#   - NOT_PRACTICE_ADMIN: a signed-in clinician who is not an owner or admin.
#     The desk asks for the practice summary on every load and expects this
#     403, so in a shared office it would read as a credential spike.
# Genuinely suspicious codes (INVALID_TOKEN, TOKEN_REVOKED, USER_DISABLED)
# still count — those are the signal the alert exists to catch.
_AUTH_FAILED_EXEMPT_CODES: frozenset[str] = frozenset(
    {
        "MFA_REQUIRED",
        "IDLE_TIMEOUT",
        "TOKEN_EXPIRED",
        NO_CREDENTIALS,
        "FEATURE_NOT_ENABLED",
        "SUBSCRIPTION_REQUIRED",
        "EMAIL_NOT_VERIFIED",
        "NOT_PRACTICE_ADMIN",
    }
)


class APIError(Exception):
    """Base class for API errors that map to a JSON envelope response."""

    status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    code: str = "INTERNAL_ERROR"

    default_message: str = "An error occurred"

    def __init__(
        self,
        message: str | None = None,
        details: dict[str, Any] | None = None,
        *,
        code: str | None = None,
    ) -> None:
        self.message = message if message is not None else self.default_message
        self.details = details or {}
        if code is not None:
            self.code = code
        super().__init__(self.message)


class BadRequestError(APIError):
    status_code = status.HTTP_400_BAD_REQUEST
    code = "BAD_REQUEST"


class UnauthorizedError(APIError):
    status_code = status.HTTP_401_UNAUTHORIZED
    code = "UNAUTHORIZED"


class ForbiddenError(APIError):
    status_code = status.HTTP_403_FORBIDDEN
    code = "FORBIDDEN"


class NotFoundError(APIError):
    status_code = status.HTTP_404_NOT_FOUND
    code = "NOT_FOUND"


class ConflictError(APIError):
    status_code = status.HTTP_409_CONFLICT
    code = "CONFLICT"


class GoneError(APIError):
    """What the request names existed and is no longer usable (a spent link)."""

    status_code = status.HTTP_410_GONE
    code = "GONE"


class UnprocessableEntityError(APIError):
    status_code = 422
    code = "UNPROCESSABLE_ENTITY"


class ServerError(APIError):
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    code = "INTERNAL_ERROR"


class ServiceUnavailableError(APIError):
    """A dependency we do not run is not answering right now.

    Distinct from ServerError: nothing here is broken, and the honest thing to
    tell a caller is "try again", not "we failed". Retryable by definition,
    which is why it carries 503 rather than 500.
    """

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "SERVICE_UNAVAILABLE"


def _envelope(exc: APIError) -> dict[str, Any]:
    return {
        "error": {
            "code": exc.code,
            "message": exc.message,
            "details": exc.details,
        }
    }


def _extract_error_code(detail: object) -> str:
    """Pull the envelope error.code out of an HTTPException detail, if present.

    Auth raises ``HTTPException(detail={"error": {"code": "TOKEN_EXPIRED", ...}})``
    today, but some legacy sites pass a plain string. Tolerate both.
    """
    if isinstance(detail, dict):
        err = detail.get("error")
        if isinstance(err, dict):
            code = err.get("code")
            if isinstance(code, str):
                return code
    return "UNKNOWN"


def _log_auth_failed(request: Request, exc: StarletteHTTPException) -> None:
    """Emit a structured ``event=auth_failed`` record for 401/403 responses.

    Feeds the auth-failure-spike Cloud Monitoring alert (THERAPY-8uww):
    >20 occurrences with the same ``source_ip`` in 5 min trips the
    notification channel. Stays PHI-free — the only identifiers are
    the rejection reason code and the request source IP.

    Best-effort: a failure to log must not turn a 401 into a 500, so
    any exception inside the emit is swallowed.
    """
    try:
        code = _auth_failure_code(request, exc)
        if code in _AUTH_FAILED_EXEMPT_CODES:
            return
        ip, ua = extract_request_context(request)
        _auth_logger.warning(
            "auth failed: %s",
            code,
            extra={
                "event": "auth_failed",
                "reason": code,
                "source_ip": ip,
                "user_agent": ua,
                "status_code": exc.status_code,
            },
        )
    except Exception:
        # Don't shadow the original auth failure if logging itself breaks.
        _auth_logger.exception("auth_failed emit raised")


def _auth_failure_code(request: Request, exc: StarletteHTTPException) -> str:
    """The envelope code of a 401/403, or ``NO_CREDENTIALS`` when nothing was sent."""
    code = _extract_error_code(exc.detail)
    if code == "UNKNOWN" and not request.headers.get("authorization"):
        # Nothing was presented, so nothing was rejected. Credential
        # attacks require a credential: stuffing, spraying and replay all
        # SEND something and see what sticks. A request with no
        # Authorization header is a client that has not signed in yet, and
        # on this deployment that is the overwhelming majority of 401s —
        # the app asks /api/auth/session whether it has a session before it
        # can possibly know, and every page boot fans out a handful more.
        #
        # Inferred rather than raised because the raisers here are
        # framework-level: fastapi's own security dependency answers with a
        # plain-string detail, which carries no envelope code and so
        # arrived as UNKNOWN — matching nothing in the exempt set and
        # counting every unauthenticated page load as attack signal.
        #
        # Auth on this deployment is bearer-only (no cookie is ever read
        # for it), so the header's absence is the whole test.
        return NO_CREDENTIALS
    return code


def _http_error_code(request: Request, exc: StarletteHTTPException) -> str:
    """A fixed code for an HTTPException, for the access line.

    The envelope code when the raiser gave one; otherwise ``HTTP_<status>``.
    A plain-string detail is never used: it is free text and can name things.
    """
    if exc.status_code in (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN):
        code = _auth_failure_code(request, exc)
    else:
        code = _extract_error_code(exc.detail)
    return f"HTTP_{exc.status_code}" if code == "UNKNOWN" else code


#: A validation error's ``loc`` names the schema's fields, but a dict-typed
#: field puts the CLIENT's key in the path too, and that key is free text.
#: Only identifier-shaped segments are kept; anything else becomes ``*``.
_FIELD_SEGMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_MAX_ERROR_FIELDS = 20


def _validation_error_fields(exc: RequestValidationError) -> tuple[str, ...]:
    """The dotted field paths a validation failure named — never the values."""
    paths: list[str] = []
    for error in exc.errors():
        segments = [
            str(part)
            if isinstance(part, int) or (isinstance(part, str) and _FIELD_SEGMENT.match(part))
            else "*"
            for part in error.get("loc", ())
        ]
        path = ".".join(segments)
        if path and path not in paths:
            paths.append(path)
        if len(paths) >= _MAX_ERROR_FIELDS:
            break
    return tuple(paths)


def _unhandled_log_extra(request: Request) -> dict[str, object]:
    """Fields for the unhandled-exception record, including the route.

    ``JSONFormatter`` normally fills ``route_template`` from a contextvar, but
    that contextvar is empty for a whole class of failures: a sync route runs
    in a threadpool, which does not inherit the request's context, so anything
    raised under ``run_sync_in_worker_thread`` logged its traceback with no
    route on it at all. The most useful line we emit could not be attributed to
    an endpoint.

    The route is right here on the request, so read it here. The formatter
    skips an ``extra`` key it has already filled from a contextvar, so this
    fills the gap without overriding the request-scoped value where that works.

    The TEMPLATE, never ``request.url.path`` — the concrete path carries record
    ids, and this line lands in a log stream read outside the request.
    """
    extra: dict[str, object] = {"http_method": request.method}
    template = getattr(request.scope.get("route"), "path", None)
    if isinstance(template, str) and template:
        extra["route_template"] = template
    # This handler runs outside ``RequestContextMiddleware``, whose contextvars
    # are already reset by the time an unhandled exception reaches it, so the
    # request id and the caller's identity come from ``request.state``. Ids
    # only — the internal user id and the practice id, never an email.
    request_id = getattr(request.state, "request_id", None)
    if isinstance(request_id, str):
        extra["request_id"] = request_id
    identity = getattr(request.state, "log_identity", None)
    if isinstance(identity, RequestLogIdentity):
        if identity.user_id is not None:
            extra["user_id"] = identity.user_id
        if identity.tenant_id is not None:
            extra["tenant_id"] = identity.tenant_id
    # The request's trace and method, for the log's trace field and the error
    # report's context; this handler is what answers the 500.
    http_request = getattr(request.state, "log_http_request", None)
    if isinstance(http_request, LogHttpRequest):
        extra[LOG_HTTP_REQUEST_EXTRA] = replace(
            http_request, response_status_code=status.HTTP_500_INTERNAL_SERVER_ERROR
        )
    return extra


def register_exception_handlers(app: FastAPI) -> None:
    """Wire APIError subclasses to the JSON-envelope response."""

    @app.exception_handler(APIError)
    async def _api_error_handler(_request: Request, exc: APIError) -> JSONResponse:
        record_log_outcome(
            error_code=exc.code,
            auth_failure=exc.code if exc.status_code == status.HTTP_401_UNAUTHORIZED else None,
        )
        return JSONResponse(status_code=exc.status_code, content=_envelope(exc))

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """FastAPI's own 422 response, with the failing field paths recorded."""
        record_log_outcome(
            error_code="VALIDATION_ERROR", error_fields=_validation_error_fields(exc)
        )
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        """Pass-through that also emits ``event=auth_failed`` on 401/403.

        Preserves FastAPI's default response shape by delegating rendering
        to :func:`fastapi.exception_handlers.http_exception_handler` — we
        only piggy-back logging onto it. Registered for
        ``StarletteHTTPException`` so it catches both raw Starlette and
        FastAPI ``HTTPException`` (FastAPI's is a subclass).
        """
        if exc.status_code >= status.HTTP_400_BAD_REQUEST:
            code = _http_error_code(request, exc)
            record_log_outcome(
                error_code=code,
                auth_failure=code if exc.status_code == status.HTTP_401_UNAUTHORIZED else None,
            )
        if exc.status_code in (
            status.HTTP_401_UNAUTHORIZED,
            status.HTTP_403_FORBIDDEN,
        ):
            _log_auth_failed(request, exc)
        # http_exception_handler returns Response | JSONResponse;
        # mypy is happy with the type because both inherit from Response.
        response = await http_exception_handler(request, exc)
        return response  # type: ignore[return-value]  # the handler returns a Response subclass; JSONResponse and Response share a base

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """Last-resort handler for anything not raised as an APIError/HTTPException.

        Without this, an unexpected exception escapes to Starlette's
        ``ServerErrorMiddleware``, which prints a multi-line traceback to
        stderr — each line lands as a separate Cloud Logging entry, and none
        carry the request context. Logging here instead routes through the
        configured ``JSONFormatter`` (see ``logging_config``): the whole
        traceback rides one record's ``exc_info`` field, alongside
        ``error_class`` and the request-scoped ``request_id`` /
        ``route_template`` / ``user_id`` / ``tenant_id`` (see
        ``_unhandled_log_extra``) — one structured
        entry per 500. The response body stays a generic envelope so internals
        never leak to the client. ``route_template`` (the matched path
        pattern, not the concrete URL) is what gets logged, so no
        patient-level id from the path reaches the log.
        """
        _logger.error(
            "unhandled_exception",
            exc_info=exc,
            extra=_unhandled_log_extra(request),
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": "An internal error occurred",
                    "details": {},
                }
            },
        )
