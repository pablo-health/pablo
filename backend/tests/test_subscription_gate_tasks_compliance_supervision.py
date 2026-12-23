# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Tasks, compliance and supervision under each subscription access level.

These records stop accepting writes in read-only access and stay readable;
no access refuses the reads too. The template catalogs hold no practice data
and stay open at every level.
"""

from __future__ import annotations

import sys
from types import ModuleType
from typing import TYPE_CHECKING, Any

import pytest
from app.auth import service as auth_service
from app.auth.service import require_active_subscription, require_baa_acceptance
from app.main import app
from app.repositories import (
    get_compliance_document_repository,
    get_compliance_item_repository,
    get_supervision_repository,
    get_task_repository,
)
from app.settings import get_settings
from fastapi.testclient import TestClient

if TYPE_CHECKING:
    from collections.abc import Callable

    from app.settings import Settings

SUBSCRIPTION_MODULE = f"{auth_service.__package__.rsplit('.', 1)[0]}.routes.subscription"

WRITES = [
    ("POST", "/api/tasks"),
    ("PUT", "/api/tasks/x"),
    ("POST", "/api/tasks/x/complete"),
    ("DELETE", "/api/tasks/x"),
    ("POST", "/api/tasks/x/documents"),
    ("DELETE", "/api/tasks/documents/x"),
    ("POST", "/api/compliance"),
    ("PUT", "/api/compliance/x"),
    ("POST", "/api/compliance/x/complete"),
    ("DELETE", "/api/compliance/x"),
    ("POST", "/api/compliance/x/documents"),
    ("DELETE", "/api/compliance/documents/x"),
    ("POST", "/api/supervision"),
    ("PUT", "/api/supervision/x"),
    ("DELETE", "/api/supervision/x"),
    ("POST", "/api/supervision/x/hours"),
]
LISTS = ["/api/tasks", "/api/compliance", "/api/supervision"]
OTHER_READS = [
    "/api/tasks/x",
    "/api/tasks/x/documents",
    "/api/tasks/documents/x/file",
    "/api/compliance/x/documents",
    "/api/compliance/documents/x/file",
    "/api/supervision/x/hours",
]
TEMPLATES = ["/api/tasks/templates", "/api/compliance/templates"]


class _EmptyRepo:
    """Every repository call returns nothing, so a list reaches 200."""

    def __getattr__(self, _name: str) -> Callable[..., Any]:
        return lambda *_a, **_k: []


@pytest.fixture
def client_at(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], TestClient]:
    """The real app with the gate live, at the access level the test names."""
    app.dependency_overrides.pop(require_active_subscription, None)
    app.dependency_overrides.pop(require_baa_acceptance, None)
    for dep in (
        get_task_repository,
        get_compliance_item_repository,
        get_compliance_document_repository,
        get_supervision_repository,
    ):
        monkeypatch.setitem(app.dependency_overrides, dep, _EmptyRepo)
    settings = get_settings().model_copy(update={"pablo_edition": "solo"})
    monkeypatch.setattr(auth_service, "get_settings", lambda: settings)

    def at(level: str) -> TestClient:
        status = "active" if level == "full" else "canceled"
        module = ModuleType(SUBSCRIPTION_MODULE)

        def fetch(_email: str, _settings: Settings, *, user_id: str) -> dict[str, str]:
            return {"status": status, "access_level": level}

        module._fetch_subscription = fetch  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, SUBSCRIPTION_MODULE, module)
        return TestClient(app, raise_server_exceptions=False)

    return at


def _code(response: Any) -> str | None:
    detail = response.json().get("detail")
    return detail.get("error", {}).get("code") if isinstance(detail, dict) else None


@pytest.mark.parametrize(("method", "path"), WRITES)
def test_read_only_refuses_each_write(
    client_at: Callable[[str], TestClient], method: str, path: str
) -> None:
    response = client_at("read_only").request(method, path)
    assert response.status_code == 403
    assert _code(response) == "SUBSCRIPTION_READONLY"


@pytest.mark.parametrize(("method", "path"), WRITES)
def test_full_access_lets_each_write_reach_its_handler(
    client_at: Callable[[str], TestClient], method: str, path: str
) -> None:
    response = client_at("full").request(method, path)
    assert response.status_code != 403, response.text


@pytest.mark.parametrize("path", LISTS + TEMPLATES)
@pytest.mark.parametrize("level", ["full", "read_only"])
def test_lists_and_templates_read_in_full_and_read_only(
    client_at: Callable[[str], TestClient], level: str, path: str
) -> None:
    response = client_at(level).get(path)
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("path", OTHER_READS)
def test_read_only_lets_other_reads_through(
    client_at: Callable[[str], TestClient], path: str
) -> None:
    assert client_at("read_only").get(path).status_code != 403


@pytest.mark.parametrize("path", LISTS + OTHER_READS)
def test_no_access_refuses_reads(client_at: Callable[[str], TestClient], path: str) -> None:
    response = client_at("none").get(path)
    assert response.status_code == 403
    assert _code(response) == "SUBSCRIPTION_INACTIVE"


@pytest.mark.parametrize("path", TEMPLATES)
def test_no_access_still_reads_the_template_catalog(
    client_at: Callable[[str], TestClient], path: str
) -> None:
    assert client_at("none").get(path).status_code == 200
