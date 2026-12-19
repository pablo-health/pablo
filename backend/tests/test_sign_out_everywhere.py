# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""POST /api/auth/sign-out revokes the caller's sessions on every device."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from app.auth import sign_out_everywhere as revocation
from app.main import app
from app.models.audit import AuditAction
from fastapi.testclient import TestClient

from .conftest import audited_entries

if TYPE_CHECKING:
    from app.repositories.identity import InMemoryIdentityRepository
    from app.services import AuditService

FIREBASE_UID = "fb-uid-distinct-from-user-id"


def _signed_out_rows(audit: AuditService) -> list[tuple[str, Any]]:
    return [
        (e.user_id, e.changes)
        for e in audited_entries(audit)
        if e.action == AuditAction.SIGNED_OUT_EVERYWHERE.value
    ]


@pytest.fixture
def revoked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr("app.routes.auth.sign_out_everywhere", calls.append)
    return calls


@pytest.fixture
def firebase_linked(mock_identity_repo: InMemoryIdentityRepository, mock_user_id: str) -> None:
    mock_identity_repo._mappings.clear()
    mock_identity_repo.link("firebase", FIREBASE_UID, mock_user_id)


def test_helper_revokes_the_accounts_refresh_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(revocation, "initialize_firebase_app", lambda: None)
    monkeypatch.setattr(revocation.firebase_auth, "revoke_refresh_tokens", calls.append)

    revocation.sign_out_everywhere(FIREBASE_UID)

    assert calls == [FIREBASE_UID]


@pytest.mark.usefixtures("firebase_linked")
def test_sign_out_revokes_the_callers_firebase_account_and_audits(
    client: TestClient,
    revoked: list[str],
    mock_user_id: str,
    mock_audit_service: AuditService,
) -> None:
    resp = client.post("/api/auth/sign-out")

    assert resp.status_code == 204
    assert revoked == [FIREBASE_UID]
    assert _signed_out_rows(mock_audit_service) == [(mock_user_id, {"reason": "sign_out"})]


def test_sign_out_without_a_firebase_identity_revokes_nothing(
    client: TestClient,
    revoked: list[str],
    mock_identity_repo: InMemoryIdentityRepository,
    mock_audit_service: AuditService,
) -> None:
    mock_identity_repo._mappings.clear()

    resp = client.post("/api/auth/sign-out")

    assert resp.status_code == 204
    assert revoked == []
    assert _signed_out_rows(mock_audit_service) == []


@pytest.mark.usefixtures("firebase_linked")
def test_a_failed_revocation_fails_the_request_and_writes_no_row(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    mock_audit_service: AuditService,
) -> None:
    def _refuse(_uid: str) -> None:
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr("app.routes.auth.sign_out_everywhere", _refuse)

    with pytest.raises(RuntimeError):
        client.post("/api/auth/sign-out")
    assert _signed_out_rows(mock_audit_service) == []


def test_sign_out_needs_a_signed_in_caller(revoked: list[str]) -> None:
    app.dependency_overrides.clear()

    resp = TestClient(app).post("/api/auth/sign-out")

    assert resp.status_code in (401, 403)
    assert revoked == []
