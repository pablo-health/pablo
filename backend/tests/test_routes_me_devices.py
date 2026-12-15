# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Tests for GET /api/users/me/devices (enrolled companion list)."""

from typing import Any

import app.middleware.dpop as dpop_module
import pytest
from app.main import app
from app.middleware.dpop import DPOP_HEADER, INSTALL_ID_HEADER, DPoPMiddleware
from app.models.audit import AuditAction
from app.models.companion_device import CompanionDevice, CompanionEnrollment
from app.repositories.companion_device import InMemoryCompanionDeviceRepository
from app.routes.companion_devices import get_companion_device_service_dep
from app.services import AuditService
from app.services.companion_device_service import CompanionDeviceService, DeviceRevokedError
from app.utcnow import utc_now
from fastapi import FastAPI
from fastapi.testclient import TestClient

from .conftest import audited_entries
from .test_dpop_middleware import _make_keypair, _sign_proof


@pytest.fixture
def device_repo() -> InMemoryCompanionDeviceRepository:
    return InMemoryCompanionDeviceRepository()


@pytest.fixture
def devices_client(client: TestClient, device_repo: InMemoryCompanionDeviceRepository) -> Any:
    """The shared client, with the companion-device service backed by an
    in-memory repo so /me/devices has deterministic data.

    The shared ``client`` fixture clears dependency overrides on teardown.
    """
    service = CompanionDeviceService(device_repo)
    app.dependency_overrides[get_companion_device_service_dep] = lambda: service
    return client


def _enroll(
    repo: InMemoryCompanionDeviceRepository,
    *,
    install_id: str,
    user_id: str,
    platform: str = "mac",
    jkt: str = "a3f9c2e1d5b7aaaaaaaa",
    revoked: bool = False,
    public_jwk: dict[str, str] | None = None,
) -> None:
    now = utc_now()
    repo.upsert(
        CompanionDevice(
            install_id=install_id,
            user_id=user_id,
            device_public_key_jwk=public_jwk or {"kty": "EC", "crv": "P-256", "x": "x", "y": "y"},
            jkt=jkt,
            key_storage="hardware",
            platform=platform,  # type: ignore[arg-type]
            os_version="14.5",
            hostname_hash="deadbeef",
            enrolled_at=now,
            last_seen=now,
            revoked_at=now if revoked else None,
        )
    )


def test_devices_empty_returns_empty_array(devices_client: TestClient) -> None:
    resp = devices_client.get("/api/users/me/devices")
    assert resp.status_code == 200
    assert resp.json() == []


def test_devices_nonempty_returns_caller_devices(
    devices_client: TestClient, device_repo: InMemoryCompanionDeviceRepository
) -> None:
    # mock_user.id is "test-user-123" (see conftest).
    _enroll(device_repo, install_id="install-1", user_id="test-user-123")
    resp = devices_client.get("/api/users/me/devices")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body) == 1
    item = body[0]
    assert item["install_id"] == "install-1"
    assert item["platform"] == "mac"
    assert item["os_version"] == "14.5"
    # jkt_fingerprint is the first 12 chars of the stored thumbprint.
    assert item["jkt_fingerprint"] == "a3f9c2e1d5b7"
    # No PHI / no secrets leaked.
    assert "hostname_hash" not in item
    assert "device_public_key_jwk" not in item
    assert item["enrolled_at"].endswith("Z")


def test_devices_excludes_other_users_and_revoked(
    devices_client: TestClient, device_repo: InMemoryCompanionDeviceRepository
) -> None:
    _enroll(device_repo, install_id="mine", user_id="test-user-123")
    _enroll(device_repo, install_id="theirs", user_id="other-user")
    _enroll(device_repo, install_id="revoked", user_id="test-user-123", revoked=True)
    resp = devices_client.get("/api/users/me/devices")
    assert resp.status_code == 200
    install_ids = {d["install_id"] for d in resp.json()}
    assert install_ids == {"mine"}


def test_devices_lists_a_shared_install_once_for_each_user(
    devices_client: TestClient, device_repo: InMemoryCompanionDeviceRepository
) -> None:
    # Another account signed in on the same install and then revoked its own
    # enrollment; the caller's enrollment of that install is unaffected.
    _enroll(device_repo, install_id="shared", user_id="test-user-123")
    _enroll(device_repo, install_id="shared", user_id="other-user", revoked=True)
    resp = devices_client.get("/api/users/me/devices")
    assert resp.status_code == 200
    assert [d["install_id"] for d in resp.json()] == ["shared"]


# --------------------------------------------------------------------------- #
# DELETE /api/users/me/devices/{install_id}
# --------------------------------------------------------------------------- #
ME = "test-user-123"


