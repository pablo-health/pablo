# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What kind of file a patient's upload is, asked of its opening bytes.

A file's extension is a name and its content type is a header the uploader
chose; the opening bytes are the file. Finalize and the malware scan both ask.
"""

from __future__ import annotations

# The three types the patient surface takes (ALLOWED_MIME_TYPES). A type
# added there without a signature here is refused rather than waved through.
# JPEG is matched on three bytes: the fourth varies by encoder.
_MAGIC_BYTES: tuple[tuple[bytes, str], ...] = (
    (b"%PDF-", "application/pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
)

#: Enough for the longest signature above, with room for one that is longer.
SNIFF_BYTES = 16


def sniffed_mime_type(head: bytes) -> str | None:
    """Which accepted type these opening bytes are, or ``None`` for no match.

    ``None`` covers an empty read and anything outside the three; both mean
    this is not a file the surface takes.
    """
    for signature, mime_type in _MAGIC_BYTES:
        if head.startswith(signature):
            return mime_type
    return None
