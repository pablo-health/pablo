# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.
"""Portal client passkey stores: one contract, the in-memory and Postgres stores.

Every contract test runs against both implementations, so the double the
service tests use cannot drift from the tables. Beside them: a freshly
provisioned practice has the six tables with row-level security off, the
revision steps down and back up cleanly, and a session from before
``minted_via`` still refreshes.

Run: ``make test-integration``.
"""

from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import pytest
from app.db.migrate_tenants import upgrade_tenant_schema
from app.db.portal_passkey_models import PortalClientProtectionRow
from app.portal import db_store, passkey_db_store, passkey_store, store
from app.portal.passkey_store import (
    ClientProtection,
    KnownBrowser,
    PasskeyChallenge,
    PasskeyCredential,
    SignInApproval,
    StepUpText,
)
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests_integration.database.test_portal_auth_store import (
    _PATIENT_A,
    _PATIENT_B,
    _drop_schema,
    _new_schema,
    _scoped,
    _shape,
)
from tests_integration.database.test_practice_owned_answers_db import _downgrade

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.portal.passkey_store import ApprovalStatus, StepUpPurpose
    from sqlalchemy.engine import Engine

_DB_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _DB_URL or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason=(
        "PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres "
        "or run via make test-integration."
    ),
)

_TABLES = (
    "portal_passkey_credentials",
    "portal_passkey_challenges",
    "portal_known_browsers",
    "portal_sign_in_approvals",
    "portal_client_protection",
    "portal_step_up_texts",
)
_REVISION_PARENT = "b7d41e9c2a65"
_CLINICIAN = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
T0 = int(time.time())


@dataclass
class _Stores:
    credentials: Any
    challenges: Any
    browsers: Any
    approvals: Any
    protection: Any
    texts: Any


@pytest.fixture(scope="module")
def tenant_schema(engine: Engine) -> Iterator[str]:
    schema = _new_schema(engine, "passkeys")
    yield schema
    _drop_schema(engine, schema)


@pytest.fixture(params=["memory", "postgres"])
def stores(request: pytest.FixtureRequest) -> Iterator[_Stores]:
    if request.param == "memory":
        yield _Stores(
            passkey_store.InMemoryPasskeyCredentialStore(),
            passkey_store.InMemoryPasskeyChallengeStore(),
            passkey_store.InMemoryKnownBrowserStore(),
            passkey_store.InMemorySignInApprovalStore(),
            passkey_store.InMemoryClientProtectionStore(),
            passkey_store.InMemoryStepUpTextLedger(),
        )
        return
    engine = request.getfixturevalue("engine")
    schema = request.getfixturevalue("tenant_schema")
    with _scoped(engine, schema) as session:
        yield _Stores(
            passkey_db_store.DbPasskeyCredentialStore(session),
            passkey_db_store.DbPasskeyChallengeStore(session),
            passkey_db_store.DbKnownBrowserStore(session),
            passkey_db_store.DbSignInApprovalStore(session),
            passkey_db_store.DbClientProtectionStore(session),
            passkey_db_store.DbStepUpTextLedger(session),
        )
        session.rollback()


def _credential(credential_id: str, patient_id: str = _PATIENT_A) -> PasskeyCredential:
    return PasskeyCredential(
        credential_id=credential_id,
        patient_id=patient_id,
        user_handle=f"handle-{patient_id[:8]}",
        rp_id="portal.example.com",
        public_key=b"\xa5\x01\x02",
        sign_count=0,
        transports=("internal", "hybrid"),
        aaguid=None,
        backup_eligible=True,
        backup_state=True,
        enrolled_via="sms",
        created_at=T0,
    )


def _browser(token_hash: str, patient_id: str = _PATIENT_A) -> KnownBrowser:
    return KnownBrowser(
        browser_key=str(uuid.uuid4()),
        patient_id=patient_id,
        token_hash=token_hash,
        browser_family="Safari on iPhone",
        added_via="enrollment",
        created_at=T0,
        last_seen_at=T0,
    )


def _hash(label: str) -> str:
    return label.ljust(64, "0")


# ---------------------------------------------------------------------------
# The contract
# ---------------------------------------------------------------------------


def test_a_credential_round_trips(stores: _Stores) -> None:
    credential = _credential("cred-1")
    stores.credentials.add(credential)

    assert stores.credentials.get_active("cred-1") == credential
    assert stores.credentials.list_active(_PATIENT_A) == [credential]
    assert stores.credentials.get_active("cred-unknown") is None


