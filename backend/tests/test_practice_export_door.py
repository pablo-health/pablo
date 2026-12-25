# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who may export the practice and connect its Drive copy.

The real ``require_practice_export_admin`` on the five routes, in a
production posture with the hardware-key flag on. Past the gate each route
stops somewhere cheap: no Drive client, no Drive row, the archive patched.
What the archive holds is ``test_practice_export.py``; the Drive routes past
the door are ``test_drive_copy.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import pytest
from app.api_errors import register_exception_handlers
from app.auth.service import (
    TenantContext,
    get_current_user,
    get_current_user_no_mfa,
    get_tenant_context,
    require_mfa,
)
from app.db import get_db_session
from app.db.platform_models import PracticeRow
from app.main import app as main_app
from app.models import User
from app.route_introspection import iter_api_routes
from app.routes import admin
from app.routes.admin import router as admin_router
from app.routes.drive_copy import get_drive_client, get_drive_copy_store
from app.routes.drive_copy import router as drive_copy_router
from app.routes.patients import get_export_service, get_patient_repository
from app.routes.practice_export_admin import require_practice_export_admin
from app.services import get_audit_service
from app.settings import Settings
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient

from tests.audit_fakes import RecordingAudit

if TYPE_CHECKING:
    from collections.abc import Iterator

    import httpx
    from app.repositories.practice_admin import InMemoryPracticeAdminRepository

OWNER_EMAIL = "owner@clinic.example"

#: Each route, and what it answers once the gate lets the caller through.
ROUTES = [
    ("post", "/api/admin/tenant-export", 200),
    ("get", "/api/admin/drive-copy", 200),
    ("post", "/api/admin/drive-copy/connect", 404),  # NOT_AVAILABLE: no Drive client
    ("get", "/api/admin/drive-copy/callback", 404),
    ("delete", "/api/admin/drive-copy", 404),  # NOT_CONNECTED
]


def _user(name: str, *, platform_admin: bool = False) -> User:
    return User(
        id=f"user-{name}",
        email=f"{name}@clinic.example",
        name=name,
        created_at=datetime(2024, 1, 1, tzinfo=UTC),
        is_platform_admin=platform_admin,
    )


@dataclass
class _Practice:
    """The two columns the owner check reads."""

    owner_email: str
    owner_user_id: str | None = None


class _PlatformSession:
    def get(self, model: type, key: str) -> _Practice | None:
        assert model is PracticeRow
        return _Practice(OWNER_EMAIL) if key == "p1" else None


def _stub() -> MagicMock:
    """Named: FastAPI reads an override's signature."""
    return MagicMock()


class _EmptyStore:
    def get(self) -> None:
        return None


@pytest.fixture
def acting() -> dict[str, Any]:
    return {"user": _user("owner"), "practice_id": "p1"}


