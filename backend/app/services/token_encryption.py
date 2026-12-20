# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""AES-256-GCM token encryption for HIPAA-compliant OAuth token storage.

HIPAA Compliance: OAuth tokens provide access to therapist calendars which
may contain PHI (patient names in appointment titles). Tokens are encrypted
at rest with AES-256-GCM before storage in the database.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

logger = logging.getLogger(__name__)

AES_KEY_BYTES = 32  # 256 bits
NONCE_BYTES = 12  # 96-bit nonce per NIST recommendation for GCM


class TokenEncryptionError(Exception):
    """Raised when token encryption or decryption fails."""


def decode_key(raw: str, name: str) -> bytes:
    """A base64 AES-256 key from the setting ``name``; raises when unset or malformed."""
    if not raw:
        raise TokenEncryptionError(f"{name} is not set")
    try:
        key = base64.b64decode(raw)
    except Exception as exc:
        raise TokenEncryptionError(f"Invalid base64 in {name}") from exc

    if len(key) != AES_KEY_BYTES:
        raise TokenEncryptionError(f"Encryption key must be {AES_KEY_BYTES} bytes, got {len(key)}")
    return key


def _get_encryption_key() -> bytes:
    """Load the AES-256 encryption key from settings.

    The key must be a 32-byte value, base64-encoded in the environment variable.
    Uses pydantic SecretStr via settings to prevent accidental logging.
    """
    from ..settings import get_settings

    raw = get_settings().google_calendar_encryption_key.get_secret_value()
    return decode_key(raw, "GOOGLE_CALENDAR_ENCRYPTION_KEY")


def derive_subkey(purpose: str) -> bytes:
    """Derive a key for a specific use from the configured calendar secret.

    Separated by purpose so the value that signs something can never also
    be the value that encrypts something, even though one configured
    secret is behind both.
    """
    return hmac.new(_get_encryption_key(), purpose.encode("utf-8"), hashlib.sha256).digest()


def encrypt_tokens(token_data: dict[str, str], key: bytes | None = None) -> str:
    """Encrypt OAuth token data with AES-256-GCM, under the calendar key unless given one.

    Returns a base64-encoded string containing nonce + ciphertext + tag.
    """
    key = key if key is not None else _get_encryption_key()
    plaintext = json.dumps(token_data).encode("utf-8")
    nonce = os.urandom(NONCE_BYTES)
    aesgcm = AESGCM(key)
    ciphertext = aesgcm.encrypt(nonce, plaintext, None)
    # nonce (12) + ciphertext+tag (variable)
    return base64.b64encode(nonce + ciphertext).decode("ascii")


def decrypt_tokens(encrypted_b64: str, key: bytes | None = None) -> dict[str, str]:
    """Decrypt AES-256-GCM encrypted OAuth tokens, under the calendar key unless given one.

    Expects the base64-encoded nonce + ciphertext + tag produced by encrypt_tokens().
    """
    key = key if key is not None else _get_encryption_key()
    try:
        raw = base64.b64decode(encrypted_b64)
    except Exception as exc:
        raise TokenEncryptionError("Invalid base64 in encrypted token data") from exc

    if len(raw) < NONCE_BYTES + 16:  # nonce + minimum GCM tag
        raise TokenEncryptionError("Encrypted data too short")

    nonce = raw[:NONCE_BYTES]
    ciphertext = raw[NONCE_BYTES:]
    aesgcm = AESGCM(key)
    try:
        plaintext = aesgcm.decrypt(nonce, ciphertext, None)
    except Exception as exc:
        raise TokenEncryptionError(
            "Token decryption failed — key mismatch or data corrupted"
        ) from exc

    return json.loads(plaintext.decode("utf-8"))  # type: ignore[no-any-return]  # json.loads returns Any


def generate_encryption_key() -> str:
    """Generate a new random AES-256 key, base64-encoded.

    Utility for initial setup / key rotation.
    """
    return base64.b64encode(os.urandom(AES_KEY_BYTES)).decode("ascii")
