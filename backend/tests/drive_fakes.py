# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Google's token endpoint and Drive, as far as the weekly copy uses them.

Resumable uploads follow Drive's protocol: ``Content-Range`` on every PUT,
``308`` with ``Range: bytes=0-N`` while incomplete, the file's id on the last.
``fail`` queues answers for the next upload PUTs, each optionally after
keeping part of the body, the way a server that took some bytes then failed
does. ``before_call`` runs on every request, for tests that check what the
caller holds while Google is waiting. ``expire_token`` ends the current
access token, as its hour running out does; the next refresh issues another.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from collections.abc import Callable

BASE = "https://google.test"
ACCESS_TOKEN = "ya29.access"


@dataclass
class _Session:
    name: str
    parent: str
    data: bytearray = field(default_factory=bytearray)


@dataclass
class FakeDrive:
    folders: set[str] = field(default_factory=lambda: {"folder-1"})
    files: dict[str, tuple[str, str, bytes]] = field(default_factory=dict)
    """id -> (name, parent folder, bytes)."""
    revoked: bool = False
    token_refusal: tuple[int, str] | None = None
    """(status, OAuth error) the token endpoint answers instead of a token."""
    refreshes: int = 0
    fail: list[tuple[int, int]] = field(default_factory=list)
    """(status, bytes kept first) for the next upload PUTs that carry bytes."""
    delete_status: dict[str, int] = field(default_factory=dict)
    puts: list[str] = field(default_factory=list)
    """Every upload PUT's Content-Range, in order."""
    chunk_sizes: list[int] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    before_call: Callable[[httpx.Request], None] | None = None
    chunk_multiple: int = 256 * 1024
    _sessions: dict[str, _Session] = field(default_factory=dict)
    _next: int = 0
    _token_generation: int = 0

    @property
    def access_token(self) -> str:
        """The one access token Drive accepts now; the first is ``ACCESS_TOKEN``."""
        gen = self._token_generation
        return ACCESS_TOKEN if gen == 0 else f"{ACCESS_TOKEN}.{gen}"

    def expire_token(self) -> None:
        self._token_generation += 1

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def _id(self, prefix: str) -> str:
        self._next += 1
        return f"{prefix}-made-{self._next}"

    def handle(self, request: httpx.Request) -> httpx.Response:  # noqa: PLR0911 — one per endpoint
        if self.before_call is not None:
            self.before_call(request)
        path = request.url.path
        if path == "/token":
            if self.revoked:
                return httpx.Response(400, json={"error": "invalid_grant"})
            if self.token_refusal is not None:
                status_code, error = self.token_refusal
                return httpx.Response(status_code, json={"error": error})
            self.refreshes += 1
            return httpx.Response(200, json={"access_token": self.access_token, "expires_in": 3599})
        if request.headers.get("Authorization") != f"Bearer {self.access_token}":
            return httpx.Response(401, json={"error": {"code": 401}})
        if path == "/upload/drive/v3/files" and request.method == "POST":
            return self._start(request)
        if path.startswith("/upload/session/") and request.method == "PUT":
            return self._put(path.rsplit("/", 1)[1], request)
        if path == "/drive/v3/files" and request.method == "POST":
            folder = self._id("folder")
            self.folders.add(folder)
            return httpx.Response(200, json={"id": folder})
        if path.startswith("/drive/v3/files/") and request.method == "DELETE":
            file_id = path.rsplit("/", 1)[1]
            status = self.delete_status.get(file_id, 204 if file_id in self.files else 404)
            if status == 204:
                del self.files[file_id]
                self.deleted.append(file_id)
            return httpx.Response(status)
        return httpx.Response(404)

    def _start(self, request: httpx.Request) -> httpx.Response:
        assert request.url.params["uploadType"] == "resumable"
        metadata = json.loads(request.content)
        assert metadata["mimeType"] == "application/zip"
        (parent,) = metadata["parents"]
        if parent not in self.folders:
            return httpx.Response(404)
        session = self._id("session")
        self._sessions[session] = _Session(name=metadata["name"], parent=parent)
        return httpx.Response(200, headers={"Location": f"{BASE}/upload/session/{session}"})

    def _put(self, session_id: str, request: httpx.Request) -> httpx.Response:
        session = self._sessions[session_id]
        content_range = request.headers["Content-Range"]
        self.puts.append(content_range)
        if (status := re.fullmatch(r"bytes \*/(\d+|\*)", content_range)) is not None:
            return self._held(session, status.group(1))
        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+|\*)", content_range)
        assert match is not None, content_range
        start, end, total = int(match.group(1)), int(match.group(2)), match.group(3)
        assert start == len(session.data), "a chunk starts where Drive's copy ends"
        assert end - start + 1 == len(request.content)
        if self.fail:
            status_code, kept = self.fail.pop(0)
            session.data += request.content[:kept]
            return httpx.Response(status_code)
        if total == "*":
            assert len(request.content) % self.chunk_multiple == 0, "Drive takes 256 KiB multiples"
            self.chunk_sizes.append(len(request.content))
        session.data += request.content
        return self._held(session, total)

    def _held(self, session: _Session, total: str) -> httpx.Response:
        if total != "*" and len(session.data) == int(total):
            file_id = self._id("file")
            self.files[file_id] = (session.name, session.parent, bytes(session.data))
            return httpx.Response(200, json={"id": file_id})
        headers = {"Range": f"bytes=0-{len(session.data) - 1}"} if session.data else {}
        return httpx.Response(308, headers=headers)
