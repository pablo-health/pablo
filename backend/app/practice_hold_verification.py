# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A held practice's self-service step: the extension point.

A hold placed with ``self_service`` shows its members a short form whose
fields a deployment names. Submitting it asks the deployment's verifier; a
positive answer releases the hold at once, audited with the verifier's name
and reason. The engine ships no verifier: with none registered the form is not
shown and only an operator can release.

Register once at startup with :func:`register_hold_verifier`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from .practice_hold import HoldConflictError, PracticeHold, active_hold, release_hold
from .rate_limit import RateLimiter, _create_windowed_limiter

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from fastapi import Request
    from sqlalchemy.orm import Session

    from .services.platform_audit_service import PlatformAuditService

logger = logging.getLogger(__name__)

#: Shown when the verifier raised: the member can try again later.
CHECK_FAILED_MESSAGE = "We couldn't check that just now. Try again in a few minutes."
_MAX_VALUE_LENGTH = 200


@dataclass(frozen=True)
class HoldVerificationField:
    """One field of the form. ``options``, when given, makes it a choice."""

    name: str
    label: str
    options: Sequence[str] | None = None
    max_length: int = _MAX_VALUE_LENGTH


@dataclass(frozen=True)
class HoldVerificationResult:
    """The verifier's answer.

    ``message`` is shown to the member when the hold stays; ``reason`` is
    recorded on the release when it does not.
    """

    released: bool
    message: str
    reason: str = ""


class HoldVerifier(Protocol):
    @property
    def name(self) -> str:
        """Recorded in the audit row of a release it grants."""
        ...

    @property
    def fields(self) -> Sequence[HoldVerificationField]:
        """The form's fields, in order."""
        ...

    def verify(
        self, practice_id: str, user_id: str, values: Mapping[str, str]
    ) -> HoldVerificationResult:
        """Check ``values`` (one per field, trimmed, non-empty). May raise."""
        ...


class HoldVerificationError(ValueError):
    """A submission the engine refuses before asking the verifier."""


_verifier: HoldVerifier | None = None
_limiter: RateLimiter | None = None


def register_hold_verifier(verifier: HoldVerifier | None) -> None:
    """Install the deployment's verifier, or ``None`` to remove it."""
    global _verifier, _limiter  # noqa: PLW0603
    _verifier = verifier
    _limiter = None


def hold_verifier(hold: PracticeHold | None) -> HoldVerifier | None:
    """The verifier the hold's members may use, or ``None`` when they may not."""
    return _verifier if hold is not None and hold.self_service else None


def _attempt_limiter() -> RateLimiter:
    global _limiter  # noqa: PLW0603
    if _limiter is None:
        _limiter = _create_windowed_limiter("hold-verify", max_requests=5, window_seconds=900)
    return _limiter


def _clean(verifier: HoldVerifier, values: Mapping[str, str]) -> dict[str, str]:
    expected = {field.name for field in verifier.fields}
    if set(values) != expected:
        raise HoldVerificationError("Fill in every field of the form, and only those.")
    cleaned: dict[str, str] = {}
    for field in verifier.fields:
        value = values[field.name].strip()
        if not value or len(value) > field.max_length:
            raise HoldVerificationError(f"Check the {field.label} field.")
        if field.options is not None and value not in field.options:
            raise HoldVerificationError(f"Choose a {field.label} from the list.")
        cleaned[field.name] = value
    return cleaned


def verify_and_release(  # noqa: PLR0913 — FastAPI-free, so every input is a keyword
    session: Session,
    hold: PracticeHold,
    *,
    user_id: str,
    values: Mapping[str, str],
    audit: PlatformAuditService,
    request: Request | None = None,
) -> HoldVerificationResult:
    """Ask the verifier about ``values``; release the hold when it says yes.

    Raises :class:`HoldVerificationError` when the hold has no self-service
    step or the values do not fit the form. A verifier that raises leaves the
    hold in place. Raises the limiter's 429 past five tries in 15 minutes.
    """
    verifier = hold_verifier(hold)
    if verifier is None:
        raise HoldVerificationError("This hold can't be lifted from here.")
    cleaned = _clean(verifier, values)
    _attempt_limiter().check(hold.practice_id)
    try:
        result = verifier.verify(hold.practice_id, user_id, cleaned)
    except Exception as exc:  # any failure leaves the hold, which is safe
        logger.warning("practice hold verifier %s failed: %s", verifier.name, type(exc).__name__)
        return HoldVerificationResult(released=False, message=CHECK_FAILED_MESSAGE)
    if not result.released:
        return result
    try:
        release_hold(
            session,
            hold.practice_id,
            reason=result.reason or result.message,
            by=user_id,
            audit=audit,
            verifier=verifier.name,
            hold_id=hold.id,
            request=request,
        )
    except HoldConflictError:
        # The verifier answered about this hold only; a newer one stays.
        current = active_hold(session, hold.practice_id)
        if current is not None:
            return HoldVerificationResult(released=False, message=current.current_message())
    return result