def test_a_revoked_credential_is_no_longer_active(stores: _Stores) -> None:
    stores.credentials.add(_credential("cred-1"))
    stores.credentials.add(_credential("cred-2"))
    stores.credentials.add(_credential("cred-b", patient_id=_PATIENT_B))

    assert stores.credentials.revoke(_PATIENT_A, "cred-1", at=T0 + 5, by="patient") is True
    assert stores.credentials.revoke(_PATIENT_A, "cred-1", at=T0 + 9, by="clinician") is False
    assert stores.credentials.get_active("cred-1") is None
    assert stores.credentials.revoke_all(_PATIENT_A, at=T0 + 9, by="clinician") == 1
    assert stores.credentials.list_active(_PATIENT_A) == []
    assert [c.credential_id for c in stores.credentials.list_active(_PATIENT_B)] == ["cred-b"]


def test_one_client_cannot_revoke_another_clients_credential(stores: _Stores) -> None:
    theirs = _credential("cred-b", patient_id=_PATIENT_B)
    stores.credentials.add(theirs)

    assert stores.credentials.revoke(_PATIENT_A, "cred-b", at=T0 + 5, by="patient") is False
    assert stores.credentials.get_active("cred-b") == theirs


def test_a_challenge_is_spent_once(stores: _Stores) -> None:
    stores.challenges.put(
        PasskeyChallenge(_hash("c1"), "register", patient_id=_PATIENT_A, expires_at=T0 + 300)
    )

    spent = stores.challenges.consume(_hash("c1"), ceremony="register", now=T0)

    assert spent == PasskeyChallenge(_hash("c1"), "register", _PATIENT_A, T0 + 300, T0)
    assert stores.challenges.consume(_hash("c1"), ceremony="register", now=T0) is None


def test_a_challenge_is_refused_for_the_other_ceremony_or_after_expiry(stores: _Stores) -> None:
    stores.challenges.put(
        PasskeyChallenge(_hash("c2"), "authenticate", patient_id=None, expires_at=T0 + 300)
    )

    assert stores.challenges.consume(_hash("c2"), ceremony="register", now=T0) is None
    assert stores.challenges.consume(_hash("c2"), ceremony="authenticate", now=T0 + 300) is None
    assert stores.challenges.consume(_hash("unknown"), ceremony="authenticate", now=T0) is None
    usernameless = stores.challenges.consume(_hash("c2"), ceremony="authenticate", now=T0 + 299)
    assert usernameless is not None
    assert usernameless.patient_id is None


def test_a_known_browser_is_found_by_its_client_and_token(stores: _Stores) -> None:
    mine = _browser(_hash("t1"))
    stores.browsers.add(mine)
    # The same browser, known for a second client.
    stores.browsers.add(_browser(_hash("t1"), patient_id=_PATIENT_B))

    assert stores.browsers.find_active(_PATIENT_A, _hash("t1")) == mine
    assert stores.browsers.find_active(_PATIENT_A, _hash("t2")) is None
    assert stores.browsers.list_active(_PATIENT_A) == [mine]


def test_one_token_is_known_once_per_client(stores: _Stores) -> None:
    stores.browsers.add(_browser(_hash("t1")))
    with pytest.raises((ValueError, IntegrityError)):
        stores.browsers.add(_browser(_hash("t1")))


def test_a_revoked_browser_is_no_longer_known(stores: _Stores) -> None:
    first = _browser(_hash("t1"))
    stores.browsers.add(first)
    stores.browsers.add(_browser(_hash("t2")))
    stores.browsers.add(_browser(_hash("t3"), patient_id=_PATIENT_B))

    assert stores.browsers.revoke(_PATIENT_A, first.browser_key, at=T0 + 1, by="patient") is True
    assert stores.browsers.revoke(_PATIENT_A, first.browser_key, at=T0 + 2, by="patient") is False
    assert stores.browsers.find_active(_PATIENT_A, _hash("t1")) is None
    assert stores.browsers.revoke_all(_PATIENT_A, at=T0 + 3, by="clinician") == 1
    assert stores.browsers.list_active(_PATIENT_A) == []
    assert len(stores.browsers.list_active(_PATIENT_B)) == 1


def test_one_client_cannot_revoke_another_clients_browser(stores: _Stores) -> None:
    theirs = _browser(_hash("t1"), patient_id=_PATIENT_B)
    stores.browsers.add(theirs)

    assert stores.browsers.revoke(_PATIENT_A, theirs.browser_key, at=T0 + 1, by="patient") is False
    assert stores.browsers.list_active(_PATIENT_B) == [theirs]


