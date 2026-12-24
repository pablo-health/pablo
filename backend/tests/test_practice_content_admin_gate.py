# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who may change the practice's own content.

Note types, intake forms, intake documents, blank forms and licence
attestations are shared by every clinician in the practice, so creating,
editing, publishing or retiring one is for the owner or an admin the owner
named. Any other clinician gets 403 ``NOT_PRACTICE_ADMIN`` and the route never
reaches its store. Reading, and the routes that save nothing, stay open.

The owner-or-admin check runs for real against a stood-in practice row. Each
route's store is replaced by a marker that answers 418, so "got past the
gate" is visible without seeding; what each write does is covered in the
route's own suite, which signs in as the owner.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from app.api_errors import register_exception_handlers
from app.auth.service import get_current_user, require_baa_acceptance
from app.repositories import get_practice_note_type_repository
from app.routes import (
    instrument_licenses,
    intake_blank_forms,
    intake_documents,
    intake_packets,
    note_type_derive,
    note_types,
)
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from tests.user_fakes import clinician

if TYPE_CHECKING:
    from app.repositories.practice_admin import InMemoryPracticeAdminRepository

PRACTICE_ID = "practice-1"
TENANT = "practice_abc123"
OWNER = clinician("11111111-1111-1111-1111-111111111111", "owner@example.com")
COLLEAGUE = clinician("22222222-2222-2222-2222-222222222222", "colleague@example.com")

ROUTERS = (
    note_types.router,
    note_type_derive.router,
    intake_packets.router,
    intake_documents.router,
    intake_documents.starter_router,
    intake_blank_forms.router,
    instrument_licenses.router,
)
STORES = (
    note_types.get_registry,
    get_practice_note_type_repository,
    intake_packets.get_intake_packet_service,
    intake_documents.get_intake_document_service,
    intake_blank_forms.get_intake_blank_form_service,
    instrument_licenses.get_instrument_license_service,
)

GATED = [
    ("PUT", "/api/note-types/custom/{slug}"),
    ("DELETE", "/api/note-types/custom/{slug}"),
    ("POST", "/api/intake/templates"),
    ("PATCH", "/api/intake/templates/{template_id}"),
    ("POST", "/api/intake/templates/{template_id}/versions"),
    ("PUT", "/api/intake/templates/{template_id}/versions/{version_id}/items"),
    ("POST", "/api/intake/templates/{template_id}/versions/{version_id}/publish"),
    ("POST", "/api/intake/documents"),
    ("PUT", "/api/intake/documents/{document_id}"),
    ("POST", "/api/intake/documents/{document_id}/publish"),
    ("POST", "/api/intake/documents/{document_id}/new-version"),
    ("POST", "/api/intake/starters/{starter_key}"),
    ("POST", "/api/intake/blank-forms/init"),
    ("POST", "/api/intake/blank-forms/{form_id}/finalize"),
    ("DELETE", "/api/intake/blank-forms/{form_id}"),
    ("POST", "/api/intake/instruments/{instrument_code}/attestation"),
    ("DELETE", "/api/intake/instruments/{instrument_code}/attestation"),
]
#: Writes by method that save nothing: a proposal, a preview, a resolved spec.
SAVES_NOTHING = [
    ("POST", "/api/note-types/resolve"),
    ("POST", "/api/note-types/preview"),
    ("POST", "/api/note-types/derive"),
]


def _routes() -> list[tuple[str, str]]:
    found = []
    for router in ROUTERS:
        for route in router.routes:
            assert isinstance(route, APIRoute)
            found += [(method, route.path) for method in route.methods or ()]
    return found


READS = sorted((m, p) for m, p in _routes() if m == "GET")


class _ReachedTheStoreError(Exception):
    pass


