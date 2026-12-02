# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Postgres-backed portal sign-in state.

The database half of :mod:`app.portal.store`'s in-memory implementations.
Every store is bound to an already-tenant-scoped ``Session``: the caller sets
``search_path`` from the signature-verified token's tenant claim before
constructing one, and none ever names a schema itself.

**The tenant never comes out of a row.** ``InviteChallenge`` carries a
``tenant`` field, but these tables have no tenant column: the row lives in
the practice's schema and that IS the scope. So the tenant on a
reconstructed challenge comes from the store's own binding, which came from
a verified signature — a row can never claim to belong to a different
practice than the one it was read from.

Nothing here is logged. The hash, the jti and the patient id all stay inside
the process.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from ..db.models import PortalInviteChallengeRow, PortalSessionRow
from ..db.portal_passkey_models import (
    PortalClientProtectionRow,
    PortalKnownBrowserRow,
    PortalPasskeyChallengeRow,
    PortalPasskeyCredentialRow,
    PortalSignInApprovalRow,
    PortalStepUpTextRow,
)
from .store import (
    ClientProtection,
    InviteChallenge,
    KnownBrowser,
    PasskeyChallenge,
    PasskeyCredential,
    PortalSessionRecord,
    SignInApproval,
    StepUpText,
)

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from .store import (
        ApprovalStatus,
        BrowserAddedVia,
        Ceremony,
        EnrolledVia,
        MintedVia,
        RevokedBy,
        SecondStep,
        StepUpPurpose,
    )


def _to_epoch(moment: datetime) -> int:
    """TIMESTAMPTZ to the unix seconds the pure core speaks in."""
    return int(moment.timestamp())


def _from_epoch(seconds: int) -> datetime:
    """Unix seconds to an aware UTC datetime for the TIMESTAMPTZ column."""
    return datetime.fromtimestamp(seconds, tz=UTC)


def _from_epoch_or_none(seconds: int | None) -> datetime | None:
    return None if seconds is None else _from_epoch(seconds)


def _to_epoch_or_none(moment: datetime | None) -> int | None:
    return None if moment is None else _to_epoch(moment)


def _rowcount(result: Any) -> int:
    # cast: Session.execute is typed Result[Any]; an UPDATE returns a
    # CursorResult, which is what carries rowcount (as repositories/postgres/appointment.py).
    return cast("CursorResult[Any]", result).rowcount or 0


