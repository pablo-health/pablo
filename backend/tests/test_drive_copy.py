# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Connecting a practice's Google Drive for its weekly copy.

The routes run with the real Drive client, whose HTTP goes to ``FakeGoogle``
through an httpx transport, the real signed state and the real PKCE store
(Redis faked by the conftest). The row store is in memory; the Postgres one is
covered in tests_integration.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from app.api_errors import register_exception_handlers
from app.auth.service import (
    TenantContext,
    get_current_user,
    get_tenant_context,
    require_admin,
    require_admin_hardware_key,
)
from app.drive_copy.attestation import ATTESTATION_STATEMENTS, CURRENT_ATTESTATION_VERSION
from app.drive_copy.google_drive import SCOPES, GoogleDriveClient
from app.drive_copy.store import AlreadyConnectedError
from app.drive_copy.token_crypto import drive_token_key
from app.jobs import practice_drive_copy
from app.models import User
from app.models.audit import AuditAction
from app.routes.drive_copy import get_drive_client, get_drive_copy_store, router
from app.services import get_audit_service
from app.services.token_encryption import TokenEncryptionError, decrypt_tokens, encrypt_tokens
from app.settings import Settings, get_settings
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.audit_fakes import RecordingAudit
from tests.test_calendar_provider_seam import (  # noqa: F401 — autouse: a key for the state and the token
    _set_encryption_key,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.db.drive_copy_models import PracticeDriveCopyRow

CLIENT_ID = "drive-client-id.apps.googleusercontent.com"
REFRESH_TOKEN = "1//refresh-token-from-google"
BASE = "/api/admin/drive-copy"
ADMIN_ID = "00000000-0000-4000-8000-0000000000a1"
OTHER_ADMIN_ID = "00000000-0000-4000-8000-0000000000a2"


def _user(user_id: str, *, admin: bool) -> User:
    return User(
        id=user_id,
        email=f"{user_id[-2:]}@example.com",
        name="Someone",
        created_at=datetime(2024, 1, 1, tzinfo=UTC),
        is_platform_admin=admin,
    )


def _jwt(claims: dict[str, Any]) -> str:
    def part(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'RS256'})}.{part(claims)}.signature"


class FakeGoogle:
    """Google's token, Drive and revoke endpoints, as far as a connect uses them."""

    def __init__(self) -> None:
        self.hosted_domain: str | None = "clinic.example"
        self.scope = " ".join(SCOPES)
        self.token_requests: list[dict[str, list[str]]] = []
        self.folders_made: list[dict[str, Any]] = []
        self.revoked: list[str] = []
        self.claims: dict[str, Any] = {}
        self.folder_status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/token":
            self.token_requests.append(parse_qs(request.content.decode()))
            claims: dict[str, Any] = {
                "iss": "https://accounts.google.com",
                "aud": CLIENT_ID,
                "email": "office@clinic.example",
            }
            if self.hosted_domain:
                claims["hd"] = self.hosted_domain
            claims.update(self.claims)
            return httpx.Response(
                200,
                json={
                    "access_token": "ya29.access",
                    "refresh_token": REFRESH_TOKEN,
                    "scope": self.scope,
                    "id_token": _jwt(claims),
                },
            )
        if path == "/drive/v3/files":
            assert request.headers["Authorization"] == "Bearer ya29.access"
            self.folders_made.append(json.loads(request.content))
            if self.folder_status != 200:
                return httpx.Response(self.folder_status)
            return httpx.Response(200, json={"id": "folder-123"})
        if path == "/revoke":
            self.revoked.append(parse_qs(request.content.decode())["token"][0])
            return httpx.Response(200)
        return httpx.Response(404)


class MemoryStore:
    def __init__(self) -> None:
        self.row: PracticeDriveCopyRow | None = None
        self.lose_the_race = False

    def get(self) -> PracticeDriveCopyRow | None:
        return self.row

    def add(self, row: PracticeDriveCopyRow) -> None:
        if self.lose_the_race or self.row is not None:
            raise AlreadyConnectedError
        self.row = row

    def delete(self) -> None:
        self.row = None


