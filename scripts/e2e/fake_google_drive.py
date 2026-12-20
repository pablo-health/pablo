# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A stand-in for Google — OAuth and the Drive calls the weekly copy makes — for the e2e stack.

The backend's ``GOOGLE_DRIVE_BASE_URL`` points its Drive client here, so a
connect, the copy run and a disconnect travel the real request path under
Google's own paths:

* **OAuth** — ``/o/oauth2/auth`` grants at once and redirects back with a
  code; ``/token`` exchanges it (checking PKCE) for an access token, a
  refresh token and an ``id_token`` naming the account, and refreshes;
  ``/revoke`` withdraws a grant.
* **Drive** — ``POST /drive/v3/files`` makes a folder, ``POST
  /upload/drive/v3/files?uploadType=resumable`` opens an upload whose
  session takes ``Content-Range`` PUTs (``308`` until the last byte), and
  ``DELETE /drive/v3/files/{id}`` removes a file.

Below ``/_fake/`` a spec picks the account (a Workspace one with a hosted
domain, or a personal one without) and reads back the folders and files the
backend made and whether its grant was withdrawn. Everything lives in memory.

Not modelled: a consent screen that refuses or narrows, quotas, and any
Drive call the copy does not make.

Run with ``uvicorn fake_google_drive:app --port 8091``; the compose stack
builds it from ``scripts/e2e/fake-google.Dockerfile``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

CLIENT_ID = os.environ.get("FAKE_GOOGLE_DRIVE_CLIENT_ID", "e2e-google-drive-client-id")
CLIENT_SECRET = os.environ.get("FAKE_GOOGLE_DRIVE_CLIENT_SECRET", "e2e-google-drive-client-secret")


@dataclass
class DriveFile:
    id: str
    name: str
    mime_type: str
    parent: str | None
    size: int = 0


@dataclass
class Upload:
    name: str
    parent: str
    data: bytearray = field(default_factory=bytearray)


@dataclass
class State:
    email: str = "admin@practice.example.test"
    #: The account's Workspace domain; None is a personal account.
    hosted_domain: str | None = "practice.example.test"
    codes: dict[str, dict[str, Any]] = field(default_factory=dict)
    access_tokens: set[str] = field(default_factory=set)
    refresh_tokens: set[str] = field(default_factory=set)
    revoked: list[str] = field(default_factory=list)
    files: dict[str, DriveFile] = field(default_factory=dict)
    uploads: dict[str, Upload] = field(default_factory=dict)


state = State()
app = FastAPI(title="Google Drive stand-in")


def _new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_urlsafe(9)}"


def _authorized(request: Request) -> bool:
    header = request.headers.get("authorization", "")
    return header.startswith("Bearer ") and header[7:] in state.access_tokens


def _unauthorized() -> JSONResponse:
    return JSONResponse({"error": {"code": 401, "message": "Invalid Credentials"}}, status_code=401)


# --- OAuth -----------------------------------------------------------------


@app.get("/o/oauth2/auth")
async def authorize(request: Request) -> Response:
    """Grant what was asked for and send the browser straight back with a code."""
    params = request.query_params
    redirect_uri = params.get("redirect_uri")
    if params.get("client_id") != CLIENT_ID or not redirect_uri:
        return JSONResponse({"error": "invalid_request"}, status_code=400)
    code = secrets.token_urlsafe(24)
    state.codes[code] = {
        "scope": params.get("scope", ""),
        "challenge": params.get("code_challenge"),
        "offline": params.get("access_type") == "offline",
    }
    back = {"code": code, "state": params.get("state", "")}
    return RedirectResponse(f"{redirect_uri}?{urlencode(back)}", status_code=302)


def _id_token() -> str:
    """An unsigned id_token: the backend reads it straight off the token endpoint over TLS."""
    claims: dict[str, Any] = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "email": state.email,
        "email_verified": True,
    }
    if state.hosted_domain:
        claims["hd"] = state.hosted_domain

    def part(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'none'})}.{part(claims)}."


def _access_token() -> str:
    token = "ya29.drive-" + secrets.token_urlsafe(16)
    state.access_tokens.add(token)
    return token


