# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Removing a clinician from the practice, on the real stack under row-level security.

One practice: its owner, an admin, colleagues C and D, and E, who is neither
owner nor admin. Each test adds a fresh leaver who is primary for three
clients and co-treats one of C's, each joined by invitation as a real member is.

What each test would catch: a client left with no primary or handed to the
wrong colleague; a leaver grant left in force; the leaver still resolving to
the practice; a refused removal that wrote anything; the membership hook
missed, called twice or called on a refusal; anyone but the owner or an admin
removing, an admin removing an admin, the owner removable; and names in audit.
Every test runs twice: with the owner's address on the practice, and blank, as
the default practice of a self-hosted deployment has it.

Run: ``make test-integration``.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from tests_integration.api.test_coverage import _scoped
from tests_integration.api.test_patient_clinicians_routes import _opens

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    from httpx import Response
    from sqlalchemy.engine import Engine
    from sqlalchemy.orm import Session

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

os.environ.setdefault("ENVIRONMENT", "development")

_OWNER = "3f2a9c10-7d4b-4e61-8a05-1b9c6d2e4f70"
_ADMIN = "8c1e5a72-0f3d-4b98-b6a4-2d7e9f1c3a58"
_C = "5b9d2f41-6e8a-4c07-9f13-7a2c4e8b0d69"
_D = "1e7c3b95-4a2f-4d86-8e50-9c6b1a3f7d24"
_E = "7a4f8e26-2c9b-4f31-a7d8-6e0b5c1d9f83"
_STAFF = {
    _OWNER: ("remove-owner@example.com", "Dana Owner"),
    _ADMIN: ("remove-admin@example.com", "Ari Admin"),
    _C: ("remove-c@example.com", "Casey Cho"),
    _D: ("remove-d@example.com", "Devon Diaz"),
    _E: ("remove-e@example.com", "Emery Ellis"),
}
_PEOPLE = dict(_STAFF)
_CLIENT_NAMES = ("Xan", "Yara", "Zeke", "Quill")
_IN_FORCE = (
    "SELECT count(*) FROM patient_clinicians WHERE user_id = CAST(:u AS uuid) "
    "AND (expires_at IS NULL OR expires_at > now())"
)


def _member_rows(practice_id: str, user_id: str, email: str, now: datetime) -> list:
    from app.db.platform_models import (
        EmailTenantMappingRow,
        PlatformAllowedEmailRow,
        PracticeMemberRow,
    )

    return [
        EmailTenantMappingRow(
            email=email, tenant_id=practice_id, practice_id=practice_id, created_at=now
        ),
        PlatformAllowedEmailRow(
            email=email, practice_id=practice_id, added_by=_OWNER, added_at=now
        ),
        PracticeMemberRow(
            user_id=user_id,
            practice_id=practice_id,
            joined_at=now,
            joined_via="invite",
            claimed_email=email,
        ),
    ]


def _delete_member(session: Session, user_id: str, email: str) -> None:
    from app.db.platform_models import (
        BookingLinkRow,
        EmailTenantMappingRow,
        PlatformAllowedEmailRow,
        PlatformUserRow,
        PracticeMemberRow,
    )

    session.query(BookingLinkRow).filter_by(user_id=user_id).delete()
    session.query(PracticeMemberRow).filter_by(user_id=user_id).delete()
    session.query(EmailTenantMappingRow).filter_by(email=email).delete()
    session.query(PlatformAllowedEmailRow).filter_by(email=email).delete()
    session.query(PlatformUserRow).filter_by(id=user_id).delete()


