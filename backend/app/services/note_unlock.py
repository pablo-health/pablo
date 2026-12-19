# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who may unlock a signed note.

The clinician who signed the note's current version may, always. The
practice owner may only once that clinician has left the practice: no
membership in it, a disabled account, or no account at all. Nobody else
may, whatever access they have to the client: a colleague, a covering
clinician, a practice admin and a supervisor all get 403. One function,
:func:`unlock_rule`, answers both the unlock itself and the ``can_unlock``
flag the signing record carries, so the two cannot disagree.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, Protocol

from ..api_errors import ForbiddenError
from ..db.platform_models import PlatformUserRow, PracticeMemberRow, PracticeRow
from ..db.practice_members import is_account_id

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from ..models.note_signing import NoteSignature

#: Which rule allowed an unlock, as the audit row records it.
type UnlockRule = Literal["signer", "owner_signer_departed"]


class UnlockNotAllowedError(ForbiddenError):
    """Raised when someone other than the signer (or, once they have left, the owner) unlocks."""

    code = "NOTE_UNLOCK_NOT_ALLOWED"


class PracticeRoster(Protocol):
    """The practice's owner, and whether an account has left the practice."""

    def owner_id(self) -> str | None: ...

    def has_left(self, user_id: str) -> bool: ...


class SessionPracticeRoster:
    """:class:`PracticeRoster` read from the platform tables."""

    def __init__(self, session: Session, practice_id: str | None) -> None:
        self._session = session
        self._practice_id = practice_id

    def owner_id(self) -> str | None:
        # The recorded owner, not an email match or an admin.
        if self._practice_id is None:
            return None
        practice = self._session.get(PracticeRow, self._practice_id)
        return practice.owner_user_id if practice is not None else None

    def has_left(self, user_id: str) -> bool:
        if not is_account_id(user_id):
            return True
        account = self._session.get(PlatformUserRow, user_id)
        if account is None or account.status == "disabled":
            return True
        membership = self._session.get(PracticeMemberRow, user_id)
        return membership is None or membership.practice_id != self._practice_id


def unlock_rule(
    signature: NoteSignature | None, caller_id: str, roster: PracticeRoster
) -> UnlockRule | None:
    """The rule that lets ``caller_id`` unlock the version ``signature``, or ``None``."""
    if signature is None:
        return None
    if signature.signed_by == caller_id:
        return "signer"
    if roster.owner_id() == caller_id and roster.has_left(signature.signed_by):
        return "owner_signer_departed"
    return None
