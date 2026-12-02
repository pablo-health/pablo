# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Server-side portal sign-in state — the shapes, and an in-memory store.

The invite token is signed and self-expiring, but three properties cannot
live in a stateless token, and each one is state:

* SINGLE-USE (a token is valid until first redeemed) and step-up ATTEMPT
  limiting, keyed on the invite token's ``jti`` — :class:`InviteChallenge`.
* REVOCATION: a minted session token is otherwise valid until it expires, no
  matter what the clinician does — :class:`PortalSessionRecord`.

Client passkeys add six more: credentials, ceremony challenges, known
browsers, pending sign-ins, protected mode and the sign-in text ledger.

This module is deliberately pure — protocols, frozen dataclasses and
dict-backed implementations — so the service and its unit tests import no
settings, no SQLAlchemy and no database. The Postgres implementations of
every protocol live in :mod:`app.portal.db_store`.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from typing import Literal, Protocol, get_args

#: How a session chain was minted (``docs/design/portal-client-passkeys.md``).
MintedVia = Literal[
    "sms", "in_session", "passkey_known", "passkey_approval", "passkey_text", "passkey_email"
]
#: Which code proved the phone factor on a redeemed invitation.
CodeSource = Literal["sms", "in_session"]
EnrolledVia = Literal["sms", "in_session", "passkey"]
Ceremony = Literal["register", "authenticate"]
BrowserAddedVia = Literal["enrollment", "approval", "text", "email", "in_session"]
ApprovalStatus = Literal["pending", "approved", "denied", "expired", "completed"]
SecondStep = Literal["approval", "text", "email"]
StepUpPurpose = Literal["enrollment", "new_browser", "fallback"]
RevokedBy = Literal["patient", "clinician"]

# The same values as tuples, for the tables' CHECK constraints.
MINTED_VIA: tuple[str, ...] = get_args(MintedVia)
CODE_SOURCES: tuple[str, ...] = get_args(CodeSource)
ENROLLED_VIA: tuple[str, ...] = get_args(EnrolledVia)
CEREMONIES: tuple[str, ...] = get_args(Ceremony)
BROWSER_ADDED_VIA: tuple[str, ...] = get_args(BrowserAddedVia)
APPROVAL_STATUSES: tuple[str, ...] = get_args(ApprovalStatus)
SECOND_STEPS: tuple[str, ...] = get_args(SecondStep)
STEP_UP_PURPOSES: tuple[str, ...] = get_args(StepUpPurpose)
REVOKED_BY: tuple[str, ...] = get_args(RevokedBy)


@dataclass(frozen=True)
class InviteChallenge:
    jti: str
    patient_id: str
    tenant: str
    #: ``None`` until the patient asks for a code; replaced by each request.
    otp_hash: str | None
    expires_at: int  # unix seconds
    attempts: int = 0
    consumed: bool = False
    #: When the current code stops working (unix seconds). ``None`` with no
    #: code, and ``None`` on an invitation whose code was texted when it was
    #: issued — that one's window is the invitation's own ``expires_at``.
    code_expires_at: int | None = None


class PortalAuthStore(Protocol):
    def put_challenge(self, challenge: InviteChallenge) -> None: ...
    def get_challenge(self, jti: str) -> InviteChallenge | None: ...
    def set_code(self, jti: str, *, otp_hash: str, code_expires_at: int) -> None:
        """Store a newly texted code, retiring whichever one came before.

        Leaves ``attempts`` alone: the cap is per invitation, not per code.
        """
        ...

    def increment_attempts(self, jti: str) -> int:
        """Bump the attempt counter; return the new total."""
        ...

    def mark_consumed(self, jti: str) -> None: ...
    def consume_outstanding(self, patient_id: str) -> int:
        """Burn every unconsumed challenge for one patient; return the count.

        The clinician kill switch's first half: revoking portal access while
        an invite is in flight has to stop that invite too, or the patient
        redeems it a minute later and is back in.
        """
        ...

    def has_outstanding(self, patient_id: str) -> bool:
        """Is there a live, unconsumed, unexpired invite for this patient?"""
        ...

    def has_unconsumed_challenge(self, patient_id: str) -> bool:
        """Is any invitation for this patient still unspent, expired or not?

        Deliberately not :meth:`has_outstanding`, which also requires the
        invitation to be unexpired. This one asks a different question —
        whether access was ever granted and never withdrawn — and an
        invitation that timed out unredeemed is the most ordinary reason a
        patient asks for a new link. Withdrawal consumes every outstanding
        challenge (see :meth:`consume_outstanding`), so a revoked patient
        answers ``False`` here.
        """
        ...