@pytest.fixture(
    scope="module",
    params=[_STAFF[_OWNER][0], ""],
    ids=["owner_email", "blank_owner_email"],
)
def practice(engine: Engine, request: pytest.FixtureRequest) -> Iterator[tuple[str, str]]:
    """``(practice_id, schema)`` with the owner, an admin, C, D and E."""
    from app.db.platform_models import PlatformUserRow, PracticeRow
    from app.db.provisioning import create_practice_schema
    from sqlalchemy.orm import Session as OrmSession

    practice_id = str(uuid.uuid4())
    schema = f"practice_{practice_id.replace('-', '_')}"
    now = datetime.now(UTC)
    create_practice_schema(engine, schema)
    with OrmSession(engine) as session:
        session.add(
            PracticeRow(
                id=practice_id,
                name="Removals",
                schema_name=schema,
                owner_email=request.param,
                owner_user_id=_OWNER,
                created_at=now,
            )
        )
        session.flush()
        for user_id, (email, name) in _STAFF.items():
            session.add(PlatformUserRow(id=user_id, email=email, name=name, created_at=now))
            session.flush()
            session.add_all(_member_rows(practice_id, user_id, email, now))
        session.commit()
    with engine.begin() as conn:
        conn.execute(
            text(
                f"INSERT INTO {schema}.practice_admins (user_id, granted_by, granted_at)"  # noqa: S608 — schema name, not user input
                " VALUES (CAST(:u AS uuid), CAST(:o AS uuid), now())"
            ),
            {"u": _ADMIN, "o": _OWNER},
        )
    yield practice_id, schema
    with OrmSession(engine) as session:
        for user_id, (email, _name) in _STAFF.items():
            _delete_member(session, user_id, email)
        session.query(PracticeRow).filter_by(id=practice_id).delete()
        session.commit()
    with engine.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        conn.commit()


def _chart(
    engine: Engine, schema: str, primary: str, first_name: str, status: str = "active"
) -> str:
    pid = str(uuid.uuid4())
    with engine.begin() as conn:
        _scoped(conn, schema, primary)
        conn.execute(
            text(
                "INSERT INTO patients (id, first_name, last_name, first_name_lower, "
                "last_name_lower, status, session_count, created_at, updated_at) "
                "VALUES (CAST(:pid AS uuid), :f, 'Client', lower(:f), 'client', :s, 0, "
                "now(), now())"
            ),
            {"pid": pid, "f": first_name, "s": status},
        )
        conn.execute(
            text(
                "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role) "
                "VALUES (CAST(:pid AS uuid), :u, :u, 'primary')"
            ),
            {"pid": pid, "u": primary},
        )
    return pid


def _co_treat(engine: Engine, schema: str, user_id: str, pid: str) -> None:
    with engine.begin() as conn:
        _scoped(conn, schema, user_id)
        conn.execute(
            text(
                "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role) "
                "VALUES (CAST(:pid AS uuid), :u, :u, 'co_treating')"
            ),
            {"pid": pid, "u": user_id},
        )


class _Leaver:
    def __init__(self, user_id: str, email: str, clients: list[str], co_treated: str) -> None:
        self.id = user_id
        self.email = email
        self.clients = clients
        self.co_treated = co_treated


def _make_leaver(engine: Engine, practice: tuple[str, str], *, admin: bool) -> _Leaver:
    from app.db.platform_models import PlatformUserRow
    from sqlalchemy.orm import Session as OrmSession

    practice_id, schema = practice
    user_id = str(uuid.uuid4())
    email = f"leaver-{user_id[:8]}@example.com"
    now = datetime.now(UTC)
    with OrmSession(engine) as session:
        session.add(PlatformUserRow(id=user_id, email=email, name="Blair Bose", created_at=now))
        session.flush()
        session.add_all(_member_rows(practice_id, user_id, email, now))
        session.commit()
    _PEOPLE[user_id] = (email, "Blair Bose")
    if admin:
        with engine.begin() as conn:
            conn.execute(
                text(
                    f"INSERT INTO {schema}.practice_admins (user_id, granted_by, granted_at)"  # noqa: S608 — schema name, not user input
                    " VALUES (CAST(:u AS uuid), CAST(:o AS uuid), now())"
                ),
                {"u": user_id, "o": _OWNER},
            )
    clients = [_chart(engine, schema, user_id, name) for name in _CLIENT_NAMES[:3]]
    co_treated = _chart(engine, schema, _C, _CLIENT_NAMES[3])
    _co_treat(engine, schema, user_id, co_treated)
    return _Leaver(user_id, email, clients, co_treated)


@pytest.fixture
def leavers(engine: Engine, practice: tuple[str, str]) -> Iterator[dict[str, _Leaver]]:
    """A clinician to remove, and an admin to remove, each with clients of their own."""
    from sqlalchemy.orm import Session as OrmSession

    made = {
        "clinician": _make_leaver(engine, practice, admin=False),
        "admin": _make_leaver(engine, practice, admin=True),
    }
    yield made
    with OrmSession(engine) as session:
        for leaver in made.values():
            _delete_member(session, leaver.id, leaver.email)
        session.commit()