def test_a_revoked_browser_can_be_added_again_with_the_token_it_kept(stores: _Stores) -> None:
    first = _browser(_hash("t1"))
    stores.browsers.add(first)
    stores.browsers.revoke(_PATIENT_A, first.browser_key, at=T0 + 1, by="clinician")

    again = _browser(_hash("t1"))
    stores.browsers.add(again)

    assert stores.browsers.find_active(_PATIENT_A, _hash("t1")) == again
    assert stores.browsers.list_active(_PATIENT_A) == [again]


def test_a_key_that_is_not_a_uuid_names_nothing(stores: _Stores) -> None:
    assert stores.browsers.revoke(_PATIENT_A, "not-a-uuid", at=T0, by="patient") is False
    assert stores.approvals.get("not-a-uuid") is None


def test_a_challenge_hash_is_issued_once(stores: _Stores) -> None:
    challenge = PasskeyChallenge(_hash("c3"), "register", _PATIENT_A, expires_at=T0 + 300)
    stores.challenges.put(challenge)
    with pytest.raises((ValueError, IntegrityError)):
        stores.challenges.put(replace(challenge, ceremony="authenticate"))


def test_a_sign_in_approval_id_is_issued_once(stores: _Stores) -> None:
    stores.credentials.add(_credential("cred-1"))
    approval = SignInApproval(
        str(uuid.uuid4()), _PATIENT_A, "cred-1", "Chrome on Windows", "pending", T0, T0 + 600
    )
    stores.approvals.add(approval)
    with pytest.raises((ValueError, IntegrityError)):
        stores.approvals.add(replace(approval, status="denied"))


def test_unfinished_sign_ins_expire_for_one_client_only(stores: _Stores) -> None:
    stores.credentials.add(_credential("cred-1"))
    stores.credentials.add(_credential("cred-b", patient_id=_PATIENT_B))

    def approval(patient_id: str, credential_id: str, status: ApprovalStatus) -> SignInApproval:
        return SignInApproval(
            approval_id=str(uuid.uuid4()),
            patient_id=patient_id,
            credential_id=credential_id,
            browser_family="Chrome on Windows",
            status=status,
            created_at=T0,
            expires_at=T0 + 600,
        )

    pending = approval(_PATIENT_A, "cred-1", "pending")
    # Approved from a known browser, not yet collected by the new one.
    approved = approval(_PATIENT_A, "cred-1", "approved")
    done = replace(approval(_PATIENT_A, "cred-1", "completed"), completed_via="text")
    other = approval(_PATIENT_B, "cred-b", "pending")
    for each in (pending, approved, done, other):
        stores.approvals.add(each)

    assert stores.approvals.get(pending.approval_id) == pending
    assert stores.approvals.expire_unfinished(_PATIENT_A) == 2
    assert stores.approvals.get(pending.approval_id).status == "expired"
    assert stores.approvals.get(approved.approval_id).status == "expired"
    assert stores.approvals.get(done.approval_id) == done
    assert stores.approvals.get(other.approval_id).status == "pending"
    assert stores.approvals.get(str(uuid.uuid4())) is None


def test_protection_is_set_and_replaced(stores: _Stores) -> None:
    assert stores.protection.get(_PATIENT_A) is None

    on = ClientProtection(_PATIENT_A, protected=True, set_by=_CLINICIAN, set_at=T0)
    stores.protection.set(on)
    assert stores.protection.get(_PATIENT_A) == on

    off = replace(on, protected=False, set_at=T0 + 60)
    stores.protection.set(off)
    assert stores.protection.get(_PATIENT_A) == off
    assert stores.protection.get(_PATIENT_B) is None


def test_the_text_ledger_counts_inside_a_window(stores: _Stores) -> None:
    def sent(patient_id: str, purpose: StepUpPurpose, at: int) -> StepUpText:
        return StepUpText(str(uuid.uuid4()), patient_id, purpose, at)

    for each in (
        sent(_PATIENT_A, "enrollment", T0 - 100),
        sent(_PATIENT_A, "new_browser", T0),
        sent(_PATIENT_A, "new_browser", T0 + 10),
        sent(_PATIENT_B, "fallback", T0 + 20),
    ):
        stores.texts.record(each)

    assert stores.texts.count_since(T0) == 3
    assert stores.texts.count_since(T0 - 100) == 4
    assert stores.texts.count_since(T0, patient_id=_PATIENT_A) == 2
    assert stores.texts.count_since(T0, purpose="new_browser") == 2
    assert stores.texts.count_since(T0 + 11, patient_id=_PATIENT_A, purpose="new_browser") == 0


