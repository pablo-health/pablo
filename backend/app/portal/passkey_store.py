# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Client passkey state — the shapes, and in-memory stores.

Six more pieces of sign-in state beside :mod:`app.portal.store`'s two:
credentials, ceremony challenges, known browsers, pending sign-ins, protected
mode and the sign-in text ledger (``docs/design/portal-client-passkeys.md``).
Unix seconds throughout; revocation is a timestamp, never a delete.

Pure like ``store``: no settings, no SQLAlchemy, no database. The Postgres
implementations live in :mod:`app.portal.passkey_db_store`.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Literal, Protocol, get_args

EnrolledVia = Literal["sms", "in_session", "passkey"]
Ceremony = Literal["register", "authenticate"]
BrowserAddedVia = Literal["enrollment", "approval", "text", "email", "in_session"]
ApprovalStatus = Literal["pending", "approved", "denied", "expired", "completed"]
SecondStep = Literal["approval", "text", "email"]
StepUpPurpose = Literal["enrollment", "new_browser", "fallback"]
RevokedBy = Literal["patient", "clinician"]

# The same values as tuples, for the tables' CHECK constraints.
ENROLLED_VIA: tuple[str, ...] = get_args(EnrolledVia)
CEREMONIES: tuple[str, ...] = get_args(Ceremony)
BROWSER_ADDED_VIA: tuple[str, ...] = get_args(BrowserAddedVia)
APPROVAL_STATUSES: tuple[str, ...] = get_args(ApprovalStatus)
SECOND_STEPS: tuple[str, ...] = get_args(SecondStep)
STEP_UP_PURPOSES: tuple[str, ...] = get_args(StepUpPurpose)
REVOKED_BY: tuple[str, ...] = get_args(RevokedBy)

#: A sign-in that can still mint a session: waiting on its second step, or
#: approved and not yet collected by the new browser.
UNFINISHED_APPROVAL_STATUSES: tuple[ApprovalStatus, ...] = ("pending", "approved")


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
    def add(self, browser: KnownBrowser) -> None:
        """Record a browser; its token may be live once per client.

        A revoked row does not hold the token, so a browser that signs in
        again with the cookie it kept is added as a new row.
        """
        ...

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
    def expire_unfinished(self, patient_id: str) -> int:
        """Close every sign-in for one client that could still mint a session.

        Approved counts as well as pending: an approval the new browser has
        not collected yet must not survive the kill switch. Returns how many.
        """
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
        if self.find_active(browser.patient_id, browser.token_hash) is not None:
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

    def expire_unfinished(self, patient_id: str) -> int:
        unfinished = [
            a
            for a in self._rows.values()
            if a.patient_id == patient_id and a.status in UNFINISHED_APPROVAL_STATUSES
        ]
        for approval in unfinished:
            self._rows[approval.approval_id] = replace(approval, status="expired")
        return len(unfinished)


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