class DbPortalAuthStore:
    """:class:`~app.portal.store.PortalAuthStore` over the challenge table.

    Every method flushes rather than commits: an invitation is issued inside
    the clinician's request transaction, and a redemption's
    ``mark_consumed`` must land in the same transaction as the session row
    it authorizes. The route owns the commit.
    """

    def __init__(self, session: Session, *, tenant: str) -> None:
        self._session = session
        self._tenant = tenant

    def put_challenge(self, challenge: InviteChallenge) -> None:
        self._session.add(
            PortalInviteChallengeRow(
                jti=challenge.jti,
                patient_id=challenge.patient_id,
                otp_hash=challenge.otp_hash,
                created_at=datetime.now(tz=UTC),
                expires_at=_from_epoch(challenge.expires_at),
                code_expires_at=(
                    None
                    if challenge.code_expires_at is None
                    else _from_epoch(challenge.code_expires_at)
                ),
                attempts=challenge.attempts,
                consumed=challenge.consumed,
            )
        )
        self._session.flush()

    def get_challenge(self, jti: str) -> InviteChallenge | None:
        row = self._session.get(PortalInviteChallengeRow, jti)
        if row is None:
            return None
        return InviteChallenge(
            jti=row.jti,
            patient_id=row.patient_id,
            # From the binding, never from the row — see the module docstring.
            tenant=self._tenant,
            otp_hash=row.otp_hash,
            expires_at=_to_epoch(row.expires_at),
            attempts=row.attempts,
            consumed=row.consumed,
            code_expires_at=(
                None if row.code_expires_at is None else _to_epoch(row.code_expires_at)
            ),
        )

    def set_code(self, jti: str, *, otp_hash: str, code_expires_at: int) -> None:
        """Store a newly texted code, retiring whichever one came before.

        One UPDATE of the hash and its window together, and nothing else:
        ``attempts`` is deliberately untouched, so a resend never buys more
        guesses.
        """
        self._session.execute(
            update(PortalInviteChallengeRow)
            .where(PortalInviteChallengeRow.jti == jti)
            .values(otp_hash=otp_hash, code_expires_at=_from_epoch(code_expires_at))
        )
        self._session.flush()

    def increment_attempts(self, jti: str) -> int:
        """Bump the attempt counter; return the new total.

        Incremented in SQL rather than read-modify-write: two wrong codes
        arriving together would otherwise each read the same count and each
        write count+1, costing the attacker one attempt for two guesses.
        """
        new_total = self._session.execute(
            update(PortalInviteChallengeRow)
            .where(PortalInviteChallengeRow.jti == jti)
            .values(attempts=PortalInviteChallengeRow.attempts + 1)
            .returning(PortalInviteChallengeRow.attempts)
        ).scalar_one()
        self._session.flush()
        return int(new_total)

    def mark_consumed(self, jti: str) -> None:
        self._session.execute(
            update(PortalInviteChallengeRow)
            .where(PortalInviteChallengeRow.jti == jti)
            .values(consumed=True)
        )
        self._session.flush()

    def consume_outstanding(self, patient_id: str) -> int:
        """Burn every unconsumed challenge for one patient; return the count.

        The clinician kill switch's first half: revoking portal access while
        an invitation is in flight has to stop that invitation too, or the
        patient redeems it a minute later and is back in.
        """
        result = self._session.execute(
            update(PortalInviteChallengeRow)
            .where(
                PortalInviteChallengeRow.patient_id == patient_id,
                PortalInviteChallengeRow.consumed.is_(False),
            )
            .values(consumed=True)
        )
        self._session.flush()
        return _rowcount(result)

    def has_outstanding(self, patient_id: str) -> bool:
        """Is there a live, unconsumed, unexpired invitation for this patient?"""
        now = datetime.now(tz=UTC)
        jti = self._session.execute(
            select(PortalInviteChallengeRow.jti).where(
                PortalInviteChallengeRow.patient_id == patient_id,
                PortalInviteChallengeRow.consumed.is_(False),
                PortalInviteChallengeRow.expires_at > now,
            )
        ).first()
        return jti is not None

    def has_unconsumed_challenge(self, patient_id: str) -> bool:
        """Is any invitation for this patient still unspent, expired or not?

        No expiry predicate, unlike :meth:`has_outstanding` — see the
        protocol for why the two questions differ.
        """
        jti = self._session.execute(
            select(PortalInviteChallengeRow.jti).where(
                PortalInviteChallengeRow.patient_id == patient_id,
                PortalInviteChallengeRow.consumed.is_(False),
            )
        ).first()
        return jti is not None