@pytest.fixture(autouse=True)
def _drive_key(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("GOOGLE_DRIVE_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _sealed(token: str) -> str:
    return encrypt_tokens({"refresh_token": token}, key=drive_token_key())


@pytest.fixture
def google() -> FakeGoogle:
    return FakeGoogle()


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore()


@pytest.fixture
def audit() -> RecordingAudit:
    return RecordingAudit()


@pytest.fixture
def app(google: FakeGoogle, store: MemoryStore, audit: RecordingAudit) -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(router)
    app.dependency_overrides[get_tenant_context] = lambda: TenantContext(
        user_id=ADMIN_ID, practice_id="p1", practice_schema="practice_p1"
    )
    app.dependency_overrides[get_drive_client] = lambda: GoogleDriveClient(
        client_id=CLIENT_ID,
        client_secret="secret",  # noqa: S106 — a placeholder
        base_url="http://google.test",
        transport=httpx.MockTransport(google),
    )
    app.dependency_overrides[get_drive_copy_store] = lambda: store
    app.dependency_overrides[get_audit_service] = lambda: audit
    return app


def _as(app: FastAPI, user: User) -> TestClient:
    app.dependency_overrides[require_admin] = lambda: user
    app.dependency_overrides[require_admin_hardware_key] = lambda: user
    return TestClient(app)


@pytest.fixture
def admin(app: FastAPI) -> TestClient:
    return _as(app, _user(ADMIN_ID, admin=True))


def _connect(client: TestClient) -> str:
    """Start a connect and return the state Google would hand back."""
    response = client.post(
        f"{BASE}/connect", json={"attestation_version": CURRENT_ATTESTATION_VERSION}
    )
    assert response.status_code == 200, response.text
    query = parse_qs(urlparse(response.json()["authorization_url"]).query)
    return query["state"][0]


def _callback(client: TestClient, state: str) -> httpx.Response:
    return client.get(f"{BASE}/callback", params={"code": "auth-code", "state": state})


class TestTheConsentRequest:
    def test_the_scopes_are_exactly_openid_email_and_drive_file(self) -> None:
        assert SCOPES == ("openid", "email", "https://www.googleapis.com/auth/drive.file")

    def test_the_url_asks_for_those_scopes_offline_with_pkce(
        self, admin: TestClient, google: FakeGoogle
    ) -> None:
        response = admin.post(
            f"{BASE}/connect", json={"attestation_version": CURRENT_ATTESTATION_VERSION}
        )
        url = urlparse(response.json()["authorization_url"])
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        assert url.path == "/o/oauth2/auth"
        assert query["scope"].split() == list(SCOPES)
        assert query["access_type"] == "offline"
        assert query["prompt"] == "consent"
        assert query["code_challenge_method"] == "S256"
        assert query["redirect_uri"].endswith("/dashboard/settings/export")

        _callback(admin, query["state"])
        verifier = google.token_requests[0]["code_verifier"][0]
        digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        assert digest.rstrip(b"=").decode() == query["code_challenge"]

    def test_an_outdated_attestation_is_refused(self, admin: TestClient) -> None:
        response = admin.post(f"{BASE}/connect", json={"attestation_version": "v0"})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "ATTESTATION_OUTDATED"

    def test_without_a_client_id_connect_is_unavailable(
        self, app: FastAPI, admin: TestClient
    ) -> None:
        app.dependency_overrides[get_drive_client] = lambda: None
        response = admin.post(
            f"{BASE}/connect", json={"attestation_version": CURRENT_ATTESTATION_VERSION}
        )
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "NOT_AVAILABLE"


class TestTheCallback:
    def test_a_workspace_account_is_stored_with_its_token_encrypted(
        self, admin: TestClient, store: MemoryStore, audit: RecordingAudit, google: FakeGoogle
    ) -> None:
        response = _callback(admin, _connect(admin))

        assert response.status_code == 200, response.text
        row = store.row
        assert row is not None
        assert row.connected_by_user_id == ADMIN_ID
        assert row.account_email == "office@clinic.example"
        assert row.hosted_domain == "clinic.example"
        assert row.folder_id == "folder-123"
        assert REFRESH_TOKEN not in row.refresh_token
        assert decrypt_tokens(row.refresh_token, key=drive_token_key()) == {
            "refresh_token": REFRESH_TOKEN
        }
        with pytest.raises(TokenEncryptionError):
            decrypt_tokens(row.refresh_token)  # the calendar key does not open it
        assert google.folders_made == [
            {"name": "Pablo practice copies", "mimeType": "application/vnd.google-apps.folder"}
        ]
        assert REFRESH_TOKEN not in response.text
        [entry] = audit.entries
        assert entry["action"] is AuditAction.DRIVE_COPY_CONNECTED
        assert entry["changes"]["attestation_statement_version"] == CURRENT_ATTESTATION_VERSION
        assert (
            entry["changes"]["attestation_statement"]
            == (ATTESTATION_STATEMENTS[CURRENT_ATTESTATION_VERSION])
        )
        assert row.attestation_version == CURRENT_ATTESTATION_VERSION

    def test_the_token_never_reaches_a_log(
        self, admin: TestClient, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.DEBUG):
            _callback(admin, _connect(admin))
            admin.delete(BASE)
        assert not any(REFRESH_TOKEN in record.getMessage() for record in caplog.records)

    def test_a_personal_account_is_refused_and_nothing_is_kept(
        self, admin: TestClient, store: MemoryStore, audit: RecordingAudit, google: FakeGoogle
    ) -> None:
        google.hosted_domain = None

        response = _callback(admin, _connect(admin))

        assert response.status_code == 422
        assert response.json()["error"]["code"] == "WORKSPACE_ACCOUNT_REQUIRED"
        assert store.row is None
        assert google.folders_made == []
        assert google.revoked == [REFRESH_TOKEN]
        assert audit.entries == []

    def test_a_grant_without_drive_access_is_refused(
        self, admin: TestClient, store: MemoryStore, google: FakeGoogle
    ) -> None:
        google.scope = "openid email"
        response = _callback(admin, _connect(admin))
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "DRIVE_ACCESS_NOT_GRANTED"
        assert store.row is None
        assert google.revoked == [REFRESH_TOKEN]

    @pytest.mark.parametrize(
        "claims",
        [
            {"aud": "another-client.apps.googleusercontent.com"},
            {"iss": "https://accounts.example.com"},
            {"email": ""},
        ],
        ids=["another-aud", "another-iss", "no-email"],
    )
    def test_an_id_token_not_meant_for_pablo_is_refused_and_withdrawn(
        self,
        admin: TestClient,
        store: MemoryStore,
        audit: RecordingAudit,
        google: FakeGoogle,
        claims: dict[str, Any],
    ) -> None:
        google.claims = claims

        response = _callback(admin, _connect(admin))

        assert response.status_code == 400
        assert response.json()["error"]["code"] == "GOOGLE_ANSWER_UNREADABLE"
        assert store.row is None
        assert google.folders_made == []
        assert google.revoked == [REFRESH_TOKEN]
        assert audit.entries == []

    def test_a_folder_google_will_not_make_is_refused_and_withdrawn(
        self, admin: TestClient, store: MemoryStore, audit: RecordingAudit, google: FakeGoogle
    ) -> None:
        google.folder_status = 500

        response = _callback(admin, _connect(admin))

        assert response.status_code == 400
        assert response.json()["error"]["code"] == "GOOGLE_REFUSED"
        assert store.row is None
        assert google.revoked == [REFRESH_TOKEN]
        assert audit.entries == []

    def test_a_state_minted_for_another_admin_is_refused(
        self, app: FastAPI, store: MemoryStore, google: FakeGoogle
    ) -> None:
        state = _connect(_as(app, _user(ADMIN_ID, admin=True)))

        response = _callback(_as(app, _user(OTHER_ADMIN_ID, admin=True)), state)

        assert response.status_code == 400
        assert response.json()["error"]["code"] == "INVALID_STATE"
        assert store.row is None
        assert google.token_requests == []

    def test_a_replayed_state_finds_nothing(self, admin: TestClient, store: MemoryStore) -> None:
        state = _connect(admin)
        assert _callback(admin, state).status_code == 200
        store.row = None

        response = _callback(admin, state)

        assert response.status_code == 400
        assert response.json()["error"]["code"] == "CONNECT_EXPIRED"

    def test_a_missing_state_is_refused(self, admin: TestClient) -> None:
        response = admin.get(f"{BASE}/callback", params={"code": "auth-code"})
        assert response.json()["error"]["code"] == "INVALID_STATE"


class TestOneConnectionPerPractice:
    def test_a_second_connect_is_409(self, admin: TestClient) -> None:
        _callback(admin, _connect(admin))
        response = admin.post(
            f"{BASE}/connect", json={"attestation_version": CURRENT_ATTESTATION_VERSION}
        )
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "ALREADY_CONNECTED"

    def test_a_callback_after_another_admin_connected_is_409(
        self, app: FastAPI, store: MemoryStore, google: FakeGoogle
    ) -> None:
        first = _as(app, _user(ADMIN_ID, admin=True))
        state = _connect(first)
        second = _as(app, _user(OTHER_ADMIN_ID, admin=True))
        _callback(second, _connect(second))

        response = _callback(_as(app, _user(ADMIN_ID, admin=True)), state)

        assert response.status_code == 409
        assert store.row is not None
        assert store.row.connected_by_user_id == OTHER_ADMIN_ID

    def test_losing_the_insert_race_is_409_and_withdraws_the_grant(
        self, admin: TestClient, store: MemoryStore, google: FakeGoogle
    ) -> None:
        state = _connect(admin)
        store.lose_the_race = True

        response = _callback(admin, state)

        assert response.status_code == 409
        assert response.json()["error"]["code"] == "ALREADY_CONNECTED"
        assert google.revoked == [REFRESH_TOKEN]


class TestDisconnect:
    def test_it_revokes_at_google_and_deletes_the_row(
        self, admin: TestClient, store: MemoryStore, google: FakeGoogle, audit: RecordingAudit
    ) -> None:
        _callback(admin, _connect(admin))

        response = admin.delete(BASE)

        assert response.status_code == 204
        assert google.revoked == [REFRESH_TOKEN]
        assert store.row is None
        assert audit.entries[-1]["action"] is AuditAction.DRIVE_COPY_DISCONNECTED
        assert audit.entries[-1]["changes"] == {"revoked_at_google": True}

    def test_a_revoke_google_refuses_still_disconnects(
        self, admin: TestClient, store: MemoryStore
    ) -> None:
        _callback(admin, _connect(admin))
        assert store.row is not None
        store.row.refresh_token = _sealed("already-gone")

        with patch.object(FakeGoogle, "__call__", lambda _self, _r: httpx.Response(400)):
            response = admin.delete(BASE)
        assert response.status_code == 204
        assert store.row is None

    def test_nothing_connected_is_404(self, admin: TestClient) -> None:
        response = admin.delete(BASE)
        assert response.status_code == 404

    def test_a_token_that_will_not_open_is_deleted_without_a_revoke(
        self, admin: TestClient, store: MemoryStore, google: FakeGoogle, audit: RecordingAudit
    ) -> None:
        _callback(admin, _connect(admin))
        assert store.row is not None
        store.row.refresh_token = encrypt_tokens({"refresh_token": REFRESH_TOKEN})

        response = admin.delete(BASE)

        assert response.status_code == 204
        assert store.row is None
        assert google.revoked == []
        assert audit.entries[-1]["changes"] == {"revoked_at_google": False}


class TestStatus:
    KEYS = frozenset(
        {
            "available",
            "connected",
            "account_email",
            "folder_url",
            "last_success_at",
            "last_run_at",
            "status",
            "attestation",
        }
    )

    def test_the_shape_matches_the_contract(self, admin: TestClient) -> None:
        body = admin.get(BASE).json()
        assert set(body) == self.KEYS
        assert body["attestation"] == {
            "version": CURRENT_ATTESTATION_VERSION,
            "text": ATTESTATION_STATEMENTS[CURRENT_ATTESTATION_VERSION],
        }
        assert body["available"] is True
        assert body["connected"] is False
        assert body["status"] == "never_run"

    def test_connected_and_never_run(self, admin: TestClient) -> None:
        _callback(admin, _connect(admin))
        body = admin.get(BASE).json()
        assert body["connected"] is True
        assert body["account_email"] == "office@clinic.example"
        assert body["folder_url"] == "https://drive.google.com/drive/folders/folder-123"
        assert body["status"] == "never_run"

    @pytest.mark.parametrize(
        ("failures", "error_code", "expected"),
        [
            (0, None, "ok"),
            (2, "UPLOAD_FAILED", "failing"),
            (1, "TOKEN_REVOKED", "reconnect_needed"),
            (1, "CONNECTOR_NOT_ADMIN", "reconnect_needed"),
        ],
    )
    def test_after_a_run(
        self,
        admin: TestClient,
        store: MemoryStore,
        failures: int,
        error_code: str | None,
        expected: str,
    ) -> None:
        _callback(admin, _connect(admin))
        assert store.row is not None
        store.row.last_run_at = datetime(2026, 12, 20, 3, tzinfo=UTC)
        store.row.consecutive_failures = failures
        store.row.last_error_code = error_code
        body = admin.get(BASE).json()
        assert body["status"] == expected
        assert body["last_run_at"] == "2026-12-20T03:00:00+00:00"

    def test_without_a_client_id_it_is_off(self, app: FastAPI, admin: TestClient) -> None:
        app.dependency_overrides[get_drive_client] = lambda: None
        body = admin.get(BASE).json()
        assert body["available"] is False
        assert body["status"] == "off"

    def test_a_token_that_will_not_open_needs_a_reconnect(
        self, admin: TestClient, store: MemoryStore
    ) -> None:
        _callback(admin, _connect(admin))
        assert store.row is not None
        store.row.refresh_token = encrypt_tokens({"refresh_token": REFRESH_TOKEN})

        assert admin.get(BASE).json()["status"] == "reconnect_needed"


class TestTheDriveKey:
    """The copy is off unless the deployment set both a client id and its own key."""

    @pytest.fixture
    def configured(self, app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
        app.dependency_overrides.pop(get_drive_client)
        monkeypatch.setenv("GOOGLE_DRIVE_CLIENT_ID", CLIENT_ID)
        get_settings.cache_clear()
        return app

    def test_with_both_set_it_is_available(self, configured: FastAPI) -> None:
        body = _as(configured, _user(ADMIN_ID, admin=True)).get(BASE).json()
        assert body["available"] is True

    @pytest.mark.parametrize("key", ["", "bm90LTMyLWJ5dGVz"])
    def test_without_a_usable_key_it_is_off_and_connect_is_refused(
        self, configured: FastAPI, monkeypatch: pytest.MonkeyPatch, key: str
    ) -> None:
        monkeypatch.setenv("GOOGLE_DRIVE_ENCRYPTION_KEY", key)
        get_settings.cache_clear()
        admin = _as(configured, _user(ADMIN_ID, admin=True))

        body = admin.get(BASE).json()
        connect = admin.post(
            f"{BASE}/connect", json={"attestation_version": CURRENT_ATTESTATION_VERSION}
        )

        assert body["available"] is False
        assert body["status"] == "off"
        assert connect.status_code == 404
        assert connect.json()["error"]["code"] == "NOT_AVAILABLE"

    def test_without_a_key_the_weekly_run_skips_every_practice(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setenv("GOOGLE_DRIVE_CLIENT_ID", CLIENT_ID)
        monkeypatch.setenv("GOOGLE_DRIVE_ENCRYPTION_KEY", "")
        get_settings.cache_clear()

        with (
            patch.object(practice_drive_copy, "configure_job_logging"),
            patch.object(practice_drive_copy, "list_active_practice_registry") as practices,
            caplog.at_level(logging.WARNING),
        ):
            assert practice_drive_copy.run() == 0
        practices.assert_not_called()
        assert "drive_copy_skipped reason=no_usable_encryption_key" in caplog.text


class TestTheDoor:
    """The real admin gates, in a production posture."""

    @pytest.fixture
    def production(self) -> Iterator[None]:
        settings = Settings(
            environment="production",
            database_url="postgresql://test:test@localhost:5432/test",
            webauthn_admin_require_hardware_key=True,
        )
        with patch("app.auth.service.get_settings", return_value=settings):
            yield

    @pytest.mark.usefixtures("production")
    @pytest.mark.parametrize(
        ("method", "path"),
        [("get", BASE), ("post", f"{BASE}/connect"), ("get", f"{BASE}/callback"), ("delete", BASE)],
    )
    def test_a_clinician_who_is_not_an_admin_is_403(
        self, app: FastAPI, method: str, path: str
    ) -> None:
        app.dependency_overrides[get_current_user] = lambda: _user(ADMIN_ID, admin=False)
        response = TestClient(app).request(
            method,
            path,
            params={"code": "c", "state": "s"},
            json={"attestation_version": CURRENT_ATTESTATION_VERSION},
        )
        assert response.status_code == 403
        assert response.json()["detail"]["error"]["code"] == "ADMIN_REQUIRED"

    @pytest.mark.usefixtures("production")
    @pytest.mark.parametrize(
        ("method", "path"),
        [("post", f"{BASE}/connect"), ("get", f"{BASE}/callback"), ("delete", BASE)],
    )
    def test_an_admin_without_a_hardware_key_cannot_connect_or_disconnect(
        self, app: FastAPI, store: MemoryStore, method: str, path: str
    ) -> None:
        app.dependency_overrides[get_current_user] = lambda: _user(ADMIN_ID, admin=True)
        response = TestClient(app).request(
            method,
            path,
            params={"code": "c", "state": "s"},
            json={"attestation_version": CURRENT_ATTESTATION_VERSION},
        )
        assert response.status_code == 403
        assert response.json()["detail"]["error"]["code"] == "HARDWARE_KEY_REQUIRED"

    @pytest.mark.usefixtures("production")
    def test_an_admin_without_a_hardware_key_can_read_the_status(self, app: FastAPI) -> None:
        app.dependency_overrides[get_current_user] = lambda: _user(ADMIN_ID, admin=True)
        assert TestClient(app).get(BASE).status_code == 200


def test_the_stand_in_origin_is_refused_outside_development() -> None:
    with pytest.raises(ValueError, match="GOOGLE_DRIVE_BASE_URL"):
        Settings(
            environment="production",
            database_url="postgresql://test:test@localhost:5432/test",
            google_drive_base_url="http://localhost:9000",
        )
