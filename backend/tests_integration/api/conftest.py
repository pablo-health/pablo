# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Fixtures shared by the API route tests."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient


@pytest.fixture
def api(fastapi_app: FastAPI, acting: dict[str, str]) -> TestClient:
    """A client on the real app, signed in as the module's ``acting`` fixture says."""
    from fastapi.testclient import TestClient

    return TestClient(fastapi_app)


def acting_as(
    fastapi_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    schema: str,
    clinicians: dict[str, tuple[str, str]],
    first: str,
) -> Iterator[dict[str, str]]:
    """Yield ``{"id": user}``; every request runs as whoever ``["id"]`` names then.

    *clinicians* maps a user id to its (email, name).
    """
    from app.auth.providers import VerifiedIdentity
    from app.auth.service import (
        TenantContext,
        get_current_user,
        get_current_user_id,
        get_tenant_context,
        require_baa_acceptance,
    )
    from app.db import arm_current_user_id, get_db_session
    from app.models import User

    who = {"id": first}

    def _armed() -> str:
        arm_current_user_id(get_db_session(), who["id"])
        return who["id"]

    def _user() -> User:
        email, name = clinicians[_armed()]
        return User(
            id=who["id"],
            email=email,
            name=name,
            created_at=datetime(2024, 1, 1, tzinfo=UTC),
            baa_accepted_at=datetime(2024, 1, 1, tzinfo=UTC),
            baa_version="2024-01-01",
        )

    def _stash_identity(request: Request) -> None:
        request.state.verified_identity = VerifiedIdentity(
            provider="test",
            subject_id=who["id"],
            email=clinicians[who["id"]][0],
            email_verified=True,
            mfa_satisfied=True,
            claims={},
        )

    def _tenant_context() -> TenantContext:
        return TenantContext(user_id=_armed(), practice_id="test-tenant", practice_schema=schema)

    monkeypatch.setattr("app.db.middleware._verify_and_stash_clinician_identity", _stash_identity)
    fastapi_app.dependency_overrides[get_current_user_id] = lambda: who["id"]
    fastapi_app.dependency_overrides[get_current_user] = _user
    fastapi_app.dependency_overrides[require_baa_acceptance] = _user
    fastapi_app.dependency_overrides[get_tenant_context] = _tenant_context
    try:
        yield who
    finally:
        fastapi_app.dependency_overrides.clear()


@pytest.fixture
def acting(
    fastapi_app: FastAPI,
    tenant_schema: str,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Iterator[dict[str, str]]:
    """Signed in as the module's ``_OWNER`` first, switchable among its ``_CLINICIANS``.

    A module that defines its own ``acting`` overrides this one.
    """
    module = request.module
    yield from acting_as(fastapi_app, monkeypatch, tenant_schema, module._CLINICIANS, module._OWNER)
