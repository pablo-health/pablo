# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A thin Google client for the Drive copy: the OAuth round trip, one folder, revoke.

The grant is ``drive.file`` only, so Pablo sees the files it created and
nothing else in the account. Failures raise :class:`DriveError` carrying a
code; Google's own message text never leaves this module, and neither does a
token. ``base_url`` points every call at a stand-in for Google under Google's
own paths, for the end-to-end harness.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import secrets
from dataclasses import dataclass
from typing import Any, NamedTuple

import httpx

logger = logging.getLogger(__name__)

DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
SCOPES: tuple[str, ...] = ("openid", "email", DRIVE_FILE_SCOPE)
"""Everything the connect asks for. Any broader Drive scope is a restricted one."""

FOLDER_NAME = "Pablo practice copies"
FOLDER_MIME_TYPE = "application/vnd.google-apps.folder"

_GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/auth"
_GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"  # noqa: S105 — an endpoint, not a secret
_GOOGLE_REVOKE = "https://oauth2.googleapis.com/revoke"
_GOOGLE_DRIVE_API = "https://www.googleapis.com/drive/v3"
_GOOGLE_ISSUERS = frozenset({"https://accounts.google.com", "accounts.google.com"})
_TIMEOUT_SECONDS = 15.0


def folder_url(folder_id: str) -> str:
    """Where an administrator opens the copies folder in Drive."""
    return f"https://drive.google.com/drive/folders/{folder_id}"


class DriveError(RuntimeError):
    """Google could not be reached, or refused or answered something unusable."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class DriveGrant(NamedTuple):
    """What a completed connect hands back. ``hosted_domain`` is None for a personal account."""

    access_token: str
    refresh_token: str
    account_email: str
    hosted_domain: str | None


def new_code_verifier() -> str:
    """A PKCE code verifier (RFC 7636: 43 to 128 unreserved characters)."""
    return secrets.token_urlsafe(64)


def code_challenge(verifier: str) -> str:
    """The S256 challenge sent with the authorization request."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _id_token_claims(id_token: str) -> dict[str, Any]:
    """The claims of an id_token received straight from the token endpoint.

    OpenID Connect lets a client that got the token over TLS from the issuer
    skip the signature check (Core 1.0, section 3.1.3.7); audience and issuer
    are still checked by the caller.
    """
    try:
        payload = id_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError, binascii.Error) as exc:
        raise DriveError("GOOGLE_ANSWER_UNREADABLE") from exc
    if not isinstance(claims, dict):
        raise DriveError("GOOGLE_ANSWER_UNREADABLE")
    return claims


@dataclass(frozen=True)
class GoogleDriveClient:
    """One deployment's Drive OAuth client. ``transport`` is for tests."""

    client_id: str
    client_secret: str
    base_url: str | None = None
    transport: httpx.BaseTransport | None = None

    def _url(self, google: str, stand_in_path: str) -> str:
        return f"{self.base_url.rstrip('/')}{stand_in_path}" if self.base_url else google

    def _post(self, url: str, **kwargs: Any) -> httpx.Response:
        with httpx.Client(transport=self.transport, timeout=_TIMEOUT_SECONDS) as http:
            try:
                return http.post(url, **kwargs)
            except httpx.HTTPError as exc:
                logger.warning("drive_copy_google_unreachable error=%s", type(exc).__name__)
                raise DriveError("GOOGLE_UNREACHABLE") from exc

    def authorization_url(self, *, redirect_uri: str, state: str, challenge: str) -> str:
        """Google's consent screen, asking for offline access so a refresh token comes back."""
        query = httpx.QueryParams(
            {
                "response_type": "code",
                "client_id": self.client_id,
                "redirect_uri": redirect_uri,
                "scope": " ".join(SCOPES),
                "state": state,
                "access_type": "offline",
                "prompt": "consent",
                "include_granted_scopes": "false",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{self._url(_GOOGLE_AUTH, '/o/oauth2/auth')}?{query}"

    def exchange_code(self, *, code: str, redirect_uri: str, verifier: str) -> DriveGrant:
        """Trade the authorization code for a grant, refusing one without ``drive.file``."""
        response = self._post(
            self._url(_GOOGLE_TOKEN, "/token"),
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "code_verifier": verifier,
            },
        )
        if response.status_code != httpx.codes.OK:
            logger.warning("drive_copy_token_refused status=%d", response.status_code)
            raise DriveError("GOOGLE_REFUSED")
        try:
            body = response.json()
            access_token = str(body["access_token"])
            refresh_token = str(body.get("refresh_token") or "")
            granted = set(str(body.get("scope") or "").split())
            claims = _id_token_claims(str(body["id_token"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise DriveError("GOOGLE_ANSWER_UNREADABLE") from exc
        refusal = None
        if DRIVE_FILE_SCOPE not in granted:
            refusal = "DRIVE_ACCESS_NOT_GRANTED"
        elif (
            claims.get("aud") != self.client_id
            or claims.get("iss") not in _GOOGLE_ISSUERS
            or not refresh_token
            or not claims.get("email")
        ):
            refusal = "GOOGLE_ANSWER_UNREADABLE"
        if refusal:
            # Google issued a grant Pablo will not keep, so withdraw it rather than leave it live.
            if refresh_token:
                self.revoke(refresh_token)
            raise DriveError(refusal)
        hosted_domain = claims.get("hd")
        return DriveGrant(
            access_token=access_token,
            refresh_token=refresh_token,
            account_email=str(claims["email"]),
            hosted_domain=str(hosted_domain) if hosted_domain else None,
        )

    def create_folder(self, access_token: str) -> str:
        """Make the copies folder in the account's Drive and return its id."""
        response = self._post(
            self._url(_GOOGLE_DRIVE_API, "/drive/v3") + "/files",
            params={"fields": "id"},
            json={"name": FOLDER_NAME, "mimeType": FOLDER_MIME_TYPE},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if response.status_code != httpx.codes.OK:
            logger.warning("drive_copy_folder_refused status=%d", response.status_code)
            raise DriveError("GOOGLE_REFUSED")
        try:
            return str(response.json()["id"])
        except (KeyError, TypeError, ValueError) as exc:
            raise DriveError("GOOGLE_ANSWER_UNREADABLE") from exc

    def revoke(self, token: str) -> bool:
        """Withdraw the grant at Google. Best effort: False when Google did not confirm."""
        try:
            response = self._post(self._url(_GOOGLE_REVOKE, "/revoke"), data={"token": token})
        except DriveError:
            return False
        if response.status_code != httpx.codes.OK:
            logger.warning("drive_copy_revoke_refused status=%d", response.status_code)
            return False
        return True
