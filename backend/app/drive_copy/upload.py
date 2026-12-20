# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A Drive resumable upload of unknown length, written to as the archive is built.

Bytes go out in 8 MiB chunks; the total is named only on the last one. A
chunk that fails with a 5xx, a 429 or a dropped connection is retried with
backoff from the offset Google reports it holds. A 401 means the access token
ran out (a large archive outlives its hour): the upload refreshes it once and
resumes. Memory holds what one ``write`` hands in plus one chunk.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import httpx

from .google_drive import DriveError

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

CHUNK_BYTES = 8 * 1024 * 1024
"""Drive wants every chunk but the last in multiples of 256 KiB."""

_MAX_TRIES = 6
_TIMEOUT_SECONDS = 120.0
_RESUME_INCOMPLETE = 308


def _retryable(status: int | None) -> bool:
    return status is None or status == httpx.codes.TOO_MANY_REQUESTS or status >= 500  # noqa: PLR2004


class ResumableUpload:
    """One file's upload session. Call ``write`` as bytes arrive, then ``finish``."""

    def __init__(
        self,
        session_uri: str,
        access_token: str,
        *,
        refresh: Callable[[], str],
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._uri = session_uri
        self.access_token = access_token
        self._refresh = refresh
        self._http = httpx.Client(transport=transport, timeout=_TIMEOUT_SECONDS)
        self._sleep = sleep
        self._buffer = bytearray()
        self._sent = 0

    def __enter__(self) -> ResumableUpload:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._http.close()

    def write(self, data: bytes) -> None:
        self._buffer += data
        # Strictly more than a chunk, so the last chunk is never empty.
        while len(self._buffer) > CHUNK_BYTES:
            self._put_chunk(bytes(self._buffer[:CHUNK_BYTES]), final=False)
            del self._buffer[:CHUNK_BYTES]

    def finish(self) -> str:
        """Send what is left as the last chunk; returns the new file's id."""
        file_id = self._put_chunk(bytes(self._buffer), final=True)
        self._buffer.clear()
        if file_id is None:  # pragma: no cover - _put_chunk returns an id on the last chunk
            raise DriveError("GOOGLE_ANSWER_UNREADABLE")
        return file_id

    def _put_chunk(self, data: bytes, *, final: bool) -> str | None:
        start, end = self._sent, self._sent + len(data)
        total = str(end) if final else "*"
        offset, asking, tries, refreshed = start, False, 0, False
        while True:
            if asking:
                response = self._put(b"", f"bytes */{total}")
            else:
                response = self._put(data[offset - start :], f"bytes {offset}-{end - 1}/{total}")
            status = None if response is None else response.status_code
            if response is not None and response.is_success:
                if not final:
                    raise DriveError("GOOGLE_ANSWER_UNREADABLE")
                self._sent = end
                return _file_id(response)
            if response is not None and status == _RESUME_INCOMPLETE:
                held = _held(response, start, end)
                if held == end and not final:
                    self._sent = end
                    return None
                if held < end and (asking or held != offset):
                    offset, asking = held, False
                    continue
            elif status == httpx.codes.UNAUTHORIZED and not refreshed:
                # A withdrawn grant makes the refresh raise TOKEN_REVOKED.
                self.access_token, refreshed, asking = self._refresh(), True, True
                continue
            elif not _retryable(status):
                logger.warning("drive_copy_upload_refused status=%s", status)
                raise DriveError("UPLOAD_REFUSED")
            tries += 1
            if tries >= _MAX_TRIES:
                logger.warning("drive_copy_upload_gave_up status=%s tries=%d", status, tries)
                raise DriveError("UPLOAD_FAILED")
            self._sleep(float(2**tries))
            asking = True

    def _put(self, body: bytes, content_range: str) -> httpx.Response | None:
        try:
            return self._http.put(
                self._uri,
                content=body,
                headers={
                    "Authorization": f"Bearer {self.access_token}",
                    "Content-Range": content_range,
                },
            )
        except httpx.TransportError as exc:
            logger.warning("drive_copy_upload_unreachable error=%s", type(exc).__name__)
            return None


def _held(response: httpx.Response, start: int, end: int) -> int:
    """How many bytes Google holds, from ``Range: bytes=0-N``; none when it is absent."""
    header = response.headers.get("Range")
    try:
        held = int(header.rsplit("-", 1)[1]) + 1 if header else 0
    except (IndexError, ValueError) as exc:
        raise DriveError("GOOGLE_ANSWER_UNREADABLE") from exc
    if not start <= held <= end:
        raise DriveError("GOOGLE_ANSWER_UNREADABLE")
    return held


def _file_id(response: httpx.Response) -> str:
    try:
        return str(response.json()["id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise DriveError("GOOGLE_ANSWER_UNREADABLE") from exc
