# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Transfer, add and remove a client's clinicians, on the real stack under row-level security.

One practice: its owner (who treats nobody here), clinicians A, B and C, and
an outsider who is a member but holds no grant. Each test makes its own client
of A's, so nothing carries over.

What each test would catch: a transfer that leaves the old primary in, or
locks them out when they were kept; a removed co-treating clinician still
reading the chart; the primary removable; any route answering a clinician who
has no say over the client, or telling a real client from a made-up one; a
second live primary the database accepts; a transfer onto a clinician already
holding a grant leaving two primaries or none; and names in the audit rows.

Run: ``make test-integration``.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests_integration.api.test_coverage import _scoped

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

os.environ.setdefault("ENVIRONMENT", "development")

_OWNER = "0b6f2d4e-1c3a-4f58-9e07-2a5d8c1b7e90"
_A = "4e1a7c92-5b3d-4a06-8f21-6c9e0d3b2a71"
_B = "9d3c5e18-2f7a-4b64-a0c9-1e8b7d4f6a35"
_C = "6a8f0b27-3d9e-4c15-b7a2-5f1c8e0d9b46"
_OUTSIDER = "2c7e9a41-8b0d-4f63-9a5e-3d6b1f8c0e27"
_CLINICIANS = {
    _OWNER: ("grants-owner@example.com", "Dana Owner"),
    _A: ("grants-a@example.com", "Avery Ashworth"),
    _B: ("grants-b@example.com", "Blair Bose"),
    _C: ("grants-c@example.com", "Casey Cho"),
    _OUTSIDER: ("grants-out@example.com", "Ola Outlander"),
}
_LIVE_PRIMARIES = (
    "SELECT count(*) FROM patient_clinicians WHERE patient_id = CAST(:p AS uuid) "
    "AND role = 'primary' AND expires_at IS NULL"
)


@pytest.fixture(scope="module")
def tenant_schema(engine: Engine) -> Iterator[str]:
    from app.db.platform_models import EmailTenantMappingRow, PlatformUserRow, PracticeRow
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
                name="Grants",
                schema_name=schema,
                owner_email=_CLINICIANS[_OWNER][0],
                owner_user_id=_OWNER,
                created_at=now,
            )
        )
        for user_id, (email, name) in _CLINICIANS.items():
            session.add(PlatformUserRow(id=user_id, email=email, name=name, created_at=now))
            session.add(
                EmailTenantMappingRow(
                    email=email, tenant_id=practice_id, practice_id=practice_id, created_at=now
                )
            )
        session.commit()
    yield schema
    with OrmSession(engine) as session:
        for user_id, (email, _name) in _CLINICIANS.items():
            session.query(EmailTenantMappingRow).filter_by(email=email).delete()
            session.query(PlatformUserRow).filter_by(id=user_id).delete()
        session.query(PracticeRow).filter_by(id=practice_id).delete()
        session.commit()
    with engine.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        conn.commit()


@pytest.fixture
def x(engine: Engine, tenant_schema: str) -> str:
    """A fresh client whose primary clinician is A."""
    pid = str(uuid.uuid4())
    with engine.begin() as conn:
        _scoped(conn, tenant_schema, _A)
        conn.execute(
            text(
                "INSERT INTO patients (id, first_name, last_name, first_name_lower, "
                "last_name_lower, status, session_count, created_at, updated_at) "
                "VALUES (CAST(:pid AS uuid), 'Xan', 'Client', 'xan', 'client', 'active', 0, "
                "now(), now())"
            ),
            {"pid": pid},
        )
        conn.execute(
            text(
                "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role) "
                "VALUES (CAST(:pid AS uuid), :u, :u, 'primary')"
            ),
            {"pid": pid, "u": _A},
        )
    return pid


@pytest.fixture
def acting(
    fastapi_app: FastAPI, tenant_schema: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[dict[str, str]]:
    """The real route stack, signed in as whichever clinician ``acting["id"]`` names."""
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

    def _armed() -> str:
        arm_current_user_id(get_db_session(), who["id"])
        return who["id"]

    def _user() -> User:
        email, name = _CLINICIANS[_armed()]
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
            email=_CLINICIANS[who["id"]][0],
            email_verified=True,
            mfa_satisfied=True,
            claims={},
        )

    def _tenant_context() -> TenantContext:
        return TenantContext(
            user_id=_armed(), practice_id="test-tenant", practice_schema=tenant_schema
        )

    monkeypatch.setattr("app.db.middleware._verify_and_stash_clinician_identity", _stash_identity)
    fastapi_app.dependency_overrides[get_current_user_id] = lambda: who["id"]
    fastapi_app.dependency_overrides[get_current_user] = _user
    fastapi_app.dependency_overrides[require_baa_acceptance] = _user
    fastapi_app.dependency_overrides[get_tenant_context] = _tenant_context
    try:
        yield who
    finally:
        fastapi_app.dependency_overrides.clear()