def test_revoke_own_device_hides_it_and_is_audited(
    devices_client: TestClient,
    device_repo: InMemoryCompanionDeviceRepository,
    mock_audit_service: AuditService,
) -> None:
    _enroll(device_repo, install_id="laptop", user_id=ME)
    _enroll(device_repo, install_id="desktop", user_id=ME)

    resp = devices_client.delete("/api/users/me/devices/laptop")

    assert resp.status_code == 204
    assert device_repo.get(ME, "laptop").revoked_at is not None  # type: ignore[union-attr]
    assert device_repo.get(ME, "desktop").revoked_at is None  # type: ignore[union-attr]
    listed = devices_client.get("/api/users/me/devices").json()
    assert [d["install_id"] for d in listed] == ["desktop"]
    entries = [
        e
        for e in audited_entries(mock_audit_service)
        if e.action == AuditAction.COMPANION_DEVICE_REVOKED.value
    ]
    assert [(e.user_id, e.changes) for e in entries] == [(ME, {"install_id": "laptop"})]


@pytest.mark.parametrize(
    ("owner", "already_revoked"),
    [("other-user", False), (ME, True), (None, False)],
    ids=["another-users-install", "already-revoked", "never-enrolled"],
)
def test_revoke_without_an_active_enrollment_is_404_and_writes_nothing(
    devices_client: TestClient,
    device_repo: InMemoryCompanionDeviceRepository,
    mock_audit_service: AuditService,
    owner: str | None,
    already_revoked: bool,
) -> None:
    if owner is not None:
        _enroll(device_repo, install_id="target", user_id=owner, revoked=already_revoked)
    before = device_repo.get(owner or ME, "target")

    resp = devices_client.delete("/api/users/me/devices/target")

    assert resp.status_code == 404
    assert device_repo.get(owner or ME, "target") == before
    assert not [
        e
        for e in audited_entries(mock_audit_service)
        if e.action == AuditAction.COMPANION_DEVICE_REVOKED.value
    ]


def test_revoke_leaves_another_users_enrollment_of_the_same_install(
    devices_client: TestClient, device_repo: InMemoryCompanionDeviceRepository
) -> None:
    _enroll(device_repo, install_id="shared", user_id=ME)
    _enroll(device_repo, install_id="shared", user_id="other-user")

    assert devices_client.delete("/api/users/me/devices/shared").status_code == 204

    assert device_repo.get(ME, "shared").revoked_at is not None  # type: ignore[union-attr]
    assert device_repo.get("other-user", "shared").revoked_at is None  # type: ignore[union-attr]


def test_revoked_device_cannot_re_enroll(
    devices_client: TestClient, device_repo: InMemoryCompanionDeviceRepository
) -> None:
    public_jwk, _ = _make_keypair()
    _enroll(device_repo, install_id="laptop-0001", user_id=ME, public_jwk=public_jwk)
    assert devices_client.delete("/api/users/me/devices/laptop-0001").status_code == 204

    new_jwk, _ = _make_keypair()
    with pytest.raises(DeviceRevokedError):
        CompanionDeviceService(device_repo).enroll(
            ME,
            CompanionEnrollment(
                install_id="laptop-0001",
                platform="mac",
                device_public_key_jwk=new_jwk,
                key_storage="hardware",
            ),
        )
    stored = device_repo.get(ME, "laptop-0001")
    assert stored is not None
    assert stored.revoked_at is not None
    assert stored.device_public_key_jwk == public_jwk


class _DPoPSettings:
    enable_dpop_validation = True
    backend_base_url = ""
    app_url = "http://testserver"
    dpop_trusted_hosts = ""


def test_revoked_devices_proof_is_refused(
    devices_client: TestClient,
    device_repo: InMemoryCompanionDeviceRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The route's write is what the middleware reads: a proof that verified
    before the revoke gets 401 after it."""
    public_jwk, signing_key = _make_keypair()
    _enroll(device_repo, install_id="laptop", user_id=ME, public_jwk=public_jwk)

    api = FastAPI()
    api.add_api_route("/api/sessions/s1", lambda: {"ok": True}, methods=["GET"])
    api.add_middleware(
        DPoPMiddleware,
        settings=_DPoPSettings(),
        device_lookup=device_repo.get,
        touch=lambda _user_id, _install_id: None,
    )
    monkeypatch.setattr(dpop_module, "_resolve_user_id", lambda _request, _token: ME)
    companion = TestClient(api)

    def call() -> int:
        proof = _sign_proof(signing_key, htm="GET", htu="http://testserver/api/sessions/s1")
        headers = {"Authorization": "Bearer t", INSTALL_ID_HEADER: "laptop", DPOP_HEADER: proof}
        return companion.get("/api/sessions/s1", headers=headers).status_code

    assert call() == 200
    assert devices_client.delete("/api/users/me/devices/laptop").status_code == 204
    assert call() == 401
