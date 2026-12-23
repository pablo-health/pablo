# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Staff members and per-practice roles, through the real app under row-level security.

The practice of ``test_remove_practice_member`` (owner, an admin who holds no
grant on anybody's client, colleagues C, D and E), run as the app's
NOBYPASSRLS role, with the owner's address on the practice and blank. Each test
adds a fresh member with no clients.

What each test would catch: a role change by someone other than the owner or
an admin, or one audited twice or not at all; the owner given a role or made
staff; a member made staff while holding a client, or the kind change missing
the membership hook; staff counted as clinicians or left off the admin list;
a staff member recording, booking or holding a client; and a removed staff
member keeping a role, the staff row or admin.

Run: ``make test-integration``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text

from tests_integration.api import test_remove_practice_member as removal
from tests_integration.api.test_coverage import _scoped
from tests_integration.api.test_practice_invites import _code

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

pytestmark = removal.pytestmark

practice = removal.practice
acting = removal.acting
hook_calls = removal.hook_calls

_OWNER, _ADMIN, _E = removal._OWNER, removal._ADMIN, removal._E
_ROLES = "/api/practice/roles"


@pytest.fixture
def member(engine: Engine, practice: tuple[str, str]) -> Iterator[str]:
    """A clinician who just joined the practice, holding nothing."""
    from app.db.platform_models import PlatformUserRow
    from sqlalchemy.orm import Session as OrmSession

    practice_id, schema = practice
    user_id = str(uuid.uuid4())
    email = f"member-{user_id[:8]}@example.com"
    now = datetime.now(UTC)
    with OrmSession(engine) as session:
        session.add(PlatformUserRow(id=user_id, email=email, name="Sky Member", created_at=now))
        session.flush()
        session.add_all(removal._member_rows(practice_id, user_id, email, now))
        session.commit()
    removal._PEOPLE[user_id] = (email, "Sky Member")
    yield user_id
    with engine.begin() as conn:
        for table in ("practice_staff", "practice_member_roles", "practice_admins"):
            conn.execute(
                text(f"DELETE FROM {schema}.{table} WHERE user_id = CAST(:u AS uuid)"),  # noqa: S608 — fixed names
                {"u": user_id},
            )
    with OrmSession(engine) as session:
        removal._delete_member(session, user_id, email)
        session.commit()


@pytest.fixture
def outsider(engine: Engine) -> Iterator[str]:
    """An account on the platform that belongs to no practice."""
    from app.db.platform_models import PlatformUserRow
    from sqlalchemy.orm import Session as OrmSession

    user_id = str(uuid.uuid4())
    with OrmSession(engine) as session:
        email, now = f"outsider-{user_id[:8]}@example.com", datetime.now(UTC)
        session.add(PlatformUserRow(id=user_id, email=email, name="Out Sider", created_at=now))
        session.commit()
    yield user_id
    with OrmSession(engine) as session:
        session.query(PlatformUserRow).filter_by(id=user_id).delete()
        session.commit()


def _as(api: TestClient, acting: dict[str, str], who: str) -> TestClient:
    acting["id"] = who
    return api


def _listed(api: TestClient, acting: dict[str, str], user_id: str) -> dict[str, Any]:
    response = _as(api, acting, _E).get(_ROLES)
    assert response.status_code == 200, response.text
    return next(m for m in response.json()["members"] if m["user_id"] == user_id)


def _audit(engine: Engine, schema: str, user_id: str) -> list[tuple[str, str, dict[str, Any]]]:
    """The role, kind and admin events about *user_id*: (action, actor, changes)."""
    with engine.connect() as conn:
        conn.execute(text("SET LOCAL app.allow_audit_purge = 'on'"))
        rows = conn.execute(
            text(
                f"SELECT action, user_id, changes FROM {schema}.audit_logs"  # noqa: S608 — schema name
                " WHERE changes->>'user_id' = :u AND (action LIKE 'practice_role_%'"
                " OR action IN ('practice_member_kind_changed', 'practice_admin_revoked'))"
                " ORDER BY timestamp"
            ),
            {"u": user_id},
        ).all()
        conn.rollback()
    return [(str(a), str(u), dict(c)) for a, u, c in rows]


def _staff(engine: Engine, schema: str, user_id: str) -> tuple[bool, list[str], bool]:
    """Whether *user_id* is staff, the roles they hold, and whether they are an admin."""
    held = {}
    with engine.connect() as conn:
        for table, column in (
            ("practice_staff", "'staff'"),
            ("practice_member_roles", "role"),
            ("practice_admins", "'admin'"),
        ):
            held[table] = sorted(
                conn.execute(
                    text(f"SELECT {column} FROM {schema}.{table} WHERE user_id = CAST(:u AS uuid)"),  # noqa: S608 — fixed names
                    {"u": user_id},
                ).scalars()
            )
    return (
        bool(held["practice_staff"]),
        held["practice_member_roles"],
        bool(held["practice_admins"]),
    )


def _make_staff(api: TestClient, acting: dict[str, str], user_id: str) -> None:
    response = _as(api, acting, _ADMIN).put(f"{_ROLES}/{user_id}/kind", json={"kind": "staff"})
    assert response.status_code == 200, response.text


class TestRoles:
    def test_owner_and_admin_grant_and_revoke_each_change_audited_once(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        member: str,
    ) -> None:
        schema = practice[1]
        for who, method, role in (
            (_OWNER, "put", "biller"),
            (_OWNER, "put", "biller"),
            (_ADMIN, "put", "front_desk"),
            (_ADMIN, "delete", "biller"),
            (_ADMIN, "delete", "biller"),
        ):
            response = _as(api, acting, who).request(method, f"{_ROLES}/{member}/{role}")
            assert response.status_code == 200, response.text
        # A role another deployment registered and this one did not grants nothing here.
        with engine.begin() as conn:
            conn.execute(
                text(
                    f"INSERT INTO {schema}.practice_member_roles (user_id, role, granted_by,"  # noqa: S608 — schema name
                    " granted_at) VALUES (CAST(:u AS uuid), 'bookkeeper', CAST(:o AS uuid), now())"
                ),
                {"u": member, "o": _OWNER},
            )
        assert _listed(api, acting, member)["roles"] == ["front_desk"]
        assert _audit(engine, schema, member) == [
            ("practice_role_granted", _OWNER, {"user_id": member, "role": "biller"}),
            ("practice_role_granted", _ADMIN, {"user_id": member, "role": "front_desk"}),
            ("practice_role_revoked", _ADMIN, {"user_id": member, "role": "biller"}),
        ]

    def test_a_member_who_is_not_an_admin_reads_but_cannot_change(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        member: str,
    ) -> None:
        client = _as(api, acting, _E)
        for method, path, body in (
            ("put", f"{_ROLES}/{member}/biller", None),
            ("delete", f"{_ROLES}/{member}/biller", None),
            ("put", f"{_ROLES}/{member}/kind", {"kind": "staff"}),
        ):
            response = client.request(method, path, json=body)
            assert response.status_code == 403, (method, path, response.text)
            assert _code(response) == "NOT_PRACTICE_ADMIN"
        listed = _listed(api, acting, member)
        assert (listed["kind"], listed["roles"], listed["is_admin"]) == ("clinician", [], False)
        assert _audit(engine, practice[1], member) == []

    def test_an_unknown_role_a_stranger_and_the_owner_are_refused(
        self, api: TestClient, acting: dict[str, str], member: str
    ) -> None:
        client = _as(api, acting, _OWNER)
        assert _code(client.put(f"{_ROLES}/{member}/juggler")) == "UNKNOWN_ROLE"
        stranger = client.put(f"{_ROLES}/{uuid.uuid4()}/biller")
        assert (stranger.status_code, _code(stranger)) == (404, "NOT_A_MEMBER")
        for response in (
            client.put(f"{_ROLES}/{_OWNER}/biller"),
            client.put(f"{_ROLES}/{_OWNER}/kind", json={"kind": "staff"}),
        ):
            assert (response.status_code, _code(response)) == (400, "PRACTICE_OWNER")

    def test_an_account_outside_the_practice_gets_no_role_and_no_kind(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        outsider: str,
    ) -> None:
        client = _as(api, acting, _ADMIN)
        for response in (
            client.put(f"{_ROLES}/{outsider}/biller"),
            client.put(f"{_ROLES}/{outsider}/kind", json={"kind": "staff"}),
        ):
            assert (response.status_code, _code(response)) == (404, "NOT_A_MEMBER"), response.text
        assert _staff(engine, practice[1], outsider) == (False, [], False)


class TestKind:
    def test_an_admin_with_no_grant_changes_kind_both_ways_and_seats_are_told(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        member: str,
        hook_calls: list[tuple[str, str, str]],
    ) -> None:
        from app.portal.clinicians import practice_clinicians, practice_members
        from sqlalchemy.orm import Session as OrmSession

        practice_id, schema = practice
        _make_staff(api, acting, member)
        again = _as(api, acting, _ADMIN).put(f"{_ROLES}/{member}/kind", json={"kind": "staff"})
        assert again.status_code == 200
        assert _listed(api, acting, member)["kind"] == "staff"
        with OrmSession(engine) as session:
            assert member not in practice_clinicians(session, schema)
            assert member in practice_members(session, schema)
        admins = _as(api, acting, _OWNER).get("/api/practice/admins").json()["clinicians"]
        assert member in [c["user_id"] for c in admins], "a staff member may be made admin"

        back = _as(api, acting, _ADMIN).put(f"{_ROLES}/{member}/kind", json={"kind": "clinician"})
        assert back.status_code == 200, back.text
        assert hook_calls == [
            (practice_id, member, "became_staff"),
            (practice_id, member, "became_clinician"),
        ]
        assert _audit(engine, schema, member) == [
            (
                "practice_member_kind_changed",
                _ADMIN,
                {"user_id": member, "from": "clinician", "to": "staff"},
            ),
            (
                "practice_member_kind_changed",
                _ADMIN,
                {"user_id": member, "from": "staff", "to": "clinician"},
            ),
        ]

    def test_a_member_holding_a_client_is_not_made_staff(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        member: str,
        hook_calls: list[tuple[str, str, str]],
    ) -> None:
        removal._chart(engine, practice[1], member, "Xan")
        response = _as(api, acting, _ADMIN).put(f"{_ROLES}/{member}/kind", json={"kind": "staff"})
        assert (response.status_code, _code(response)) == (409, "HOLDS_CLIENTS")
        assert _staff(engine, practice[1], member) == (False, [], False)
        assert hook_calls == []
        assert _audit(engine, practice[1], member) == []


class TestStaffNeverActsAsAClinician:
    def test_status_says_staff_and_clinical_routes_answer_403(
        self, api: TestClient, acting: dict[str, str], member: str, fastapi_app: FastAPI
    ) -> None:
        from app.auth.service import get_current_user, get_current_user_no_mfa

        _make_staff(api, acting, member)
        assert _as(api, acting, _OWNER).put(f"{_ROLES}/{member}/biller").status_code == 200
        fastapi_app.dependency_overrides[get_current_user_no_mfa] = (
            fastapi_app.dependency_overrides[get_current_user]
        )
        status = _as(api, acting, member).get("/api/users/me/status")
        assert status.status_code == 200, status.text
        assert (status.json()["member_kind"], status.json()["practice_roles"]) == (
            "staff",
            ["biller"],
        )
        for method, path in (
            ("get", "/api/sessions"),
            ("post", "/api/sessions/schedule"),
            ("post", "/api/appointments"),
            ("post", "/api/appointments/recurring"),
            ("post", f"/api/appointments/{uuid.uuid4()}/start-session"),
            ("post", f"/api/patients/{uuid.uuid4()}/notes"),
        ):
            response = api.request(method, path, json={})
            assert (response.status_code, _code(response)) == (403, "NOT_A_CLINICIAN"), path

    def test_the_grant_writer_refuses_a_staff_member_in_every_role(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        member: str,
    ) -> None:
        from app.api_errors import ConflictError
        from app.models.enums import ClinicianRole
        from app.repositories.postgres.patient_clinicians import grant
        from sqlalchemy.orm import Session as OrmSession

        schema = practice[1]
        chart = removal._chart(engine, schema, removal._C, "Yara")
        _make_staff(api, acting, member)
        added = _as(api, acting, _OWNER).put(
            f"/api/patients/{chart}/clinicians/{member}", json={"role": "co_treating"}
        )
        assert (added.status_code, _code(added)) == (422, "NOT_A_CLINICIAN"), added.text
        for role in ClinicianRole:
            with OrmSession(engine) as session, session.begin():
                _scoped(session.connection(), schema, _OWNER)
                with pytest.raises(ConflictError) as refused:
                    grant(session, member, [chart], role, _OWNER, datetime.now(UTC))
                assert refused.value.code == "STAFF_CANNOT_HOLD_CLIENTS", role
        assert removal._grants_in_force(engine, schema, member) == 0


class TestRemovingAStaffMember:
    def test_owner_removes_a_staff_biller_and_every_role_goes_audited(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        practice: tuple[str, str],
        member: str,
        hook_calls: list[tuple[str, str, str]],
    ) -> None:
        practice_id, schema = practice
        _make_staff(api, acting, member)
        owner = _as(api, acting, _OWNER)
        for role in ("biller", "front_desk"):
            assert owner.put(f"{_ROLES}/{member}/{role}").status_code == 200, role
        # Written directly: the admins route treats everyone as owner when the address is blank.
        with engine.begin() as conn:
            conn.execute(
                text(
                    f"INSERT INTO {schema}.practice_admins (user_id, granted_by, granted_at)"  # noqa: S608 — schema name
                    " VALUES (CAST(:u AS uuid), CAST(:o AS uuid), now())"
                ),
                {"u": member, "o": _OWNER},
            )
        assert _staff(engine, schema, member) == (True, ["biller", "front_desk"], True)

        clients = owner.get(f"/api/practice/members/{member}/clients")
        assert clients.status_code == 200, clients.text
        assert clients.json()["clients"] == []
        removed = owner.post(f"/api/practice/members/{member}/remove", json={})
        assert removed.status_code == 200, removed.text
        assert removed.json() == {"clients_handed_over": 0}

        assert _staff(engine, schema, member) == (False, [], False)
        assert _audit(engine, schema, member)[-3:] == [
            ("practice_admin_revoked", _OWNER, {"user_id": member}),
            ("practice_role_revoked", _OWNER, {"user_id": member, "role": "biller"}),
            ("practice_role_revoked", _OWNER, {"user_id": member, "role": "front_desk"}),
        ]
        assert hook_calls[-1] == (practice_id, member, "left")