def _opens(api: TestClient, acting: dict[str, str], who: str, pid: str) -> bool:
    """Whether *who* opens the chart through the real patients route."""
    acting["id"] = who
    response = api.get(f"/api/patients/{pid}")
    assert response.status_code in (200, 404), response.text
    return response.status_code == 200


def _roles(api: TestClient, acting: dict[str, str], who: str, pid: str) -> dict[str, str]:
    acting["id"] = who
    response = api.get(f"/api/patients/{pid}/clinicians")
    assert response.status_code == 200, response.text
    return {c["user_id"]: c["role"] for c in response.json()["clinicians"]}


def _live_primaries(engine: Engine, schema: str, pid: str) -> int:
    """Live primary rows on the client, counted across every clinician's view."""
    total = 0
    for user_id in _CLINICIANS:
        with engine.begin() as conn:
            _scoped(conn, schema, user_id)
            total += conn.execute(text(_LIVE_PRIMARIES), {"p": pid}).scalar_one()
    return total


def _audit(engine: Engine, schema: str, reader: str, action: str, pid: str) -> list[dict]:
    with engine.begin() as conn:
        _scoped(conn, schema, reader)
        rows = conn.execute(
            text(
                "SELECT user_id, changes FROM audit_logs "
                "WHERE action = :a AND patient_id = CAST(:p AS uuid)"
            ),
            {"a": action, "p": pid},
        ).mappings()
        return [dict(row) for row in rows]


def _no_names(rows: list[dict]) -> None:
    flat = repr(rows)
    for _email, name in _CLINICIANS.values():
        for part in name.split():
            assert part not in flat
    assert "Xan" not in flat


class TestTransfer:
    def test_owner_transfers_and_the_old_primary_loses_the_client(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str, x: str
    ) -> None:
        acting["id"] = _OWNER
        moved = api.post(f"/api/patients/{x}/transfer", json={"to_user_id": _B})
        assert moved.status_code == 200, moved.text
        assert moved.json()["can_manage"] is True
        assert {o["user_id"] for o in moved.json()["options"]} == set(_CLINICIANS)
        assert {c["user_id"]: c["role"] for c in moved.json()["clinicians"]} == {_B: "primary"}

        assert _opens(api, acting, _B, x)
        assert not _opens(api, acting, _A, x)
        acting["id"] = _A
        assert api.get(f"/api/patients/{x}/clinicians").status_code == 404
        assert _live_primaries(engine, tenant_schema, x) == 1

        rows = _audit(engine, tenant_schema, _OWNER, "patient_transferred", x)
        assert len(rows) == 1
        assert rows[0]["changes"]["from_user_id"] == _A
        assert rows[0]["changes"]["to_user_id"] == _B
        _no_names(rows)

    def test_kept_as_co_treating_the_old_primary_still_opens_it(
        self, api: TestClient, acting: dict[str, str], x: str
    ) -> None:
        acting["id"] = _OWNER
        moved = api.post(
            f"/api/patients/{x}/transfer",
            json={"to_user_id": _B, "keep_previous_as_co_treating": True},
        )
        assert moved.status_code == 200, moved.text
        assert _roles(api, acting, _B, x) == {_B: "primary", _A: "co_treating"}
        assert _opens(api, acting, _A, x)

    @pytest.mark.parametrize("held", ["co_treating", "covering"])
    def test_onto_a_clinician_already_holding_a_grant_leaves_one_primary(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        x: str,
        held: str,
    ) -> None:
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _B)
            conn.execute(
                text(
                    "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role) "
                    "VALUES (CAST(:p AS uuid), :u, :g, :r)"
                ),
                {"p": x, "u": _B, "g": _A, "r": held},
            )
        acting["id"] = _A
        moved = api.post(f"/api/patients/{x}/transfer", json={"to_user_id": _B})
        assert moved.status_code == 200, moved.text
        assert _live_primaries(engine, tenant_schema, x) == 1
        assert _roles(api, acting, _B, x) == {_B: "primary"}

    def test_to_someone_outside_the_practice_is_refused(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str, x: str
    ) -> None:
        acting["id"] = _OWNER
        moved = api.post(f"/api/patients/{x}/transfer", json={"to_user_id": str(uuid.uuid4())})
        assert moved.status_code == 422
        assert _live_primaries(engine, tenant_schema, x) == 1
        assert _opens(api, acting, _A, x)