class InMemoryPortalAuthStore:
    """Dict-backed challenge store for unit tests and local runs."""

    def __init__(self) -> None:
        self._by_jti: dict[str, InviteChallenge] = {}

    def put_challenge(self, challenge: InviteChallenge) -> None:
        self._by_jti[challenge.jti] = challenge

    def get_challenge(self, jti: str) -> InviteChallenge | None:
        return self._by_jti.get(jti)

    def set_code(self, jti: str, *, otp_hash: str, code_expires_at: int) -> None:
        current = self._by_jti[jti]
        self._by_jti[jti] = replace(current, otp_hash=otp_hash, code_expires_at=code_expires_at)

    def increment_attempts(self, jti: str) -> int:
        current = self._by_jti[jti]
        updated = replace(current, attempts=current.attempts + 1)
        self._by_jti[jti] = updated
        return updated.attempts

    def mark_consumed(self, jti: str) -> None:
        current = self._by_jti[jti]
        self._by_jti[jti] = replace(current, consumed=True)

    def consume_outstanding(self, patient_id: str) -> int:
        consumed = 0
        for jti, current in list(self._by_jti.items()):
            if current.patient_id == patient_id and not current.consumed:
                self._by_jti[jti] = replace(current, consumed=True)
                consumed += 1
        return consumed

    def has_outstanding(self, patient_id: str) -> bool:
        now = int(time.time())
        return any(
            c.patient_id == patient_id and not c.consumed and c.expires_at > now
            for c in self._by_jti.values()
        )

    def has_unconsumed_challenge(self, patient_id: str) -> bool:
        return any(c.patient_id == patient_id and not c.consumed for c in self._by_jti.values())


@dataclass(frozen=True)
class PortalSessionRecord:
    """One patient session's server-side state (unix seconds throughout).

    ``chain_started_at`` is the original redemption's timestamp, carried
    forward unchanged by every refresh. Rotation alone would let a session
    live forever an hour at a time; the chain start is what gives sliding
    renewal a ceiling.
    """

    jti: str
    patient_id: str
    issued_at: int
    expires_at: int
    chain_started_at: int
    revoked_at: int | None = None
    #: Set when a sign-in mints the chain and copied forward by every refresh.
    #: ``None`` on sessions from before it was recorded.
    minted_via: MintedVia | None = None

    def is_live(self, *, now: int) -> bool:
        """Would this session authenticate right now?

        The single place "still valid" is decided, so the resolver, the
        refresh path and the revocation tests cannot drift apart on it.
        """
        return self.revoked_at is None and now < self.expires_at


class PortalSessionStore(Protocol):
    """The server-side revocation list, keyed on a session token's ``jti``.

    Nothing here interprets a token: callers verify the signature first and
    bring the ``jti``. Kept separate from :class:`PortalAuthStore` because
    the invite challenge and the session list have no operation in common
    and no reason to be implemented together.
    """

    def record(self, session: PortalSessionRecord) -> None: ...
    def get(self, jti: str) -> PortalSessionRecord | None: ...
    def revoke(self, jti: str, *, at: int) -> None: ...
    def revoke_all_for_patient(self, patient_id: str, *, at: int) -> int:
        """Revoke every live session for one patient; return how many."""
        ...

    def live_count_for_patient(self, patient_id: str, *, now: int) -> int:
        """How many of this patient's sessions would authenticate right now."""
        ...

    def has_unrevoked_session(self, patient_id: str) -> bool:
        """Does any session row for this patient stand unrevoked?

        Expiry is deliberately not part of it. A session that simply ran out
        is the normal end of a month of use and says nothing about whether
        the practice still wants this person to have access; a session that
        was REVOKED says exactly that. So this reads the revocation column
        and ignores the clock, which is what lets "has the practice withdrawn
        access?" be answered without a column that records it directly.
        """
        ...


class InMemoryPortalSessionStore:
    """Dict-backed session list for unit tests and local runs."""

    def __init__(self) -> None:
        self._by_jti: dict[str, PortalSessionRecord] = {}

    def record(self, session: PortalSessionRecord) -> None:
        self._by_jti[session.jti] = session

    def get(self, jti: str) -> PortalSessionRecord | None:
        return self._by_jti.get(jti)

    def revoke(self, jti: str, *, at: int) -> None:
        current = self._by_jti.get(jti)
        # Idempotent: an already-revoked session keeps its original
        # ``revoked_at``, so a later rotation can't rewrite when access
        # actually ended.
        if current is None or current.revoked_at is not None:
            return
        self._by_jti[jti] = replace(current, revoked_at=at)

    def revoke_all_for_patient(self, patient_id: str, *, at: int) -> int:
        revoked = 0
        for jti, current in list(self._by_jti.items()):
            if current.patient_id == patient_id and current.revoked_at is None:
                self._by_jti[jti] = replace(current, revoked_at=at)
                revoked += 1
        return revoked

    def live_count_for_patient(self, patient_id: str, *, now: int) -> int:
        return sum(
            1 for s in self._by_jti.values() if s.patient_id == patient_id and s.is_live(now=now)
        )

    def has_unrevoked_session(self, patient_id: str) -> bool:
        return any(
            s.patient_id == patient_id and s.revoked_at is None for s in self._by_jti.values()
        )