@pytest.fixture
def client(acting: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(admin_router)
    app.include_router(drive_copy_router)
    app.dependency_overrides[get_current_user] = lambda: acting["user"]
    app.dependency_overrides[get_tenant_context] = lambda: TenantContext(
        user_id=acting["user"].id,
        practice_id=acting["practice_id"],
        practice_schema="practice_p1",
    )
    app.dependency_overrides[get_drive_client] = lambda: None
    app.dependency_overrides[get_drive_copy_store] = _EmptyStore
    app.dependency_overrides[get_audit_service] = RecordingAudit
    app.dependency_overrides[get_db_session] = _stub
    app.dependency_overrides[get_export_service] = _stub
    app.dependency_overrides[get_patient_repository] = _stub
    monkeypatch.setattr("app.db.get_db_session", _PlatformSession)
    monkeypatch.setattr(admin, "_practice_archive", lambda *_a: Response(b"zip"))
    settings = Settings(
        environment="production",
        database_url="postgresql://test:test@localhost:5432/test",
        webauthn_admin_require_hardware_key=True,
    )
    with patch("app.auth.service.get_settings", return_value=settings):
        yield TestClient(app)


def _call(client: TestClient, method: str, path: str, **body: Any) -> httpx.Response:
    return client.request(
        method,
        path,
        params={"code": "c", "state": "s"},
        json=body or {"attestation_version": "v1"},
    )


def _code(response: httpx.Response) -> str:
    body = response.json()
    return (body.get("detail") or body)["error"]["code"]


@pytest.fixture
def hardware_key_session() -> Iterator[None]:
    with patch("app.auth.service._session_passkey_hardware_satisfied", return_value=True):
        yield


@pytest.mark.parametrize(("method", "path", "past_the_gate"), ROUTES)
class TestTheGate:
    def test_the_owner_passes(
        self, client: TestClient, method: str, path: str, past_the_gate: int
    ) -> None:
        assert _call(client, method, path).status_code == past_the_gate

    def test_a_practice_admin_passes(
        self,
        client: TestClient,
        acting: dict[str, Any],
        practice_admins: InMemoryPracticeAdminRepository,
        method: str,
        path: str,
        past_the_gate: int,
    ) -> None:
        acting["user"] = _user("colleague")
        practice_admins.grant(acting["user"].id, "user-owner", datetime.now(UTC))
        assert _call(client, method, path).status_code == past_the_gate

    def test_a_plain_clinician_is_403(
        self, client: TestClient, acting: dict[str, Any], method: str, path: str, past_the_gate: int
    ) -> None:
        acting["user"] = _user("colleague")
        response = _call(client, method, path)
        assert response.status_code == 403
        assert _code(response) == "NOT_PRACTICE_ADMIN"

    @pytest.mark.usefixtures("hardware_key_session")
    def test_a_platform_admin_who_does_not_administer_the_practice_is_403(
        self, client: TestClient, acting: dict[str, Any], method: str, path: str, past_the_gate: int
    ) -> None:
        acting["user"] = _user("operator", platform_admin=True)
        response = _call(client, method, path)
        assert response.status_code == 403
        assert _code(response) == "NOT_PRACTICE_ADMIN"

    def test_a_caller_with_no_practice_is_403(
        self, client: TestClient, acting: dict[str, Any], method: str, path: str, past_the_gate: int
    ) -> None:
        acting["practice_id"] = None
        response = _call(client, method, path)
        assert response.status_code == 403
        assert _code(response) == "NOT_PRACTICE_ADMIN"

    def test_a_platform_admin_owner_needs_the_hardware_key(
        self, client: TestClient, acting: dict[str, Any], method: str, path: str, past_the_gate: int
    ) -> None:
        acting["user"] = _user("owner", platform_admin=True)
        response = _call(client, method, path)
        assert response.status_code == 403
        assert _code(response) == "HARDWARE_KEY_REQUIRED"

    @pytest.mark.usefixtures("hardware_key_session")
    def test_a_platform_admin_owner_with_the_hardware_key_passes(
        self, client: TestClient, acting: dict[str, Any], method: str, path: str, past_the_gate: int
    ) -> None:
        acting["user"] = _user("owner", platform_admin=True)
        assert _call(client, method, path).status_code == past_the_gate

    def test_the_session_must_have_met_mfa(
        self, method: str, path: str, past_the_gate: int
    ) -> None:
        route = next(
            r for p, r in iter_api_routes(main_app) if p == path and method.upper() in r.methods
        )
        calls = _calls(route.dependant)
        assert require_practice_export_admin in calls
        assert require_mfa in calls
        assert get_current_user_no_mfa not in calls


def _calls(dependant: Any) -> set[Any]:
    found = {dependant.call}
    for sub in dependant.dependencies:
        found |= _calls(sub)
    return found


class TestTheTableDump:
    def test_a_practice_owner_is_refused(self, client: TestClient) -> None:
        response = _call(client, "post", "/api/admin/tenant-export", raw=True)
        assert response.status_code == 403
        assert _code(response) == "ADMIN_REQUIRED"

    @pytest.mark.usefixtures("hardware_key_session")
    def test_the_platform_admin_owner_gets_it(
        self, client: TestClient, acting: dict[str, Any]
    ) -> None:
        acting["user"] = _user("owner", platform_admin=True)

        def _dump(*_a: Any, **_k: Any) -> Iterator[bytes]:
            yield b"\x1f\x8b"

        with patch.object(admin, "stream_tenant_archive", side_effect=_dump):
            response = _call(client, "post", "/api/admin/tenant-export", raw=True)
        assert response.status_code == 200