@pytest.fixture
def hook_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    from app.db import practice_members

    calls: list[tuple[str, str, str]] = []
    monkeypatch.setattr(practice_members, "_membership_hooks", [])
    practice_members.register_membership_hook(lambda p, u, c: calls.append((p, u, c)))
    return calls


@pytest.fixture
def acting(
    fastapi_app: FastAPI, practice: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> Iterator[dict[str, str]]:
    """The real route stack, signed in as whoever ``acting["id"]`` names."""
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

    who = {"id": _OWNER}

    def _user() -> User:
        arm_current_user_id(get_db_session(), who["id"])
        email, name = _PEOPLE[who["id"]]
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
            email=_PEOPLE[who["id"]][0],
            email_verified=True,
            mfa_satisfied=True,
            claims={},
        )

    monkeypatch.setattr("app.db.middleware._verify_and_stash_clinician_identity", _stash_identity)
    fastapi_app.dependency_overrides[get_current_user_id] = lambda: who["id"]
    fastapi_app.dependency_overrides[get_current_user] = _user
    fastapi_app.dependency_overrides[require_baa_acceptance] = _user
    fastapi_app.dependency_overrides[get_tenant_context] = lambda: TenantContext(
        user_id=_user().id, practice_id=practice[0], practice_schema=practice[1]
    )
    try:
        yield who
    finally:
        fastapi_app.dependency_overrides.clear()


def _grants_in_force(engine: Engine, schema: str, user_id: str) -> int:
    with engine.begin() as conn:
        _scoped(conn, schema, user_id)
        return conn.execute(text(_IN_FORCE), {"u": user_id}).scalar_one()


def _access_rows(engine: Engine, leaver: _Leaver) -> tuple[bool, bool, bool]:
    """Whether the leaver's mapping, address grant and membership exist."""
    with engine.begin() as conn:
        return tuple(  # type: ignore[return-value]
            conn.execute(text(sql), {"e": leaver.email, "u": leaver.id}).scalar_one() > 0
            for sql in (
                "SELECT count(*) FROM platform.email_tenant_mappings WHERE email = :e",
                "SELECT count(*) FROM platform.allowed_emails WHERE email = :e",
                "SELECT count(*) FROM platform.practice_members WHERE user_id = CAST(:u AS uuid)",
            )
        )