# ---------------------------------------------------------------------------
# Client passkeys (docs/design/portal-client-passkeys.md). Unix seconds
# throughout; revocation is a timestamp, never a delete.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PasskeyCredential:
    credential_id: str
    patient_id: str
    #: Per client, shared by all their passkeys; never the patient id.
    user_handle: str
    rp_id: str
    public_key: bytes
    sign_count: int
    transports: tuple[str, ...]
    aaguid: str | None
    backup_eligible: bool
    backup_state: bool
    enrolled_via: EnrolledVia
    created_at: int
    last_used_at: int | None = None
    revoked_at: int | None = None
    revoked_by: RevokedBy | None = None


class PasskeyCredentialStore(Protocol):
    def add(self, credential: PasskeyCredential) -> None: ...
    def get_active(self, credential_id: str) -> PasskeyCredential | None: ...
    def list_active(self, patient_id: str) -> list[PasskeyCredential]: ...
    def revoke(self, patient_id: str, credential_id: str, *, at: int, by: RevokedBy) -> bool:
        """Revoke one of this client's live credentials; ``False`` if none was live.

        Scoped by client because these tables have no row security.
        """
        ...

    def revoke_all(self, patient_id: str, *, at: int, by: RevokedBy) -> int: ...


@dataclass(frozen=True)
class PasskeyChallenge:
    #: SHA-256 of the challenge; the challenge itself is never stored.
    challenge_hash: str
    ceremony: Ceremony
    #: ``None`` for a usernameless sign-in.
    patient_id: str | None
    expires_at: int
    consumed_at: int | None = None


class PasskeyChallengeStore(Protocol):
    def put(self, challenge: PasskeyChallenge) -> None: ...
    def consume(
        self, challenge_hash: str, *, ceremony: Ceremony, now: int
    ) -> PasskeyChallenge | None:
        """Spend a live challenge for this ceremony, once.

        ``None`` for unknown, expired, spent or the other ceremony, alike.
        """
        ...


@dataclass(frozen=True)
class KnownBrowser:
    browser_key: str
    patient_id: str
    #: SHA-256 of the cookie value.
    token_hash: str
    browser_family: str
    added_via: BrowserAddedVia
    created_at: int
    last_seen_at: int
    revoked_at: int | None = None
    revoked_by: RevokedBy | None = None


class KnownBrowserStore(Protocol):
    def add(self, browser: KnownBrowser) -> None: ...
    def find_active(self, patient_id: str, token_hash: str) -> KnownBrowser | None: ...
    def list_active(self, patient_id: str) -> list[KnownBrowser]: ...
    def revoke(self, patient_id: str, browser_key: str, *, at: int, by: RevokedBy) -> bool: ...
    def revoke_all(self, patient_id: str, *, at: int, by: RevokedBy) -> int: ...


@dataclass(frozen=True)
class SignInApproval:
    approval_id: str
    patient_id: str
    credential_id: str
    browser_family: str
    status: ApprovalStatus
    created_at: int
    expires_at: int
    completed_via: SecondStep | None = None


class SignInApprovalStore(Protocol):
    def add(self, approval: SignInApproval) -> None: ...
    def get(self, approval_id: str) -> SignInApproval | None: ...
    def expire_pending(self, patient_id: str) -> int:
        """Close every pending sign-in for one client; return how many."""
        ...


@dataclass(frozen=True)
class ClientProtection:
    patient_id: str
    protected: bool
    #: The clinician's user id.
    set_by: str
    set_at: int


class ClientProtectionStore(Protocol):
    def get(self, patient_id: str) -> ClientProtection | None: ...
    def set(self, protection: ClientProtection) -> None:
        """Insert or replace the client's setting."""
        ...


@dataclass(frozen=True)
class StepUpText:
    text_id: str
    patient_id: str
    purpose: StepUpPurpose
    sent_at: int


class StepUpTextLedger(Protocol):
    def record(self, sent: StepUpText) -> None: ...
    def count_since(
        self, since: int, *, patient_id: str | None = None, purpose: StepUpPurpose | None = None
    ) -> int:
        """Texts sent at or after ``since``; narrowed to one client or purpose if given."""
        ...


