# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Postgres-backed client passkey state.

The database half of :mod:`app.portal.passkey_store`. Each store is bound to
an already-tenant-scoped ``Session`` and flushes, never commits, exactly as
:mod:`app.portal.db_store` does. These tables have no row security, so a write
keyed by a value from the request also filters on the client it acts for.

Nothing here is logged.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from ..db.portal_passkey_models import (
    PortalClientProtectionRow,
    PortalKnownBrowserRow,
    PortalPasskeyChallengeRow,
    PortalPasskeyCredentialRow,
    PortalSignInApprovalRow,
    PortalStepUpTextRow,
)
from ..repositories.postgres.patient import _is_uuid
from .db_store import _from_epoch, _rowcount, _to_epoch
from .passkey_store import (
    UNFINISHED_APPROVAL_STATUSES,
    ClientProtection,
    KnownBrowser,
    PasskeyChallenge,
    PasskeyCredential,
    SignInApproval,
    StepUpText,
)

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

    from .passkey_store import (
        ApprovalStatus,
        BrowserAddedVia,
        Ceremony,
        EnrolledVia,
        RevokedBy,
        SecondStep,
        StepUpPurpose,
    )


def _from_epoch_or_none(seconds: int | None) -> datetime | None:
    return None if seconds is None else _from_epoch(seconds)


def _to_epoch_or_none(moment: datetime | None) -> int | None:
    return None if moment is None else _to_epoch(moment)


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
        # The key comes from the request and the column is a uuid: anything
        # else names no browser, and Postgres would raise rather than miss.
        if not _is_uuid(browser_key):
            return False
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
        # A request-supplied id that is not a uuid names no approval.
        if not _is_uuid(approval_id):
            return None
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

    def expire_unfinished(self, patient_id: str) -> int:
        result = self._session.execute(
            update(PortalSignInApprovalRow)
            .where(
                PortalSignInApprovalRow.patient_id == patient_id,
                PortalSignInApprovalRow.status.in_(UNFINISHED_APPROVAL_STATUSES),
            )
            .values(status="expired")
        )
        self._session.flush()
        return _rowcount(result)


class DbClientProtectionStore(_SessionBound):
    def get(self, patient_id: str) -> ClientProtection | None:
        # populate_existing: set() upserts in SQL, behind the identity map's back.
        row = self._session.get(PortalClientProtectionRow, patient_id, populate_existing=True)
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