# ---------------------------------------------------------------------------
# Provisioning, the revision, and sessions from before minted_via
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("table", _TABLES)
def test_a_fresh_practice_has_the_table_with_row_level_security_off(
    engine: Engine, tenant_schema: str, table: str
) -> None:
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT c.relrowsecurity, c.relforcerowsecurity "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = :s AND c.relname = :t"
            ),
            {"s": tenant_schema, "t": table},
        ).one_or_none()
    assert row is not None, f"{table} missing from a freshly provisioned practice"
    assert tuple(row) == (False, False)


@pytest.mark.parametrize(
    ("table", "column"),
    [("companion_sessions", "minted_via"), ("companion_auth_challenges", "code_source")],
)
def test_a_fresh_practice_has_the_added_column(
    engine: Engine, tenant_schema: str, table: str, column: str
) -> None:
    assert any(c.startswith(f"{column} ") for c in _shape(engine, tenant_schema, table)["columns"])


def test_the_revision_steps_down_and_back_up_cleanly(engine: Engine) -> None:
    schema = _new_schema(engine, "passkeys_down")
    try:
        affected = (*_TABLES, "companion_sessions", "companion_auth_challenges")
        fresh = {table: _shape(engine, schema, table) for table in affected}

        _downgrade(engine, schema, _REVISION_PARENT)
        for table in _TABLES:
            assert _shape(engine, schema, table)["columns"] == [], table
        sessions = _shape(engine, schema, "companion_sessions")["columns"]
        assert not any(c.startswith("minted_via ") for c in sessions)

        result = upgrade_tenant_schema(engine, schema)
        assert result.status.value == "success", result.detail
        assert {table: _shape(engine, schema, table) for table in affected} == fresh
    finally:
        _drop_schema(engine, schema)


def test_protection_reads_the_row_not_a_copy_the_session_still_holds(
    engine: Engine, tenant_schema: str
) -> None:
    on = ClientProtection(_PATIENT_A, protected=True, set_by=_CLINICIAN, set_at=T0)
    with _scoped(engine, tenant_schema) as session:
        protection = passkey_db_store.DbClientProtectionStore(session)
        protection.set(on)
        # Held so the session's identity map keeps the row loaded across the upsert.
        held = session.get(PortalClientProtectionRow, _PATIENT_A)
        assert held is not None

        off = replace(on, protected=False, set_at=T0 + 60)
        protection.set(off)

        assert protection.get(_PATIENT_A) == off
        session.rollback()


def test_a_session_from_before_minted_via_still_refreshes(
    engine: Engine, tenant_schema: str
) -> None:
    from app.portal import tokens
    from app.portal.delivery import FakeSmsGateway
    from app.portal.service import PortalAuthConfig, PortalAuthService

    # Read here, not at import: verify_session_token checks exp against the real clock,
    # and this test can run more than the token's hour after collection.
    now = int(time.time())
    key = "integration-signing-key-not-a-real-secret"
    jti = uuid.uuid4().hex
    with _scoped(engine, tenant_schema) as session:
        # Written the way a row from before the column looks: no minted_via.
        session.execute(
            text(
                "INSERT INTO companion_sessions (jti, patient_id, issued_at, expires_at, "
                "chain_started_at) VALUES (:jti, CAST(:pid AS uuid), to_timestamp(:now), "
                "to_timestamp(:now + 3600), to_timestamp(:now - 500))"
            ),
            {"jti": jti, "pid": _PATIENT_A, "now": now},
        )
        sessions = db_store.DbPortalSessionStore(session)
        svc = PortalAuthService(
            config=PortalAuthConfig(signing_key=key),
            sms=FakeSmsGateway(),
            now=lambda: now,
            sessions=sessions,
        )
        token = tokens.mint_session_token(
            signing_key=key,
            claims=tokens.SessionClaims(jti=jti, patient_id=_PATIENT_A, tenant=tenant_schema),
            lifetime=tokens.TokenLifetime(issued_at=now, ttl_seconds=3600),
        )

        rotated = svc.refresh(token=token)

        record = sessions.get(rotated.jti)
        assert record is not None
        assert (record.minted_via, record.chain_started_at) == (None, now - 500)
        session.rollback()


def test_a_session_records_how_it_was_minted(engine: Engine, tenant_schema: str) -> None:
    record = store.PortalSessionRecord(
        jti=uuid.uuid4().hex,
        patient_id=_PATIENT_A,
        issued_at=T0,
        expires_at=T0 + 3600,
        chain_started_at=T0,
        minted_via="sms",
    )
    with _scoped(engine, tenant_schema) as session:
        sessions = db_store.DbPortalSessionStore(session)
        sessions.record(record)
        assert sessions.get(record.jti) == record
        session.rollback()