class DbPortalSessionStore:
    """The server-side revocation list over the session table.

    A session token's ``jti`` is only a credential while its row says so.
    Nothing here interprets a token — the caller verifies the signature
    first and brings the ``jti``.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def record(self, session: PortalSessionRecord) -> None:
        self._session.add(
            PortalSessionRow(
                jti=session.jti,
                patient_id=session.patient_id,
                issued_at=_from_epoch(session.issued_at),
                expires_at=_from_epoch(session.expires_at),
                chain_started_at=_from_epoch(session.chain_started_at),
                revoked_at=None if session.revoked_at is None else _from_epoch(session.revoked_at),
                minted_via=session.minted_via,
            )
        )
        self._session.flush()

    def get(self, jti: str) -> PortalSessionRecord | None:
        row = self._session.get(PortalSessionRow, jti)
        if row is None:
            return None
        return PortalSessionRecord(
            jti=row.jti,
            patient_id=row.patient_id,
            issued_at=_to_epoch(row.issued_at),
            expires_at=_to_epoch(row.expires_at),
            chain_started_at=_to_epoch(row.chain_started_at),
            revoked_at=None if row.revoked_at is None else _to_epoch(row.revoked_at),
            # cast: the column's CHECK constraint holds it to MintedVia's values.
            minted_via=cast("MintedVia | None", row.minted_via),
        )

    def revoke(self, jti: str, *, at: int) -> None:
        """Retire one session.

        Idempotent: an already-revoked row keeps its original
        ``revoked_at``, so a rotation cannot rewrite when access actually
        ended.
        """
        self._session.execute(
            update(PortalSessionRow)
            .where(
                PortalSessionRow.jti == jti,
                PortalSessionRow.revoked_at.is_(None),
            )
            .values(revoked_at=_from_epoch(at))
        )
        self._session.flush()

    def revoke_all_for_patient(self, patient_id: str, *, at: int) -> int:
        """Revoke every live session for one patient; return how many.

        The clinician kill switch's second half, and what makes "a leaked
        link must not grant access" hold after the step-up gate has already
        been cleared.
        """
        result = self._session.execute(
            update(PortalSessionRow)
            .where(
                PortalSessionRow.patient_id == patient_id,
                PortalSessionRow.revoked_at.is_(None),
            )
            .values(revoked_at=_from_epoch(at))
        )
        self._session.flush()
        return _rowcount(result)

    def live_count_for_patient(self, patient_id: str, *, now: int) -> int:
        """How many sessions for this patient would authenticate right now."""
        rows = self._session.execute(
            select(PortalSessionRow.expires_at).where(
                PortalSessionRow.patient_id == patient_id,
                PortalSessionRow.revoked_at.is_(None),
                PortalSessionRow.expires_at > _from_epoch(now),
            )
        ).all()
        return len(rows)

    def has_unrevoked_session(self, patient_id: str) -> bool:
        """Does any session row for this patient stand unrevoked?

        No expiry predicate, deliberately — see the protocol for why an
        expired session and a revoked one answer differently here.
        """
        jti = self._session.execute(
            select(PortalSessionRow.jti).where(
                PortalSessionRow.patient_id == patient_id,
                PortalSessionRow.revoked_at.is_(None),
            )
        ).first()
        return jti is not None


class _SessionBound:
    """A store over one already-tenant-scoped ``Session``; flushes, never commits."""

    def __init__(self, session: Session) -> None:
        self._session = session


class DbPasskeyCredentialStore(_SessionBound):
    def add(self, credential: PasskeyCredential) -> None:
        self._session.add(
            PortalPasskeyCredentialRow(
                credential_id=credential.credential_id,
                patient_id=credential.patient_id,
                user_handle=credential.user_handle,
                rp_id=credential.rp_id,
                public_key=credential.public_key,
                sign_count=credential.sign_count,
                transports=list(credential.transports),
                aaguid=credential.aaguid,
                backup_eligible=credential.backup_eligible,
                backup_state=credential.backup_state,
                enrolled_via=credential.enrolled_via,
                created_at=_from_epoch(credential.created_at),
                last_used_at=_from_epoch_or_none(credential.last_used_at),
                revoked_at=_from_epoch_or_none(credential.revoked_at),
                revoked_by=credential.revoked_by,
            )
        )
        self._session.flush()

    @staticmethod
    def _from_row(row: PortalPasskeyCredentialRow) -> PasskeyCredential:
        return PasskeyCredential(
            credential_id=row.credential_id,
            patient_id=row.patient_id,
            user_handle=row.user_handle,
            rp_id=row.rp_id,
            public_key=bytes(row.public_key),
            sign_count=row.sign_count,
            transports=tuple(row.transports or ()),
            aaguid=row.aaguid,
            backup_eligible=row.backup_eligible,
            backup_state=row.backup_state,
            enrolled_via=cast("EnrolledVia", row.enrolled_via),
            created_at=_to_epoch(row.created_at),
            last_used_at=_to_epoch_or_none(row.last_used_at),
            revoked_at=_to_epoch_or_none(row.revoked_at),
            revoked_by=cast("RevokedBy | None", row.revoked_by),
        )

    def get_active(self, credential_id: str) -> PasskeyCredential | None:
        row = self._session.get(PortalPasskeyCredentialRow, credential_id)
        return None if row is None or row.revoked_at is not None else self._from_row(row)

    def list_active(self, patient_id: str) -> list[PasskeyCredential]:
        rows = self._session.scalars(
            select(PortalPasskeyCredentialRow)
            .where(
                PortalPasskeyCredentialRow.patient_id == patient_id,
                PortalPasskeyCredentialRow.revoked_at.is_(None),
            )
            .order_by(PortalPasskeyCredentialRow.created_at)
        )
        return [self._from_row(row) for row in rows]

    def _revoke_where(self, *where: Any, at: int, by: RevokedBy) -> int:
        result = self._session.execute(
            update(PortalPasskeyCredentialRow)
            .where(*where, PortalPasskeyCredentialRow.revoked_at.is_(None))
            .values(revoked_at=_from_epoch(at), revoked_by=by)
        )
        self._session.flush()
        return _rowcount(result)

    def revoke(self, patient_id: str, credential_id: str, *, at: int, by: RevokedBy) -> bool:
        return (
            self._revoke_where(
                PortalPasskeyCredentialRow.patient_id == patient_id,
                PortalPasskeyCredentialRow.credential_id == credential_id,
                at=at,
                by=by,
            )
            > 0
        )

    def revoke_all(self, patient_id: str, *, at: int, by: RevokedBy) -> int:
        return self._revoke_where(PortalPasskeyCredentialRow.patient_id == patient_id, at=at, by=by)


class DbPasskeyChallengeStore(_SessionBound):
    def put(self, challenge: PasskeyChallenge) -> None:
        self._session.add(
            PortalPasskeyChallengeRow(
                challenge_hash=challenge.challenge_hash,
                ceremony=challenge.ceremony,
                patient_id=challenge.patient_id,
                expires_at=_from_epoch(challenge.expires_at),
                consumed_at=_from_epoch_or_none(challenge.consumed_at),
            )
        )
        self._session.flush()

    def consume(
        self, challenge_hash: str, *, ceremony: Ceremony, now: int
    ) -> PasskeyChallenge | None:
        """One conditional UPDATE, so two finishes racing on one challenge spend it once."""
        row = self._session.execute(
            update(PortalPasskeyChallengeRow)
            .where(
                PortalPasskeyChallengeRow.challenge_hash == challenge_hash,
                PortalPasskeyChallengeRow.ceremony == ceremony,
                PortalPasskeyChallengeRow.consumed_at.is_(None),
                PortalPasskeyChallengeRow.expires_at > _from_epoch(now),
            )
            .values(consumed_at=_from_epoch(now))
            .returning(
                PortalPasskeyChallengeRow.patient_id,
                PortalPasskeyChallengeRow.expires_at,
            )
        ).one_or_none()
        self._session.flush()
        if row is None:
            return None
        return PasskeyChallenge(
            challenge_hash=challenge_hash,
            ceremony=ceremony,
            patient_id=row.patient_id,
            expires_at=_to_epoch(row.expires_at),
            consumed_at=now,
        )


class DbKnownBrowserStore(_SessionBound):
    def add(self, browser: KnownBrowser) -> None:
        self._session.add(
            PortalKnownBrowserRow(
                browser_key=browser.browser_key,
                patient_id=browser.patient_id,
                token_hash=browser.token_hash,
                browser_family=browser.browser_family,
                added_via=browser.added_via,
                created_at=_from_epoch(browser.created_at),
                last_seen_at=_from_epoch(browser.last_seen_at),
                revoked_at=_from_epoch_or_none(browser.revoked_at),
                revoked_by=browser.revoked_by,
            )
        )
        self._session.flush()

    @staticmethod
    def _from_row(row: PortalKnownBrowserRow) -> KnownBrowser:
        return KnownBrowser(
            browser_key=row.browser_key,
            patient_id=row.patient_id,
            token_hash=row.token_hash,
            browser_family=row.browser_family,
            added_via=cast("BrowserAddedVia", row.added_via),
            created_at=_to_epoch(row.created_at),
            last_seen_at=_to_epoch(row.last_seen_at),
            revoked_at=_to_epoch_or_none(row.revoked_at),
            revoked_by=cast("RevokedBy | None", row.revoked_by),
        )

    def _active(self, patient_id: str) -> Any:
        return (
            select(PortalKnownBrowserRow)
            .where(
                PortalKnownBrowserRow.patient_id == patient_id,
                PortalKnownBrowserRow.revoked_at.is_(None),
            )
            .order_by(PortalKnownBrowserRow.created_at)
        )

    def find_active(self, patient_id: str, token_hash: str) -> KnownBrowser | None:
        row = self._session.scalars(
            self._active(patient_id).where(PortalKnownBrowserRow.token_hash == token_hash)
        ).one_or_none()
        return None if row is None else self._from_row(row)

    def list_active(self, patient_id: str) -> list[KnownBrowser]:
        return [self._from_row(row) for row in self._session.scalars(self._active(patient_id))]

    def _revoke_where(self, *where: Any, at: int, by: RevokedBy) -> int:
        result = self._session.execute(
            update(PortalKnownBrowserRow)
            .where(*where, PortalKnownBrowserRow.revoked_at.is_(None))
            .values(revoked_at=_from_epoch(at), revoked_by=by)
        )
        self._session.flush()
        return _rowcount(result)

    def revoke(self, patient_id: str, browser_key: str, *, at: int, by: RevokedBy) -> bool:
        return (
            self._revoke_where(
                PortalKnownBrowserRow.patient_id == patient_id,
                PortalKnownBrowserRow.browser_key == browser_key,
                at=at,
                by=by,
            )
            > 0
        )

    def revoke_all(self, patient_id: str, *, at: int, by: RevokedBy) -> int:
        return self._revoke_where(PortalKnownBrowserRow.patient_id == patient_id, at=at, by=by)


class DbSignInApprovalStore(_SessionBound):
    def add(self, approval: SignInApproval) -> None:
        self._session.add(
            PortalSignInApprovalRow(
                approval_id=approval.approval_id,
                patient_id=approval.patient_id,
                credential_id=approval.credential_id,
                browser_family=approval.browser_family,
                status=approval.status,
                completed_via=approval.completed_via,
                created_at=_from_epoch(approval.created_at),
                expires_at=_from_epoch(approval.expires_at),
            )
        )
        self._session.flush()

    def get(self, approval_id: str) -> SignInApproval | None:
        row = self._session.get(PortalSignInApprovalRow, approval_id)
        if row is None:
            return None
        return SignInApproval(
            approval_id=row.approval_id,
            patient_id=row.patient_id,
            credential_id=row.credential_id,
            browser_family=row.browser_family,
            status=cast("ApprovalStatus", row.status),
            created_at=_to_epoch(row.created_at),
            expires_at=_to_epoch(row.expires_at),
            completed_via=cast("SecondStep | None", row.completed_via),
        )

    def expire_pending(self, patient_id: str) -> int:
        result = self._session.execute(
            update(PortalSignInApprovalRow)
            .where(
                PortalSignInApprovalRow.patient_id == patient_id,
                PortalSignInApprovalRow.status == "pending",
            )
            .values(status="expired")
        )
        self._session.flush()
        return _rowcount(result)


class DbClientProtectionStore(_SessionBound):
    def get(self, patient_id: str) -> ClientProtection | None:
        row = self._session.get(PortalClientProtectionRow, patient_id)
        if row is None:
            return None
        return ClientProtection(
            patient_id=row.patient_id,
            protected=row.protected,
            set_by=row.set_by,
            set_at=_to_epoch(row.set_at),
        )

    def set(self, protection: ClientProtection) -> None:
        values = {
            "protected": protection.protected,
            "set_by": protection.set_by,
            "set_at": _from_epoch(protection.set_at),
        }
        self._session.execute(
            insert(PortalClientProtectionRow)
            .values(patient_id=protection.patient_id, **values)
            .on_conflict_do_update(index_elements=["patient_id"], set_=values)
        )
        self._session.flush()


class DbStepUpTextLedger(_SessionBound):
    def record(self, sent: StepUpText) -> None:
        self._session.add(
            PortalStepUpTextRow(
                text_id=sent.text_id,
                patient_id=sent.patient_id,
                purpose=sent.purpose,
                sent_at=_from_epoch(sent.sent_at),
            )
        )
        self._session.flush()

    def count_since(
        self, since: int, *, patient_id: str | None = None, purpose: StepUpPurpose | None = None
    ) -> int:
        query = select(func.count()).where(PortalStepUpTextRow.sent_at >= _from_epoch(since))
        if patient_id is not None:
            query = query.where(PortalStepUpTextRow.patient_id == patient_id)
        if purpose is not None:
            query = query.where(PortalStepUpTextRow.purpose == purpose)
        return int(self._session.execute(query).scalar_one())