def _url(path: str) -> str:
    return re.sub(r"\{[a-z_]+\}", "x1", path)


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    acting = {"user": OWNER}
    practice = SimpleNamespace(
        id=PRACTICE_ID, owner_email=OWNER.email, owner_user_id=None, schema_name=TENANT
    )
    reached: list[str] = []

    application = FastAPI()
    register_exception_handlers(application)
    for router in ROUTERS:
        application.include_router(router)

    def store(request: Request) -> None:
        reached.append(request.url.path)
        raise _ReachedTheStoreError

    @application.exception_handler(_ReachedTheStoreError)
    def _reached(_request: Request, _exc: _ReachedTheStoreError) -> JSONResponse:
        return JSONResponse({"reached": True}, status_code=418)

    overrides = application.dependency_overrides
    overrides[get_current_user] = lambda: acting["user"]
    overrides[require_baa_acceptance] = lambda: acting["user"]
    for dependency in STORES:
        overrides[dependency] = store

    platform_session = MagicMock()
    platform_session.get.return_value = practice
    monkeypatch.setattr("app.auth.service._resolve_practice", lambda *_a: (PRACTICE_ID, TENANT))
    monkeypatch.setattr("app.db.get_db_session", lambda: platform_session)
    return {
        "client": TestClient(application),
        "acting": acting,
        "practice": practice,
        "reached": reached,
    }


def _send(harness: dict[str, Any], method: str, path: str) -> Any:
    return harness["client"].request(method, _url(path), json={})


def test_every_write_on_these_routers_is_gated_or_saves_nothing() -> None:
    """A write route added later has to choose: gated, or listed as saving nothing."""
    writes = sorted((m, p) for m, p in _routes() if m != "GET")
    assert writes == sorted(GATED + SAVES_NOTHING)


@pytest.mark.parametrize(("method", "path"), GATED)
def test_a_colleague_who_is_not_an_admin_is_refused_before_the_store(
    harness: dict[str, Any], method: str, path: str
) -> None:
    harness["acting"]["user"] = COLLEAGUE

    resp = _send(harness, method, path)

    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "NOT_PRACTICE_ADMIN"
    assert harness["reached"] == []


@pytest.mark.parametrize(("method", "path"), GATED)
def test_the_owner_gets_through(harness: dict[str, Any], method: str, path: str) -> None:
    assert _send(harness, method, path).status_code == 418


@pytest.mark.parametrize(("method", "path"), GATED)
def test_an_admin_the_owner_named_gets_through(
    harness: dict[str, Any],
    practice_admins: InMemoryPracticeAdminRepository,
    method: str,
    path: str,
) -> None:
    practice_admins.grant(COLLEAGUE.id, OWNER.id, datetime(2026, 1, 2, tzinfo=UTC))
    harness["acting"]["user"] = COLLEAGUE

    assert _send(harness, method, path).status_code == 418


@pytest.mark.parametrize(("method", "path"), GATED)
@pytest.mark.parametrize("blank", ["", "   "], ids=["empty", "whitespace"])
def test_a_blank_owner_email_lets_only_the_recorded_owner_through(
    harness: dict[str, Any], method: str, path: str, blank: str
) -> None:
    """A self-hosted install's own practice has a blank owner_email, which names nobody."""
    harness["practice"].owner_email = blank
    harness["acting"]["user"] = COLLEAGUE

    assert _send(harness, method, path).status_code == 403

    harness["practice"].owner_user_id = COLLEAGUE.id
    assert _send(harness, method, path).status_code == 418


def test_an_admin_whose_role_is_revoked_is_refused_on_the_next_write(
    harness: dict[str, Any], practice_admins: InMemoryPracticeAdminRepository
) -> None:
    practice_admins.grant(COLLEAGUE.id, OWNER.id, datetime(2026, 1, 2, tzinfo=UTC))
    harness["acting"]["user"] = COLLEAGUE
    assert _send(harness, "POST", "/api/intake/documents").status_code == 418

    practice_admins.revoke(COLLEAGUE.id)

    assert _send(harness, "POST", "/api/intake/documents").status_code == 403


@pytest.mark.parametrize(("method", "path"), READS + SAVES_NOTHING)
def test_a_colleague_can_still_read_and_draft_without_saving(
    harness: dict[str, Any], method: str, path: str
) -> None:
    harness["acting"]["user"] = COLLEAGUE

    resp = _send(harness, method, path)

    assert resp.status_code != 403, resp.text
