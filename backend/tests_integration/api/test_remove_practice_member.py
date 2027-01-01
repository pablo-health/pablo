# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Removing a clinician from the practice, on the real stack under row-level security.

One practice: its owner, an admin, colleagues C and D, and E, who is neither
owner nor admin. Each test adds a fresh leaver who is primary for three
clients and co-treats one of C's, each joined by invitation as a real member is.

What each test would catch: a client left with no primary or handed to the
wrong colleague; a leaver grant left in force; the leaver still resolving to
the practice; a refused removal that wrote anything; the membership hook
missed, called twice or called on a refusal; anyone but the owner or an admin
removing, an admin removing an admin, the owner removable; the leaver's
supervisor still reading the clients handed over; and names in audit.
Every test runs twice: with the owner's address on the practice, and blank, as
the default practice of a self-hosted deployment has it.

Run: ``make test-integration``.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, date, datetime, time, timedelta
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

    def test_the_leavers_supervisor_loses_the_clients_handed_over(
        self,
        api: TestClient,
        acting: dict[str, str],
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
    ) -> None:
        b = leavers["clinician"]
        acting["id"] = _OWNER
        paired = api.post(
            "/api/practice/supervision",
            json={
                "supervisor_user_id": _D,
                "supervisee_user_id": b.id,
                "starts_on": (date.today() - timedelta(days=1)).isoformat(),
            },
        )
        assert paired.status_code == 201, paired.text
        assert _opens(api, acting, _D, b.clients[0])
        removed = _remove(api, acting, _OWNER, b.id, {"default_receiver_id": _C})
        assert removed.status_code == 200, removed.text
        assert not _opens(api, acting, _D, b.clients[0])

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

    def test_a_chart_made_for_the_leaver_after_the_plan_refuses_and_changes_nothing(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
        hook_calls: list[tuple[str, str, str]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.services import clinician_removal

        practice_id, schema = practice
        b = leavers["clinician"]
        link = _booking_link(engine, practice_id, b.id)
        planned = clinician_removal.hand_over

        def _then_a_new_chart(*args: object, **kwargs: object) -> dict[str, str]:
            plan = planned(*args, **kwargs)  # type: ignore[arg-type]
            _chart(engine, schema, b.id, "Wren")
            return plan

        monkeypatch.setattr(clinician_removal, "hand_over", _then_a_new_chart)
        refused = _remove(api, acting, _OWNER, b.id, {"default_receiver_id": _C})
        assert refused.status_code == 409, refused.text
        assert refused.json()["error"]["code"] == "CLIENTS_CHANGED"
        assert _grants_in_force(engine, schema, b.id) == 5
        assert _access_rows(engine, b) == (True, True, True)
        assert _link_active(engine, link)
        assert not _opens(api, acting, _C, b.clients[0])
        assert hook_calls == []

    def test_a_leaver_with_a_deleted_chart_is_still_removed(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
        hook_calls: list[tuple[str, str, str]],
    ) -> None:
        schema = practice[1]
        b = leavers["clinician"]
        x, y, z = b.clients
        with engine.begin() as conn:
            _scoped(conn, schema, b.id)
            conn.execute(
                text("UPDATE patients SET deleted_at = now() WHERE id = CAST(:p AS uuid)"),
                {"p": z},
            )
        removed = _remove(api, acting, _OWNER, b.id, {"default_receiver_id": _C})
        assert removed.status_code == 200, removed.text
        assert removed.json() == {"clients_handed_over": 2}
        assert _opens(api, acting, _C, x)
        assert _opens(api, acting, _C, y)
        assert _grants_in_force(engine, schema, b.id) == 0
        assert hook_calls == [(practice[0], b.id, "left")]


_NEXT_WEEK = datetime.now(UTC).date() + timedelta(days=7)


def _group(
    api: TestClient, acting: dict[str, str], leaders: list[str], members: list[str], name: str = ""
) -> str:
    """A weekly group the first of *leaders* sets up, with *members* in it."""
    acting["id"] = leaders[0]
    created = api.post(
        "/api/groups",
        json={
            "name": f"{name}Group {uuid.uuid4().hex[:6]}",
            "weekday": _NEXT_WEEK.weekday(),
            "start_time": "18:00",
            "leader_ids": leaders,
        },
    )
    assert created.status_code == 201, created.text
    gid = created.json()["id"]
    for pid in members:
        added = api.post(f"/api/groups/{gid}/members", json={"patient_id": pid})
        assert added.status_code == 200, added.text
    return gid


def _seen_by(api: TestClient, acting: dict[str, str], who: str, gid: str) -> dict:
    acting["id"] = who
    response = api.get(f"/api/groups/{gid}")
    assert response.status_code == 200, response.text
    return response.json()


def _roster(api: TestClient, acting: dict[str, str], who: str, gid: str) -> set[str]:
    return {m["patient_id"] for m in _seen_by(api, acting, who, gid)["roster"]}


def _book_around(engine: Engine, schema: str, user_id: str, day: date) -> None:
    """An appointment for *user_id* over all of *day*, in any time zone the group meets in."""
    pid = _chart(engine, schema, user_id, "Booked")
    start = datetime.combine(day, time(0), tzinfo=UTC) - timedelta(hours=14)
    with engine.begin() as conn:
        _scoped(conn, schema, user_id)
        conn.execute(
            text(
                "INSERT INTO appointments (id, user_id, patient_id, title, start_at, end_at, "
                "duration_minutes, status, session_type, is_exception, reminder_24h_sent, "
                "reminder_1h_sent, created_at) VALUES (gen_random_uuid(), CAST(:u AS uuid), "
                "CAST(:p AS uuid), 'Session', :s, :e, 50, 'confirmed', 'individual', false, "
                "false, false, now())"
            ),
            {"u": user_id, "p": pid, "s": start, "e": start + timedelta(hours=52)},
        )


def _role_of(engine: Engine, schema: str, reader: str, pid: str, user_id: str) -> str | None:
    with engine.begin() as conn:
        _scoped(conn, schema, reader)
        return conn.execute(
            text(
                "SELECT role FROM patient_clinicians WHERE patient_id = CAST(:p AS uuid)"
                " AND user_id = CAST(:u AS uuid) AND (expires_at IS NULL OR expires_at > now())"
            ),
            {"p": pid, "u": user_id},
        ).scalar_one_or_none()


class TestGroups:
    """A group the leaver leads alone gets a new leader with its access; a co-led one keeps its."""

    def test_a_group_led_alone_needs_a_new_leader_and_the_refusal_names_it(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
        hook_calls: list[tuple[str, str, str]],
    ) -> None:
        b = leavers["clinician"]
        gid = _group(api, acting, [b.id], b.clients)
        acting["id"] = _OWNER
        listed = api.get(f"/api/practice/members/{b.id}/clients")
        assert [g["group_id"] for g in listed.json()["groups"]] == [gid]

        refused = _remove(api, acting, _OWNER, b.id, {"default_receiver_id": _C})
        assert refused.status_code == 400, refused.text
        error = refused.json()["error"]
        assert error["code"] == "GROUP_WITHOUT_LEADER"
        name = listed.json()["groups"][0]["name"]
        assert name in error["message"]
        assert error["details"]["groups"] == [{"group_id": gid, "name": name}]
        assert _grants_in_force(engine, practice[1], b.id) == 4
        assert _access_rows(engine, b) == (True, True, True)
        assert hook_calls == []

    def test_the_new_leader_sees_the_whole_roster(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
    ) -> None:
        schema = practice[1]
        b = leavers["clinician"]
        x, y, z = b.clients
        members = [x, y, z, b.co_treated]
        gid = _group(api, acting, [b.id], members)
        co_led = _group(api, acting, [b.id, _D], [x])
        removed = _remove(
            api,
            acting,
            _OWNER,
            b.id,
            {"default_receiver_id": _D, "overrides": {z: _E}, "group_leaders": {gid: _C}},
        )
        assert removed.status_code == 200, removed.text
        assert _roster(api, acting, _D, co_led) == {x}

        seen = _seen_by(api, acting, _C, gid)
        assert {m["patient_id"] for m in seen["roster"]} == set(members)
        assert [(leader["user_id"], leader["role"]) for leader in seen["leaders"]] == [(_C, "lead")]
        # C was already primary on the co-treated client: the group gives no lesser grant.
        assert _role_of(engine, schema, _C, b.co_treated, _C) == "primary"
        assert _role_of(engine, schema, _C, x, _C) == "co_treating"
        assert _role_of(engine, schema, _D, x, _D) == "primary"
        assert _grants_in_force(engine, schema, b.id) == 0

    def test_the_new_leader_who_also_takes_the_client_is_its_primary(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
    ) -> None:
        b = leavers["clinician"]
        gid = _group(api, acting, [b.id], b.clients)
        removed = _remove(
            api, acting, _OWNER, b.id, {"default_receiver_id": _D, "group_leaders": {gid: _D}}
        )
        assert removed.status_code == 200, removed.text
        assert _roster(api, acting, _D, gid) == set(b.clients)
        for pid in b.clients:
            assert _role_of(engine, practice[1], _D, pid, _D) == "primary"

    def test_a_co_led_group_keeps_its_roster_and_loses_the_leaver(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
    ) -> None:
        b = leavers["clinician"]
        x, y, _z = b.clients
        gid = _group(api, acting, [b.id, _D], [x, y])
        acting["id"] = _OWNER
        listed = api.get(f"/api/practice/members/{b.id}/clients")
        assert listed.json()["groups"] == []

        removed = _remove(api, acting, _OWNER, b.id, {"default_receiver_id": _C})
        assert removed.status_code == 200, removed.text
        seen = _seen_by(api, acting, _D, gid)
        assert {m["patient_id"] for m in seen["roster"]} == {x, y}
        assert [(leader["user_id"], leader["role"]) for leader in seen["leaders"]] == [(_D, "lead")]

    def test_a_leader_already_gone_from_the_practice_counts_for_nobody(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
    ) -> None:
        b = leavers["clinician"]
        x, y, _z = b.clients
        alone = _group(api, acting, [b.id], [x])
        co_led = _group(api, acting, [b.id, _D], [y])
        gone = str(uuid.uuid4())
        with engine.begin() as conn:
            _scoped(conn, practice[1], _OWNER)
            for gid in (alone, co_led):
                conn.execute(
                    text(
                        "INSERT INTO group_leaders (group_id, user_id, role)"
                        " VALUES (CAST(:g AS uuid), CAST(:u AS uuid), 'co_lead')"
                    ),
                    {"g": gid, "u": gone},
                )
        acting["id"] = _OWNER
        listed = api.get(f"/api/practice/members/{b.id}/clients")
        assert [g["group_id"] for g in listed.json()["groups"]] == [alone]

        removed = _remove(
            api, acting, _OWNER, b.id, {"default_receiver_id": _D, "group_leaders": {alone: _C}}
        )
        assert removed.status_code == 200, removed.text
        seen = _seen_by(api, acting, _C, alone)
        assert {m["patient_id"] for m in seen["roster"]} == {x}
        assert [(leader["user_id"], leader["role"]) for leader in seen["leaders"]] == [(_C, "lead")]
        seen = _seen_by(api, acting, _D, co_led)
        assert {m["patient_id"] for m in seen["roster"]} == {y}
        assert [(leader["user_id"], leader["role"]) for leader in seen["leaders"]] == [(_D, "lead")]

    def test_a_leader_for_a_group_they_do_not_lead_alone_is_refused(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
        hook_calls: list[tuple[str, str, str]],
    ) -> None:
        b = leavers["clinician"]
        alone = _group(api, acting, [b.id], b.clients[:1])
        co_led = _group(api, acting, [b.id, _D], b.clients[1:2])
        for group_leaders, code in (
            ({alone: _C, co_led: _C}, "NOT_THEIR_GROUP"),
            ({alone: _C, str(uuid.uuid4()): _C}, "NOT_THEIR_GROUP"),
            ({alone: b.id}, "NOT_A_CLINICIAN"),
            ({alone: str(uuid.uuid4())}, "NOT_A_CLINICIAN"),
        ):
            refused = _remove(
                api,
                acting,
                _OWNER,
                b.id,
                {"default_receiver_id": _C, "group_leaders": group_leaders},
            )
            assert refused.status_code == 422, refused.text
            assert refused.json()["error"]["code"] == code
        assert _grants_in_force(engine, practice[1], b.id) == 4
        assert hook_calls == []

    def test_an_ended_group_needs_no_new_leader_and_keeps_its_record(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
    ) -> None:
        b = leavers["clinician"]
        gid = _group(api, acting, [b.id], b.clients[:1])
        assert api.post(f"/api/groups/{gid}/end").status_code == 200
        acting["id"] = _OWNER
        assert api.get(f"/api/practice/members/{b.id}/clients").json()["groups"] == []
        removed = _remove(api, acting, _OWNER, b.id, {"default_receiver_id": _C})
        assert removed.status_code == 200, removed.text
        leaders = _seen_by(api, acting, _OWNER, gid)["leaders"]
        assert [leader["user_id"] for leader in leaders] == [b.id]

    def test_a_later_group_refused_undoes_the_earlier_handover(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
        hook_calls: list[tuple[str, str, str]],
    ) -> None:
        schema = practice[1]
        b = leavers["clinician"]
        x, y, _z = b.clients
        first = _group(api, acting, [b.id], [x], name="A ")
        second = _group(api, acting, [b.id], [y], name="B ")
        _book_around(engine, schema, _D, _NEXT_WEEK + timedelta(days=14))
        refused = _remove(
            api,
            acting,
            _OWNER,
            b.id,
            {"default_receiver_id": _C, "group_leaders": {first: _E, second: _D}},
        )
        assert refused.status_code == 409, refused.text
        assert refused.json()["error"]["code"] == "LEADER_BOOKED"
        assert _role_of(engine, schema, _E, x, _E) is None
        assert _grants_in_force(engine, schema, b.id) == 4
        for gid in (first, second):
            leaders = _seen_by(api, acting, b.id, gid)["leaders"]
            assert [leader["user_id"] for leader in leaders] == [b.id]
        assert hook_calls == []

    def test_the_new_leader_can_reach_who_left_with_notes_to_sign(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        leavers: dict[str, _Leaver],
    ) -> None:
        b = leavers["clinician"]
        x, y, _z = b.clients
        gid = _group(api, acting, [b.id], [x, y])
        start = datetime.combine(_NEXT_WEEK, time(0), tzinfo=UTC) - timedelta(days=1)
        listed = api.get(
            "/api/groups/sessions",
            params={"start": start.isoformat(), "end": (start + timedelta(days=3)).isoformat()},
        ).json()["sessions"]
        (meeting,) = [s["id"] for s in listed if s["group_id"] == gid]
        path = f"/api/groups/{gid}/sessions/{meeting}"
        assert api.post(f"{path}/start").status_code == 200
        assert api.post(f"{path}/everyone-here").status_code == 200
        assert api.post(f"{path}/end").status_code == 200
        left = api.delete(f"/api/groups/{gid}/members/{y}")
        assert left.status_code == 200, left.text

        removed = _remove(
            api, acting, _OWNER, b.id, {"default_receiver_id": _D, "group_leaders": {gid: _C}}
        )
        assert removed.status_code == 200, removed.text
        seen = _seen_by(api, acting, _C, gid)
        assert [m["patient_id"] for m in seen["notes_to_sign"]] == [y]
        assert _role_of(engine, practice[1], _C, y, _C) == "co_treating"
