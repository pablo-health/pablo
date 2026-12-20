# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The key the Drive copy seals its refresh token with.

Drive tokens open only under ``GOOGLE_DRIVE_ENCRYPTION_KEY``, never under the
key other integrations use: the token reaches every weekly copy of the whole
practice record, so holding another integration's key must not open it.
"""

from __future__ import annotations

from ..services.token_encryption import TokenEncryptionError, decode_key, decrypt_tokens
from ..settings import get_settings


def drive_token_key() -> bytes:
    """The Drive token key; raises TokenEncryptionError when it is unset or malformed."""
    raw = get_settings().google_drive_encryption_key.get_secret_value()
    return decode_key(raw, "GOOGLE_DRIVE_ENCRYPTION_KEY")


def read_refresh_token(sealed: str) -> str | None:
    """The stored refresh token, or None when it will not open under the Drive key."""
    try:
        return decrypt_tokens(sealed, key=drive_token_key())["refresh_token"]
    except (TokenEncryptionError, KeyError):
        return None
