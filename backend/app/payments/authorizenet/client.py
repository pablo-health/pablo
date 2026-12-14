# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""One call to the Authorize.Net JSON API.

The gateway validates JSON against its XML schema, so every object's keys must
be in schema order: callers build bodies as dicts in that order. Responses
start with a UTF-8 byte-order mark. An API error comes back as HTTP 200 with
``messages.resultCode`` ``Error``; this module returns it, and the caller
decides what it means. Logs carry the request name and error code only.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import HTTPException, status

from ...settings import get_settings

if TYPE_CHECKING:
    from ..provider import PaymentCredentials

logger = logging.getLogger(__name__)

SANDBOX_API_BASE = "https://apitest.authorize.net"
PRODUCTION_API_BASE = "https://api.authorize.net"
_TIMEOUT_SECONDS = 20.0

#: A charge must never be sent twice by this client: the gateway has no
#: idempotency key, so only reads are retried.
_UNREPEATABLE = frozenset({"createTransactionRequest"})


class GatewayTimeoutError(HTTPException):
    """The gateway did not answer in time; whether it acted is unknown."""


def _http_client() -> httpx.Client:
    return httpx.Client(timeout=_TIMEOUT_SECONDS)


def api_url(credentials: PaymentCredentials) -> str:
    base = get_settings().authorizenet_api_base_url or (
        SANDBOX_API_BASE if credentials.sandbox else PRODUCTION_API_BASE
    )
    return f"{base.rstrip('/')}/xml/v1/request.api"


def request_body(
    credentials: PaymentCredentials, request_name: str, body: dict[str, Any]
) -> dict[str, Any]:
    """The request as sent: the merchant's authentication first, as the schema orders it."""
    auth = {"name": credentials.api_login_id, "transactionKey": credentials.secret_key}
    return {request_name: {"merchantAuthentication": auth, **body}}


def anet_request(
    credentials: PaymentCredentials, request_name: str, body: dict[str, Any]
) -> dict[str, Any]:
    """POST one request; return the parsed response, API errors included.

    Raises ``HTTPException(502)`` when the gateway cannot be reached or answers
    with something that is not a response, :class:`GatewayTimeoutError` (a 502)
    on a timeout.
    """
    content = json.dumps(request_body(credentials, request_name, body)).encode()
    attempts = 1 if request_name in _UNREPEATABLE else 2
    for attempt in range(attempts):
        try:
            with _http_client() as client:
                response = client.post(
                    api_url(credentials),
                    content=content,
                    headers={"Content-Type": "application/json"},
                )
            response.raise_for_status()
            parsed = json.loads(response.content.decode("utf-8-sig"))
        except httpx.TimeoutException:
            if attempt + 1 < attempts:
                continue
            logger.error("authorizenet_timeout request=%s", request_name)
            raise GatewayTimeoutError(
                status.HTTP_502_BAD_GATEWAY, "Could not reach the card processor."
            ) from None
        except httpx.HTTPStatusError as exc:
            logger.error(
                "authorizenet_http_error request=%s status=%d",
                request_name,
                exc.response.status_code,
            )
            break
        except (httpx.RequestError, ValueError) as exc:
            if attempt + 1 < attempts and isinstance(exc, httpx.RequestError):
                continue
            logger.error("authorizenet_unreachable request=%s err=%s", request_name, type(exc))
            break
        if isinstance(parsed, dict):
            return parsed
        logger.error("authorizenet_bad_response request=%s", request_name)
        break
    raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not reach the card processor.")


def error_code(response: dict[str, Any]) -> str | None:
    """The first API error code (``E000xx``), or ``None`` when the request succeeded."""
    messages = response.get("messages") or {}
    if messages.get("resultCode") == "Ok":
        return None
    for message in messages.get("message") or []:
        if isinstance(message, dict) and message.get("code"):
            return str(message["code"])
    return "unknown"


def error_text(response: dict[str, Any]) -> str:
    messages = response.get("messages") or {}
    texts = [str(m.get("text") or "") for m in messages.get("message") or [] if isinstance(m, dict)]
    return " ".join(texts)


def api_error(response: dict[str, Any], request_name: str) -> HTTPException:
    """The 502 for an API error the caller has no answer for, logged by code."""
    logger.error("authorizenet_api_error code=%s request=%s", error_code(response), request_name)
    return HTTPException(status.HTTP_502_BAD_GATEWAY, "The card processor rejected the request.")