class TestCoTreating:
    def test_primary_adds_and_removes_a_co_treating_clinician(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str, x: str
    ) -> None:
        acting["id"] = _A
        added = api.put(f"/api/patients/{x}/clinicians/{_C}", json={"role": "co_treating"})
        assert added.status_code == 200, added.text
        assert _opens(api, acting, _C, x)
        assert _roles(api, acting, _C, x) == {_A: "primary", _C: "co_treating"}

        acting["id"] = _A
        removing_the_primary = api.delete(f"/api/patients/{x}/clinicians/{_A}")
        assert removing_the_primary.status_code == 409
        removed = api.delete(f"/api/patients/{x}/clinicians/{_C}")
        assert removed.status_code == 200, removed.text
        assert not _opens(api, acting, _C, x)
        acting["id"] = _C
        assert api.get(f"/api/patients/{x}/clinicians").status_code == 404

        for action in ("patient_clinician_added", "patient_clinician_removed"):
            rows = _audit(engine, tenant_schema, _A, action, x)
            assert len(rows) == 1
            assert rows[0]["changes"]["user_id"] == _C
            _no_names(rows)

    def test_a_co_treating_clinician_reads_but_may_not_change(
        self, api: TestClient, acting: dict[str, str], x: str
    ) -> None:
        acting["id"] = _A
        api.put(f"/api/patients/{x}/clinicians/{_C}", json={"role": "co_treating"})
        acting["id"] = _C
        listed = api.get(f"/api/patients/{x}/clinicians")
        assert listed.status_code == 200
        assert listed.json()["can_manage"] is False
        assert listed.json()["options"] == []
        assert (
            api.put(f"/api/patients/{x}/clinicians/{_B}", json={"role": "co_treating"}).status_code
            == 404
        )
        assert api.post(f"/api/patients/{x}/transfer", json={"to_user_id": _C}).status_code == 404


class TestNoSay:
    def test_an_outsider_gets_404_for_a_real_client_and_a_made_up_one(
        self, api: TestClient, acting: dict[str, str], x: str
    ) -> None:
        acting["id"] = _OUTSIDER
        for pid in (x, str(uuid.uuid4())):
            assert api.get(f"/api/patients/{pid}/clinicians").status_code == 404
            assert (
                api.put(
                    f"/api/patients/{pid}/clinicians/{_OUTSIDER}", json={"role": "co_treating"}
                ).status_code
                == 404
            )
            removed = api.delete(f"/api/patients/{pid}/clinicians/{_A}")
            assert removed.status_code == 404
            assert (
                api.post(
                    f"/api/patients/{pid}/transfer", json={"to_user_id": _OUTSIDER}
                ).status_code
                == 404
            )
        assert not _opens(api, acting, _OUTSIDER, x)

    def test_a_blank_owner_email_makes_nobody_but_the_recorded_owner_an_owner(
        self, api: TestClient, acting: dict[str, str], blank_owner_email: None, x: str
    ) -> None:
        acting["id"] = _OUTSIDER
        assert api.get(f"/api/patients/{x}/clinicians").status_code == 404
        taken = api.post(f"/api/patients/{x}/transfer", json={"to_user_id": _OUTSIDER})
        assert taken.status_code == 404
        assert not _opens(api, acting, _OUTSIDER, x)
        assert _opens(api, acting, _A, x)

        acting["id"] = _OWNER
        listed = api.get(f"/api/patients/{x}/clinicians")
        assert listed.status_code == 200
        assert listed.json()["can_manage"] is True