@dataclass
class InMemoryPasskeyCredentialStore:
    _rows: dict[str, PasskeyCredential] = field(default_factory=dict)

    def add(self, credential: PasskeyCredential) -> None:
        if credential.credential_id in self._rows:
            raise ValueError("credential already enrolled")
        self._rows[credential.credential_id] = credential

    def get_active(self, credential_id: str) -> PasskeyCredential | None:
        row = self._rows.get(credential_id)
        return row if row is not None and row.revoked_at is None else None

    def list_active(self, patient_id: str) -> list[PasskeyCredential]:
        return [
            c for c in self._rows.values() if c.patient_id == patient_id and c.revoked_at is None
        ]

    def revoke(self, patient_id: str, credential_id: str, *, at: int, by: RevokedBy) -> bool:
        row = self.get_active(credential_id)
        if row is None or row.patient_id != patient_id:
            return False
        self._rows[credential_id] = replace(row, revoked_at=at, revoked_by=by)
        return True

    def revoke_all(self, patient_id: str, *, at: int, by: RevokedBy) -> int:
        return sum(
            self.revoke(patient_id, c.credential_id, at=at, by=by)
            for c in self.list_active(patient_id)
        )


@dataclass
class InMemoryPasskeyChallengeStore:
    _rows: dict[str, PasskeyChallenge] = field(default_factory=dict)

    def put(self, challenge: PasskeyChallenge) -> None:
        if challenge.challenge_hash in self._rows:
            raise ValueError("challenge already issued")
        self._rows[challenge.challenge_hash] = challenge

    def consume(
        self, challenge_hash: str, *, ceremony: Ceremony, now: int
    ) -> PasskeyChallenge | None:
        row = self._rows.get(challenge_hash)
        if row is None or row.consumed_at is not None:
            return None
        if row.ceremony != ceremony or row.expires_at <= now:
            return None
        spent = replace(row, consumed_at=now)
        self._rows[challenge_hash] = spent
        return spent


@dataclass
class InMemoryKnownBrowserStore:
    _rows: dict[str, KnownBrowser] = field(default_factory=dict)

    def add(self, browser: KnownBrowser) -> None:
        if any(
            b.patient_id == browser.patient_id and b.token_hash == browser.token_hash
            for b in self._rows.values()
        ):
            raise ValueError("browser token already known for this client")
        self._rows[browser.browser_key] = browser

    def find_active(self, patient_id: str, token_hash: str) -> KnownBrowser | None:
        return next(
            (b for b in self.list_active(patient_id) if b.token_hash == token_hash),
            None,
        )

    def list_active(self, patient_id: str) -> list[KnownBrowser]:
        return [
            b for b in self._rows.values() if b.patient_id == patient_id and b.revoked_at is None
        ]

    def revoke(self, patient_id: str, browser_key: str, *, at: int, by: RevokedBy) -> bool:
        row = self._rows.get(browser_key)
        if row is None or row.patient_id != patient_id or row.revoked_at is not None:
            return False
        self._rows[browser_key] = replace(row, revoked_at=at, revoked_by=by)
        return True

    def revoke_all(self, patient_id: str, *, at: int, by: RevokedBy) -> int:
        return sum(
            self.revoke(patient_id, b.browser_key, at=at, by=by)
            for b in self.list_active(patient_id)
        )


@dataclass
class InMemorySignInApprovalStore:
    _rows: dict[str, SignInApproval] = field(default_factory=dict)

    def add(self, approval: SignInApproval) -> None:
        if approval.approval_id in self._rows:
            raise ValueError("sign-in approval already exists")
        self._rows[approval.approval_id] = approval

    def get(self, approval_id: str) -> SignInApproval | None:
        return self._rows.get(approval_id)

    def expire_pending(self, patient_id: str) -> int:
        pending = [
            a for a in self._rows.values() if a.patient_id == patient_id and a.status == "pending"
        ]
        for approval in pending:
            self._rows[approval.approval_id] = replace(approval, status="expired")
        return len(pending)


@dataclass
class InMemoryClientProtectionStore:
    _rows: dict[str, ClientProtection] = field(default_factory=dict)

    def get(self, patient_id: str) -> ClientProtection | None:
        return self._rows.get(patient_id)

    def set(self, protection: ClientProtection) -> None:
        self._rows[protection.patient_id] = protection


@dataclass
class InMemoryStepUpTextLedger:
    _rows: list[StepUpText] = field(default_factory=list)

    def record(self, sent: StepUpText) -> None:
        self._rows.append(sent)

    def count_since(
        self, since: int, *, patient_id: str | None = None, purpose: StepUpPurpose | None = None
    ) -> int:
        return sum(
            1
            for t in self._rows
            if t.sent_at >= since
            and (patient_id is None or t.patient_id == patient_id)
            and (purpose is None or t.purpose == purpose)
        )