@app.post("/token")
async def token(request: Request) -> Response:
    form = {k: str(v) for k, v in (await request.form()).items()}
    if form.get("client_id") != CLIENT_ID or form.get("client_secret") != CLIENT_SECRET:
        return JSONResponse({"error": "invalid_client"}, status_code=401)
    if form.get("grant_type") == "refresh_token":
        if form.get("refresh_token") not in state.refresh_tokens:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        return JSONResponse({"access_token": _access_token(), "expires_in": 3599})

    pending = state.codes.pop(form.get("code", ""), None)
    if pending is None:
        return JSONResponse({"error": "invalid_grant"}, status_code=400)
    verifier = form.get("code_verifier", "")
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    if pending["challenge"] != digest.decode():
        return JSONResponse({"error": "invalid_grant"}, status_code=400)
    issued: dict[str, Any] = {
        "access_token": _access_token(),
        "expires_in": 3599,
        "scope": pending["scope"],
        "token_type": "Bearer",
        "id_token": _id_token(),
    }
    if pending["offline"]:
        refresh = "1//drive-" + secrets.token_urlsafe(16)
        state.refresh_tokens.add(refresh)
        issued["refresh_token"] = refresh
    return JSONResponse(issued)


@app.post("/revoke")
async def revoke(request: Request) -> Response:
    token = str((await request.form()).get("token", ""))
    state.refresh_tokens.discard(token)
    state.revoked.append(token)
    return Response(status_code=200)


# --- Drive -----------------------------------------------------------------


@app.post("/drive/v3/files")
async def create_folder(request: Request) -> Response:
    if not _authorized(request):
        return _unauthorized()
    body = await request.json()
    folder = DriveFile(_new_id("folder"), body["name"], body["mimeType"], parent=None)
    state.files[folder.id] = folder
    return JSONResponse({"id": folder.id})


@app.delete("/drive/v3/files/{file_id}")
async def delete_file(file_id: str, request: Request) -> Response:
    if not _authorized(request):
        return _unauthorized()
    if state.files.pop(file_id, None) is None:
        return JSONResponse({"error": {"code": 404}}, status_code=404)
    return Response(status_code=204)


@app.post("/upload/drive/v3/files")
async def start_upload(request: Request) -> Response:
    if not _authorized(request):
        return _unauthorized()
    if request.query_params.get("uploadType") != "resumable":
        return JSONResponse({"error": {"code": 400}}, status_code=400)
    body = await request.json()
    (parent,) = body["parents"]
    if parent not in state.files:
        return JSONResponse({"error": {"code": 404}}, status_code=404)
    session = _new_id("session")
    state.uploads[session] = Upload(name=body["name"], parent=parent)
    location = f"{str(request.base_url).rstrip('/')}/upload/session/{session}"
    return Response(status_code=200, headers={"Location": location})


@app.put("/upload/session/{session_id}")
async def put_chunk(session_id: str, request: Request) -> Response:
    upload = state.uploads.get(session_id)
    if upload is None:
        return JSONResponse({"error": {"code": 404}}, status_code=404)
    content_range = request.headers.get("content-range", "")
    total: str
    if (status := re.fullmatch(r"bytes \*/(\d+|\*)", content_range)) is not None:
        total = status.group(1)
    elif (chunk := re.fullmatch(r"bytes (\d+)-(\d+)/(\d+|\*)", content_range)) is not None:
        if int(chunk.group(1)) != len(upload.data):
            return JSONResponse({"error": {"code": 400}}, status_code=400)
        upload.data += await request.body()
        total = chunk.group(3)
    else:
        return JSONResponse({"error": {"code": 400}}, status_code=400)
    if total != "*" and len(upload.data) == int(total):
        del state.uploads[session_id]
        done = DriveFile(
            _new_id("file"), upload.name, "application/zip", upload.parent, len(upload.data)
        )
        state.files[done.id] = done
        return JSONResponse({"id": done.id})
    headers = {"Range": f"bytes=0-{len(upload.data) - 1}"} if upload.data else {}
    return Response(status_code=308, headers=headers)


# --- For specs ---------------------------------------------------------------


@app.get("/_fake/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "stand_in": "google-drive"}


@app.post("/_fake/reset")
async def reset(request: Request) -> dict[str, str]:
    """Start over as one account; ``hosted_domain: null`` makes it a personal one."""
    global state  # noqa: PLW0603 — the whole point of a reset
    body = await request.json()
    state = State(email=body["email"], hosted_domain=body.get("hosted_domain"))
    return {"status": "ok"}


@app.get("/_fake/drive")
async def drive() -> dict[str, Any]:
    """The account's folders and files, and how many grants were withdrawn."""
    return {
        "files": [
            {
                "id": f.id,
                "name": f.name,
                "mimeType": f.mime_type,
                "parent": f.parent,
                "size": f.size,
            }
            for f in state.files.values()
        ],
        "revoked": len(state.revoked),
    }