def _visit_of_a(engine: Engine, tenant_schema: str, patient_id: str, hour: int) -> str:
    """A completed visit on A's calendar, *hour* hours after 09:00 on 2026-03-02."""
    appointment_id = str(uuid.uuid4())
    start = datetime(2026, 3, 2, 9, tzinfo=UTC) + timedelta(hours=hour)
    with engine.begin() as conn:
        _scoped(conn, tenant_schema, _A)
        conn.execute(
            text(
                "INSERT INTO appointments (id, user_id, patient_id, title, start_at, end_at, "
                "duration_minutes, status, session_type, is_exception, reminder_24h_sent, "
                "reminder_1h_sent, created_at) VALUES (CAST(:id AS uuid), CAST(:u AS uuid), "
                "CAST(:p AS uuid), 'Session', :s, :s + interval '50 minutes', 50, "
                "'completed', 'individual', false, false, false, now())"
            ),
            {"id": appointment_id, "u": _A, "p": patient_id, "s": start},
        )
    return appointment_id


@pytest.fixture
def blank_owner_email(engine: Engine, tenant_schema: str) -> Iterator[None]:
    """The practice as the deployment's own is made: no owner email, the owner recorded by id."""
    from app.db.platform_models import PracticeRow
    from sqlalchemy.orm import Session as OrmSession

    def set_owner_email(value: str) -> None:
        with OrmSession(engine) as session:
            session.query(PracticeRow).filter_by(schema_name=tenant_schema).update(
                {"owner_email": value}
            )
            session.commit()

    set_owner_email("")
    yield
    set_owner_email(_CLINICIANS[_OWNER][0])


class TestTheDatabase:
    def test_a_second_live_primary_is_refused(
        self, engine: Engine, tenant_schema: str, x: str
    ) -> None:
        with engine.connect() as conn:
            _scoped(conn, tenant_schema, _B)
            second = text(
                "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role) "
                "VALUES (CAST(:p AS uuid), :u, :u, 'primary')"
            )
            with pytest.raises(IntegrityError, match="uq_patient_clinicians_one_live_primary"):
                conn.execute(second, {"p": x, "u": _B})
            conn.rollback()


@pytest.fixture
def team(engine: Engine, tenant_schema: str, x: str) -> str:
    """Client x with a rate set: A primary, B co-treating, C supervising, the outsider covering."""
    with engine.begin() as conn:
        _scoped(conn, tenant_schema, _A)
        conn.execute(
            text("UPDATE patients SET rate_cents = 9000 WHERE id = CAST(:p AS uuid)"), {"p": x}
        )
    roles = {_B: "co_treating", _C: "supervisor", _OUTSIDER: "covering"}
    for user_id, role in roles.items():
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, user_id)
            conn.execute(
                text(
                    "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role) "
                    "VALUES (CAST(:p AS uuid), :u, :a, :r)"
                ),
                {"p": x, "u": user_id, "a": _A, "r": role},
            )
    return x


def _note(engine: Engine, schema: str, author: str, pid: str, *, finalized: bool) -> str:
    note_id = str(uuid.uuid4())
    with engine.begin() as conn:
        _scoped(conn, schema, author)
        conn.execute(
            text(
                "INSERT INTO notes (id, patient_id, note_type, content, status, author_user_id, "
                "restricted, finalized_at, created_at, updated_at) VALUES (CAST(:id AS uuid), "
                "CAST(:p AS uuid), 'soap', CAST('{}' AS jsonb), 'complete', CAST(:u AS uuid), "
                "false, :fin, now(), now())"
            ),
            {"id": note_id, "p": pid, "u": author, "fin": datetime.now(UTC) if finalized else None},
        )
    return note_id