def _booking_link(engine: Engine, practice_id: str, user_id: str) -> str:
    from app.db.platform_models import BookingLinkRow
    from sqlalchemy.orm import Session as OrmSession

    link_id, now = str(uuid.uuid4()), datetime.now(UTC)
    with OrmSession(engine) as session:
        session.add(
            BookingLinkRow(
                id=link_id,
                slug=f"leaver-{link_id[:8]}",
                user_id=user_id,
                practice_id=practice_id,
                host_name="Blair Bose",
                title="Intro call",
                appointment_type_id=str(uuid.uuid4()),
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()
    return link_id


def _link_active(engine: Engine, link_id: str) -> bool:
    with engine.begin() as conn:
        return conn.execute(
            text("SELECT is_active FROM platform.booking_links WHERE id = CAST(:i AS uuid)"),
            {"i": link_id},
        ).scalar_one()


def _primary_of(engine: Engine, schema: str, reader: str, pid: str) -> str:
    with engine.begin() as conn:
        _scoped(conn, schema, reader)
        return str(
            conn.execute(
                text(
                    "SELECT user_id FROM patient_clinicians WHERE patient_id = CAST(:p AS uuid)"
                    " AND role = 'primary' AND (expires_at IS NULL OR expires_at > now())"
                ),
                {"p": pid},
            ).scalar_one()
        )


def _remove(api: TestClient, acting: dict[str, str], who: str, leaver: str, body: dict) -> Response:
    acting["id"] = who
    return api.post(f"/api/practice/members/{leaver}/remove", json=body)


class TestRemove:
    def test_owner_hands_clients_over_and_the_leaver_is_cut_off(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
        hook_calls: list[tuple[str, str, str]],
    ) -> None:
        from app.auth.service import _resolve_practice

        practice_id, schema = practice
        b = leavers["clinician"]
        link = _booking_link(engine, practice_id, b.id)
        acting["id"] = _OWNER
        listed = api.get(f"/api/practice/members/{b.id}/clients")
        assert listed.status_code == 200, listed.text
        assert {c["patient_id"] for c in listed.json()["clients"]} == set(b.clients)
        offered = {r["user_id"] for r in listed.json()["receivers"]}
        assert b.id not in offered
        assert {_OWNER, _C, _D} <= offered

        x, y, z = b.clients
        removed = _remove(
            api, acting, _OWNER, b.id, {"default_receiver_id": _C, "overrides": {z: _D}}
        )
        assert removed.status_code == 200, removed.text
        assert removed.json() == {"clients_handed_over": 3}

        assert _opens(api, acting, _C, x)
        assert _opens(api, acting, _C, y)
        assert _opens(api, acting, _D, z)
        assert not _opens(api, acting, _C, z)
        assert _grants_in_force(engine, schema, b.id) == 0
        assert _access_rows(engine, b) == (False, False, False)
        assert _resolve_practice(b.id, b.email) is None
        assert hook_calls == [(practice_id, b.id, "left")]
        assert not _link_active(engine, link)

        # The co-treated client keeps C as primary.
        assert _opens(api, acting, _C, b.co_treated)

        with engine.begin() as conn:
            _scoped(conn, schema, _OWNER)
            rows = conn.execute(
                text(
                    "SELECT action, patient_id, changes FROM audit_logs "
                    "WHERE action IN ('practice_member_removed', 'patient_transferred', "
                    "'practice_member_clients_viewed') AND user_id = :o "
                    "AND (changes->>'user_id' = :b OR changes->>'from_user_id' = :b)"
                ),
                {"o": _OWNER, "b": b.id},
            ).all()
        actions = sorted(row[0] for row in rows)
        assert actions == [
            "patient_transferred",
            "patient_transferred",
            "patient_transferred",
            "practice_member_clients_viewed",
            "practice_member_removed",
        ]
        flat = repr(rows)
        for name in (*_CLIENT_NAMES, "Blair", "Bose"):
            assert name not in flat

    def test_a_client_without_a_receiver_refuses_and_changes_nothing(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
        hook_calls: list[tuple[str, str, str]],
    ) -> None:
        _practice_id, schema = practice
        b = leavers["clinician"]
        x, y, _z = b.clients
        refused = _remove(api, acting, _OWNER, b.id, {"overrides": {x: _C, y: _D}})
        assert refused.status_code == 400, refused.text
        assert refused.json()["error"]["code"] == "CLIENT_WITHOUT_RECEIVER"
        assert _grants_in_force(engine, schema, b.id) == 4
        assert _access_rows(engine, b) == (True, True, True)
        assert not _opens(api, acting, _C, x)
        assert hook_calls == []

    def test_a_receiver_outside_the_practice_is_refused(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
        hook_calls: list[tuple[str, str, str]],
    ) -> None:
        b = leavers["clinician"]
        for receiver in (str(uuid.uuid4()), b.id):
            refused = _remove(api, acting, _OWNER, b.id, {"default_receiver_id": receiver})
            assert refused.status_code == 422, refused.text
        assert _grants_in_force(engine, practice[1], b.id) == 4
        assert hook_calls == []

    def test_a_client_who_is_not_the_leavers_is_refused_like_a_made_up_one(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
        hook_calls: list[tuple[str, str, str]],
    ) -> None:
        b = leavers["clinician"]
        # C's own client, and the other leaver's: neither is b's to hand over.
        for foreign in (b.co_treated, leavers["admin"].clients[0], str(uuid.uuid4())):
            refused = _remove(
                api, acting, _OWNER, b.id, {"default_receiver_id": _D, "overrides": {foreign: _D}}
            )
            assert refused.status_code == 422, refused.text
            assert refused.json()["error"]["code"] == "NOT_THEIR_CLIENT"
        assert not _opens(api, acting, _D, b.co_treated)
        assert not _opens(api, acting, _D, leavers["admin"].clients[0])
        assert _grants_in_force(engine, practice[1], b.id) == 4
        assert hook_calls == []


class TestPendingCharts:
    """A chart still being created is not in the dialog, and never blocks the removal."""

    def test_a_leaver_whose_only_chart_is_pending_is_removed_from_the_dialog(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
    ) -> None:
        from app.db.platform_models import PlatformUserRow
        from sqlalchemy.orm import Session as OrmSession

        practice_id, schema = practice
        user_id = str(uuid.uuid4())
        email = f"pending-{user_id[:8]}@example.com"
        now = datetime.now(UTC)
        with OrmSession(engine) as session:
            session.add(PlatformUserRow(id=user_id, email=email, name="Pat Pend", created_at=now))
            session.flush()
            session.add_all(_member_rows(practice_id, user_id, email, now))
            session.commit()
        _PEOPLE[user_id] = (email, "Pat Pend")
        leavers["pending"] = _Leaver(user_id, email, [], "")
        held = _chart(engine, schema, user_id, "Hold", status="pending")

        acting["id"] = _OWNER
        listed = api.get(f"/api/practice/members/{user_id}/clients")
        assert listed.json()["clients"] == []
        removed = _remove(
            api, acting, _OWNER, user_id, {"default_receiver_id": None, "overrides": {}}
        )
        assert removed.status_code == 200, removed.text
        assert _grants_in_force(engine, schema, user_id) == 0
        assert _primary_of(engine, schema, _OWNER, held) == _OWNER

    def test_overrides_only_hand_a_pending_chart_to_one_of_their_receivers(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
    ) -> None:
        b = leavers["clinician"]
        held = _chart(engine, practice[1], b.id, "Hold", status="pending")
        x, y, z = b.clients
        removed = _remove(api, acting, _OWNER, b.id, {"overrides": {x: _D, y: _D, z: _D}})
        assert removed.status_code == 200, removed.text
        assert removed.json() == {"clients_handed_over": 4}
        assert _primary_of(engine, practice[1], _D, held) == _D


class TestWhoMayRemove:
    def test_a_clinician_who_is_not_owner_or_admin_is_refused(
        self,
        api: TestClient,
        acting: dict[str, str],
        leavers: dict[str, _Leaver],
        hook_calls: list[tuple[str, str, str]],
    ) -> None:
        b = leavers["clinician"]
        acting["id"] = _E
        assert api.get(f"/api/practice/members/{b.id}/clients").status_code == 403
        assert _remove(api, acting, _E, b.id, {"default_receiver_id": _C}).status_code == 403
        assert hook_calls == []

    def test_an_admin_removes_a_clinician_but_not_an_admin(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
        hook_calls: list[tuple[str, str, str]],
    ) -> None:
        refused = _remove(api, acting, _ADMIN, leavers["admin"].id, {"default_receiver_id": _C})
        assert refused.status_code == 403, refused.text
        assert _access_rows(engine, leavers["admin"]) == (True, True, True)

        b = leavers["clinician"]
        removed = _remove(api, acting, _ADMIN, b.id, {"default_receiver_id": _C})
        assert removed.status_code == 200, removed.text
        assert _access_rows(engine, b) == (False, False, False)
        assert hook_calls == [(practice[0], b.id, "left")]

    def test_the_owner_removes_an_admin_and_the_admin_grant_goes(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
    ) -> None:
        a = leavers["admin"]
        removed = _remove(api, acting, _OWNER, a.id, {"default_receiver_id": _D})
        assert removed.status_code == 200, removed.text
        with engine.begin() as conn:
            left = conn.execute(
                text(
                    f"SELECT count(*) FROM {practice[1]}.practice_admins"  # noqa: S608 — schema name, not user input
                    " WHERE user_id = CAST(:u AS uuid)"
                ),
                {"u": a.id},
            ).scalar_one()
        assert left == 0

    def test_nobody_removes_the_owner(
        self,
        api: TestClient,
        acting: dict[str, str],
        leavers: dict[str, _Leaver],
        hook_calls: list[tuple[str, str, str]],
    ) -> None:
        for who in (_OWNER, _ADMIN):
            refused = _remove(api, acting, who, _OWNER, {"default_receiver_id": _C})
            assert refused.status_code == 400, refused.text
            assert refused.json()["error"]["code"] == "PRACTICE_OWNER"
        assert hook_calls == []
