# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Sign the real route stack in as one of a practice's clinicians, switchable per call."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

    import pytest
    from fastapi import FastAPI, Request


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