class TestWhatEachRoleMayDo:
    """The permission table (``app.permissions.clinician_roles``) on the real routes."""

    @pytest.mark.parametrize(
        ("who", "sees_rate"), [(_A, True), (_B, True), (_C, False), (_OUTSIDER, False)]
    )
    def test_only_primary_and_co_treating_see_the_rate(
        self, api: TestClient, acting: dict[str, str], team: str, who: str, sees_rate: bool
    ) -> None:
        acting["id"] = who
        detail = api.get(f"/api/patients/{team}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["rate_cents"] == (9000 if sees_rate else None)
        assert ("view_rates" in detail.json()["abilities"]) is sees_rate
        listed = api.get("/api/patients").json()["data"]
        assert [p["rate_cents"] for p in listed if p["id"] == team] == [9000 if sees_rate else None]

    @pytest.mark.parametrize(("who", "status"), [(_A, 200), (_B, 403), (_C, 403), (_OUTSIDER, 403)])
    def test_only_the_primary_sets_the_rate(
        self, api: TestClient, acting: dict[str, str], team: str, who: str, status: int
    ) -> None:
        acting["id"] = who
        assert api.patch(f"/api/patients/{team}", json={"rate_cents": 12000}).status_code == status

    @pytest.mark.parametrize(("who", "status"), [(_A, 201), (_OUTSIDER, 201), (_B, 403), (_C, 403)])
    def test_the_primary_or_covering_clinician_changes_the_diagnosis(
        self, api: TestClient, acting: dict[str, str], team: str, who: str, status: int
    ) -> None:
        acting["id"] = who
        added = api.post(f"/api/patients/{team}/problems", json={"label": f"Insomnia {who[:4]}"})
        assert added.status_code == status, added.text
        if status == 403:
            assert added.json()["error"]["code"] == "CLINICIAN_ROLE_FORBIDS"

    def test_a_finalized_note_refuses_its_own_author(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str, team: str
    ) -> None:
        note_id = _note(engine, tenant_schema, _A, team, finalized=True)
        acting["id"] = _A
        edit = api.patch(f"/api/notes/{note_id}", json={"content_edited": {"plan": "changed"}})
        assert edit.status_code == 409, edit.text

    @pytest.mark.parametrize(("who", "status"), [(_A, 403), (_B, 200), (_C, 403), (_OUTSIDER, 403)])
    def test_a_note_is_written_by_its_author_alone(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        team: str,
        who: str,
        status: int,
    ) -> None:
        note_id = _note(engine, tenant_schema, _B, team, finalized=False)
        acting["id"] = who
        edit = api.patch(f"/api/notes/{note_id}", json={"content_edited": {"plan": "changed"}})
        assert edit.status_code == status, edit.text

    @pytest.mark.parametrize(
        ("who", "codes_own_visits", "status"),
        [
            (_A, True, 200),
            (_B, True, 403),
            (_OUTSIDER, True, 403),
            (_C, False, 403),
            (_OWNER, False, 404),
        ],
    )
    def test_only_the_visits_own_clinician_codes_it(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        team: str,
        who: str,
        codes_own_visits: bool,
        status: int,
    ) -> None:
        """A's visit: anyone else is refused, never a save the row's policy would drop."""
        # A's calendar refuses overlapping visits, so each case books its own hour.
        appointment_id = _visit_of_a(engine, tenant_schema, team, list(_CLINICIANS).index(who))
        acting["id"] = who
        abilities = api.get(f"/api/patients/{team}").json().get("abilities", [])
        assert ("code_visit" in abilities) is codes_own_visits
        coded = api.patch(f"/api/appointments/{appointment_id}", json={"service_code": "90837"})
        assert coded.status_code == status, coded.text

    def test_a_note_cannot_code_a_colleagues_visit(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str, team: str
    ) -> None:
        appointment_id = _visit_of_a(engine, tenant_schema, team, 8)
        acting["id"] = _B
        written = api.post(
            f"/api/patients/{team}/notes",
            json={"note_type": "soap", "appointment_id": appointment_id, "service_code": "90837"},
        )
        assert written.status_code == 403, written.text
        assert written.json()["error"]["code"] == "CLINICIAN_ROLE_FORBIDS"

    @pytest.mark.parametrize(("who", "status"), [(_B, 403), (_C, 403), (_OUTSIDER, 403), (_A, 200)])
    def test_only_the_primary_closes_and_reopens_the_chart(
        self, api: TestClient, acting: dict[str, str], team: str, who: str, status: int
    ) -> None:
        acting["id"] = who
        assert api.post(f"/api/patients/{team}/close-chart", json={}).status_code == status
        acting["id"] = _A
        api.post(f"/api/patients/{team}/close-chart", json={})
        acting["id"] = who
        assert api.post(f"/api/patients/{team}/reopen-chart").status_code == status

    @pytest.mark.parametrize("who", [_B, _C, _OUTSIDER])
    def test_only_the_primary_or_owner_transfers(
        self, api: TestClient, acting: dict[str, str], team: str, who: str
    ) -> None:
        acting["id"] = who
        moved = api.post(f"/api/patients/{team}/transfer", json={"to_user_id": who})
        assert moved.status_code == 404, moved.text
        assert _roles(api, acting, _A, team)[_A] == "primary"
