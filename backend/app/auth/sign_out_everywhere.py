# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Sign an account out on every device it is signed in on.

Revoking the account's refresh tokens stops every device from renewing its
session. An ID token already issued is refused at its next verification,
because the backend verifies with ``check_revoked=True``.
"""

from __future__ import annotations

from firebase_admin import auth as firebase_auth

from .firebase_init import initialize_firebase_app


def sign_out_everywhere(firebase_uid: str) -> None:
    """Revoke every refresh token the account holds."""
    initialize_firebase_app()
    firebase_auth.revoke_refresh_tokens(firebase_uid)
