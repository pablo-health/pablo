# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Supervision inside the practice, on the real stack under row-level security.

One practice: its owner, a supervisor, a supervisee, another clinician and a
staff member. The supervisee and the other clinician each hold a client.

What each test would catch: a pairing that opens anything but the supervisee's
clients, or that anyone but the owner or an admin can record; a staff member
paired; the supervisor editing a note; an intake note that skips the queue, or
a progress note that joins it; a note unlocked while it waits; anyone but the
supervisor co-signing or returning it; a co-signature that leaves the
supervisor fields empty or writes no ``cosign`` version; a return answered
without an addendum; a grant that outlives the pairing; and a step with no
audit row, or a name in one. And: a supervisor who also treats the client and
cannot co-sign; a supervisor's grant that outlives the supervisee's own after
a transfer, a removal or coverage ending; a second supervisor co-signing a
note that waits for the first; and a visit before the pairing joining the queue.

Run: ``make test-integration``.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from tests_integration.api.test_coverage import _REVIEWED, _scoped
from tests_integration.api.test_patient_clinicians_routes import _opens

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

os.environ.setdefault("ENVIRONMENT", "development")

_OWNER = "1f4c8a2e-6b3d-4e95-a0c7-3d2b9e8f1a64"
_SUP = "7b2e5d91-4c8a-4f36-b1e0-9a6c3d2f8e57"
_SEE = "3a9d6f20-8e1b-4c74-9f52-6b0e4a7c1d38"
_OTHER = "c5e1b8d4-2a7f-4396-8d0b-1f9e6c3a5b72"
_STAFF = "e8a3c6f1-9d2b-4b57-a4e8-0c7d5f2b9a16"
_SUP2 = "94d7a2c5-1e6b-4f83-b9a0-5c2e8d1f6b49"
_CLINICIANS = {
    _OWNER: ("sup-owner@example.com", "Dale Owner"),
    _SUP: ("sup-sup@example.com", "Sasha Supervisor"),
    _SEE: ("sup-see@example.com", "Rowan Trainee"),
    _OTHER: ("sup-other@example.com", "Mika Elsewhere"),
    _STAFF: ("sup-staff@example.com", "Pat Frontdesk"),
    _SUP2: ("sup-sup2@example.com", "Jordan Mentor"),
}
_SIGNER = {"signer_name": "Rowan Trainee", "signer_credentials": "LPC-A"}
_COSIGNER = {"signer_name": "Sasha Supervisor", "signer_credentials": "LPC-S"}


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
                name="Supervision",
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
    with engine.begin() as conn:
        _scoped(conn, schema, _OWNER)
        conn.execute(
            text("INSERT INTO practice_staff (user_id, made_by, made_at) VALUES (:u, :o, now())"),
            {"u": _STAFF, "o": _OWNER},
        )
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


def _client_of(engine: Engine, schema: str, clinician: str) -> str:
    pid = str(uuid.uuid4())
    with engine.begin() as conn:
        _scoped(conn, schema, clinician)
        conn.execute(
            text(
                "INSERT INTO patients (id, first_name, last_name, first_name_lower, "
                "last_name_lower, status, session_count, created_at, updated_at) "
                "VALUES (CAST(:pid AS uuid), 'Quinn', 'Client', 'quinn', 'client', 'active', 0, "
                "now(), now())"
            ),
            {"pid": pid},
        )
        conn.execute(
            text(
                "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role) "
                "VALUES (CAST(:pid AS uuid), :u, :u, 'primary')"
            ),
            {"pid": pid, "u": clinician},
        )
    return pid


class _Practice:
    def __init__(self, supervisees: str, others: str) -> None:
        self.supervisees, self.others = supervisees, others


@pytest.fixture
def practice(engine: Engine, tenant_schema: str) -> Iterator[_Practice]:
    """Fresh clients for the supervisee and the other clinician; no pairing carries over."""
    yield _Practice(
        _client_of(engine, tenant_schema, _SEE), _client_of(engine, tenant_schema, _OTHER)
    )
    with engine.begin() as conn:
        for supervisor in (_SUP, _SUP2):
            _scoped(conn, tenant_schema, supervisor)
            conn.execute(text("DELETE FROM patient_clinicians WHERE role = 'supervisor'"))
        conn.execute(text("DELETE FROM supervision_pairings"))


def _note(engine: Engine, schema: str, pid: str, note_type: str) -> str:
    note_id = str(uuid.uuid4())
    with engine.begin() as conn:
        _scoped(conn, schema, _SEE)
        conn.execute(
            text(
                "INSERT INTO notes (id, patient_id, note_type, content, status, author_user_id, "
                "restricted, created_at, updated_at) VALUES (CAST(:id AS uuid), "
                "CAST(:p AS uuid), :t, CAST(:c AS jsonb), 'complete', CAST(:u AS uuid), "
                "false, now(), now())"
            ),
            {
                "id": note_id,
                "p": pid,
                "t": note_type,
                "u": _SEE,
                "c": '{"signature": {"clinician_signature": "Rowan Trainee"}}',
            },
        )
    return note_id


def _pair(
    api: TestClient, acting: dict[str, str], sup: str = _SUP, see: str = _SEE, **dates: str
) -> dict:
    acting["id"] = _OWNER
    created = api.post(
        "/api/practice/supervision",
        json={
            "supervisor_user_id": sup,
            "supervisee_user_id": see,
            "starts_on": (date.today() - timedelta(days=30)).isoformat(),
            **dates,
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


def _signed(api: TestClient, acting: dict[str, str], note_id: str) -> dict:
    acting["id"] = _SEE
    signed = api.post(f"/api/notes/{note_id}/sign", json=_SIGNER)
    assert signed.status_code == 200, signed.text
    return _status(api, acting, _SEE, note_id)


def _status(api: TestClient, acting: dict[str, str], who: str, note_id: str) -> dict:
    acting["id"] = who
    status = api.get(f"/api/notes/{note_id}/cosign")
    assert status.status_code == 200, status.text
    return status.json()


def _co_treating(api: TestClient, acting: dict[str, str], by: str, pid: str, who: str) -> None:
    acting["id"] = by
    added = api.put(f"/api/patients/{pid}/clinicians/{who}", json={"role": "co_treating"})
    assert added.status_code == 200, added.text


def _grant_ends(engine: Engine, schema: str, who: str, pid: str) -> datetime | None:
    with engine.begin() as conn:
        _scoped(conn, schema, who)
        return conn.execute(
            text(
                "SELECT expires_at FROM patient_clinicians "
                "WHERE user_id = CAST(:u AS uuid) AND patient_id = CAST(:p AS uuid)"
            ),
            {"u": who, "p": pid},
        ).scalar_one()


def _grant_span(engine: Engine, schema: str, who: str, pid: str) -> tuple[datetime, datetime]:
    with engine.begin() as conn:
        _scoped(conn, schema, who)
        row = conn.execute(
            text(
                "SELECT starts_at, expires_at FROM patient_clinicians "
                "WHERE user_id = CAST(:u AS uuid) AND patient_id = CAST(:p AS uuid)"
            ),
            {"u": who, "p": pid},
        ).one()
    return row[0], row[1]


def _midnight(day: date, zone: str) -> datetime:
    return datetime.combine(day, time.min, tzinfo=ZoneInfo(zone)).astimezone(UTC)


def _audit(engine: Engine, schema: str, reader: str, action: str, about: str) -> list[dict]:
    """*action*'s rows that name *about* (a note or a pairing), as *reader* sees them."""
    with engine.begin() as conn:
        _scoped(conn, schema, reader)
        rows = conn.execute(
            text(
                "SELECT user_id, resource_id, changes FROM audit_logs WHERE action = :a "
                "AND (resource_id = :r OR changes->>'pairing_id' = :r) ORDER BY timestamp"
            ),
            {"a": action, "r": about},
        ).mappings()
        return [dict(row) for row in rows]


def _no_names(rows: list[dict]) -> None:
    flat = repr(rows)
    for _email, name in _CLINICIANS.values():
        for part in name.split():
            assert part not in flat
    assert "Quinn" not in flat


class TestPairing:
    def test_the_supervisor_reads_the_supervisees_clients_only(
        self, api: TestClient, acting: dict[str, str], practice: _Practice
    ) -> None:
        assert not _opens(api, acting, _SUP, practice.supervisees)
        _pair(api, acting)
        assert _opens(api, acting, _SUP, practice.supervisees)
        assert not _opens(api, acting, _SUP, practice.others)

    def test_the_supervisor_cannot_edit_a_note(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        practice: _Practice,
    ) -> None:
        _pair(api, acting)
        note_id = _note(engine, tenant_schema, practice.supervisees, "soap")
        acting["id"] = _SUP
        assert api.get(f"/api/notes/{note_id}").status_code == 200
        edit = api.patch(f"/api/notes/{note_id}", json={"content_edited": {"plan": "x"}})
        assert edit.status_code == 403, edit.text
        assert edit.json()["error"]["code"] == "CLINICIAN_ROLE_FORBIDS"

    def test_ending_the_pairing_ends_the_grants(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        practice: _Practice,
    ) -> None:
        pairing = _pair(api, acting)
        assert _opens(api, acting, _SUP, practice.supervisees)
        acting["id"] = _OWNER
        ended = api.post(f"/api/practice/supervision/{pairing['id']}/end")
        assert ended.status_code == 200, ended.text
        assert ended.json()["live"] is False
        assert not _opens(api, acting, _SUP, practice.supervisees)
        assert _opens(api, acting, _SEE, practice.supervisees)

        created = _audit(
            engine, tenant_schema, _OWNER, "supervision_pairing_created", pairing["id"]
        )
        ended_rows = _audit(
            engine, tenant_schema, _OWNER, "supervision_pairing_ended", pairing["id"]
        )
        # Every client of the supervisee's the module has made so far, granted then ended.
        granted = [r["changes"]["clients_granted"] for r in created]
        assert granted == [r["changes"]["clients_ended"] for r in ended_rows]
        assert granted[0] >= 1
        _no_names(created + ended_rows)

    def test_a_pairing_that_has_run_out_gives_nothing(
        self, api: TestClient, acting: dict[str, str], practice: _Practice
    ) -> None:
        acting["id"] = _OWNER
        past = api.post(
            "/api/practice/supervision",
            json={
                "supervisor_user_id": _SUP,
                "supervisee_user_id": _SEE,
                "starts_on": "2026-01-01",
                "ends_on": "2026-02-01",
            },
        )
        assert past.status_code == 400
        assert past.json()["error"]["code"] == "ENDS_IN_PAST"
        assert not _opens(api, acting, _SUP, practice.supervisees)

    def test_each_pairings_window_is_on_its_own_supervisees_calendar(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        practice: _Practice,
    ) -> None:
        from app.db.platform_models import PlatformUserPreferencesRow
        from app.models import UserPreferences
        from app.repositories.postgres.user import PostgresUserRepository
        from sqlalchemy.orm import Session as OrmSession

        zones = {_SEE: "Pacific/Auckland", _OTHER: "America/Los_Angeles"}
        with OrmSession(engine) as s:
            for user_id, zone in zones.items():
                PostgresUserRepository(s).save_preferences(user_id, UserPreferences(timezone=zone))
            s.commit()
        starts_on, ends_on = date.today() - timedelta(days=30), date.today() + timedelta(days=40)
        dates = {"starts_on": starts_on.isoformat(), "ends_on": ends_on.isoformat()}
        expected = {
            pid: (_midnight(starts_on, zone), _midnight(ends_on + timedelta(days=1), zone))
            for pid, zone in ((practice.supervisees, zones[_SEE]), (practice.others, zones[_OTHER]))
        }
        try:
            _pair(api, acting, sup=_SUP2, **dates)
            # Each sync runs from one supervisee's side and must not move the other's window.
            _pair(api, acting, sup=_SUP2, see=_OTHER, **dates)
            for pid, span in expected.items():
                assert _grant_span(engine, tenant_schema, _SUP2, pid) == span
            note_id = _note(engine, tenant_schema, practice.supervisees, "intake")
            assert _signed(api, acting, note_id)["state"] == "awaiting"
            for pid, span in expected.items():
                assert _grant_span(engine, tenant_schema, _SUP2, pid) == span
        finally:
            with OrmSession(engine) as s:
                s.query(PlatformUserPreferencesRow).filter(
                    PlatformUserPreferencesRow.user_id.in_(list(zones))
                ).delete()
                s.commit()

    @pytest.mark.parametrize("who", [_SUP, _SEE, _OTHER])
    def test_only_the_owner_or_an_admin_records_one(
        self, api: TestClient, acting: dict[str, str], practice: _Practice, who: str
    ) -> None:
        acting["id"] = who
        refused = api.post(
            "/api/practice/supervision",
            json={
                "supervisor_user_id": _SUP,
                "supervisee_user_id": _SEE,
                "starts_on": "2026-01-01",
            },
        )
        assert refused.status_code == 403, refused.text
        assert api.get("/api/practice/supervision").status_code == 403
        assert not _opens(api, acting, _SUP, practice.supervisees)

    @pytest.mark.parametrize("role", ["supervisor_user_id", "supervisee_user_id"])
    def test_a_staff_member_is_not_paired(
        self, api: TestClient, acting: dict[str, str], practice: _Practice, role: str
    ) -> None:
        acting["id"] = _OWNER
        body = {"supervisor_user_id": _SUP, "supervisee_user_id": _SEE, "starts_on": "2026-01-01"}
        refused = api.post("/api/practice/supervision", json={**body, role: _STAFF})
        assert refused.status_code == 404
        assert refused.json()["error"]["code"] == "NOT_A_CLINICIAN"
        assert api.get("/api/practice/supervision").json()["pairings"] == []

    def test_a_second_supervisor_for_the_same_dates_is_refused(
        self, api: TestClient, acting: dict[str, str], practice: _Practice
    ) -> None:
        _pair(api, acting)
        again = api.post(
            "/api/practice/supervision",
            json={
                "supervisor_user_id": _OTHER,
                "supervisee_user_id": _SEE,
                "starts_on": date.today().isoformat(),
            },
        )
        assert again.status_code == 409
        assert again.json()["error"]["code"] == "PAIRING_OVERLAPS"


class TestGrantsFollowTheSupervisee:
    def test_a_transfer_ends_the_supervisors_grant(
        self, api: TestClient, acting: dict[str, str], practice: _Practice
    ) -> None:
        _pair(api, acting)
        assert _opens(api, acting, _SUP, practice.supervisees)
        acting["id"] = _SEE
        moved = api.post(
            f"/api/patients/{practice.supervisees}/transfer", json={"to_user_id": _OTHER}
        )
        assert moved.status_code == 200, moved.text
        assert _opens(api, acting, _OTHER, practice.supervisees)
        assert not _opens(api, acting, _SUP, practice.supervisees)

    def test_removing_the_supervisee_ends_the_supervisors_grant(
        self, api: TestClient, acting: dict[str, str], practice: _Practice
    ) -> None:
        _co_treating(api, acting, _OTHER, practice.others, _SEE)
        _pair(api, acting)
        assert _opens(api, acting, _SUP, practice.others)
        acting["id"] = _OTHER
        removed = api.delete(f"/api/patients/{practice.others}/clinicians/{_SEE}")
        assert removed.status_code == 200, removed.text
        assert not _opens(api, acting, _SEE, practice.others)
        assert not _opens(api, acting, _SUP, practice.others)

    def test_coverage_ending_ends_the_supervisors_grant(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        practice: _Practice,
    ) -> None:
        acting["id"] = _OTHER
        today = datetime.now(UTC).date()
        away = api.post(
            "/api/away-periods",
            json={
                "start_date": (today - timedelta(days=1)).isoformat(),
                "end_date": (today + timedelta(days=5)).isoformat(),
                "covering_user_id": _SEE,
                "acknowledgment_text": _REVIEWED,
            },
        )
        assert away.status_code == 201, away.text
        acting["id"] = _SEE
        assert api.post(f"/api/covering/{away.json()['id']}/accept").status_code == 200
        _pair(api, acting)
        assert _opens(api, acting, _SUP, practice.others)
        # Left alone, the supervisor's grant runs out when the coverage does.
        covering = _grant_ends(engine, tenant_schema, _SEE, practice.others)
        assert covering is not None
        assert _grant_ends(engine, tenant_schema, _SUP, practice.others) == covering

        acting["id"] = _OTHER
        assert api.post(f"/api/away-periods/{away.json()['id']}/end").status_code == 200
        assert not _opens(api, acting, _SUP, practice.others)


class TestCosign:
    def test_an_intake_note_waits_until_the_supervisor_cosigns_it(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        practice: _Practice,
    ) -> None:
        _pair(api, acting)
        note_id = _note(engine, tenant_schema, practice.supervisees, "intake")
        assert _signed(api, acting, note_id)["state"] == "awaiting"

        acting["id"] = _SEE
        unlock = api.post(f"/api/notes/{note_id}/unlock", json={"reason": "typo"})
        assert unlock.status_code == 409
        assert unlock.json()["error"]["code"] == "NOTE_IN_SUPERVISION"

        acting["id"] = _SUP
        queue = api.get("/api/cosign-queue")
        assert queue.status_code == 200, queue.text
        assert [n["note_id"] for n in queue.json()["notes"]] == [note_id]
        assert _status(api, acting, _SUP, note_id)["can_cosign"] is True

        acting["id"] = _SUP
        cosigned = api.post(f"/api/notes/{note_id}/cosign", json=_COSIGNER)
        assert cosigned.status_code == 200, cosigned.text
        assert cosigned.json()["state"] == "cosigned"
        assert cosigned.json()["cosignature"]["signer_name"] == "Sasha Supervisor"
        assert api.get("/api/cosign-queue").json()["notes"] == []

        acting["id"] = _SEE
        signature = api.get(f"/api/notes/{note_id}").json()["content"]["signature"]
        assert signature["supervisor_signature"] == "Sasha Supervisor, LPC-S"
        assert signature["supervisor_signed_at"]
        assert signature["clinician_signature"] == "Rowan Trainee"
        versions = api.get(f"/api/notes/{note_id}/signing").json()["versions"]
        assert len(versions) == 1
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _SEE)
            kinds = conn.execute(
                text(
                    "SELECT kind, signed_by::text FROM note_signatures "
                    "WHERE note_id = CAST(:n AS uuid) ORDER BY kind"
                ),
                {"n": note_id},
            ).all()
        assert [tuple(k) for k in kinds] == [("cosign", _SUP), ("sign", _SEE)]

        steps = [
            *_audit(engine, tenant_schema, _SEE, "note_cosign_requested", note_id),
            *_audit(engine, tenant_schema, _SUP, "note_cosigned", note_id),
        ]
        assert [r["user_id"] for r in steps] == [_SEE, _SUP]
        _no_names(steps)

    def test_a_returned_note_comes_back_with_an_addendum(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        practice: _Practice,
    ) -> None:
        _pair(api, acting)
        note_id = _note(engine, tenant_schema, practice.supervisees, "intake")
        _signed(api, acting, note_id)

        acting["id"] = _SUP
        returned = api.post(f"/api/notes/{note_id}/cosign/return", json={"comment": "Add the plan"})
        assert returned.status_code == 200, returned.text
        assert returned.json()["state"] == "returned"
        assert api.post(f"/api/notes/{note_id}/cosign", json=_COSIGNER).status_code == 409

        acting["id"] = _SEE
        assert _status(api, acting, _SEE, note_id)["comment"] == "Add the plan"
        edit = api.patch(f"/api/notes/{note_id}", json={"content_edited": {"plan": "x"}})
        assert edit.status_code in (403, 409), edit.text
        resubmitted = api.post(
            f"/api/notes/{note_id}/cosign/resubmit", json={"text": "Plan: weekly.", **_SIGNER}
        )
        assert resubmitted.status_code == 200, resubmitted.text
        assert resubmitted.json()["state"] == "awaiting"
        assert len(api.get(f"/api/notes/{note_id}/signing").json()["addenda"]) == 1

        acting["id"] = _SUP
        assert api.post(f"/api/notes/{note_id}/cosign", json=_COSIGNER).status_code == 200
        for action, actor in (("note_cosign_returned", _SUP), ("note_cosign_resubmitted", _SEE)):
            rows = _audit(engine, tenant_schema, actor, action, note_id)
            assert len(rows) == 1
            _no_names(rows)
            assert "Add the plan" not in repr(rows)

    @pytest.mark.parametrize("who", [_SEE, _OTHER, _OWNER])
    def test_only_the_supervisor_cosigns_or_returns(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        practice: _Practice,
        who: str,
    ) -> None:
        _pair(api, acting)
        note_id = _note(engine, tenant_schema, practice.supervisees, "intake")
        _signed(api, acting, note_id)
        acting["id"] = who
        cosign = api.post(f"/api/notes/{note_id}/cosign", json=_COSIGNER)
        back = api.post(f"/api/notes/{note_id}/cosign/return", json={"comment": "no"})
        assert cosign.status_code in (403, 404)
        assert back.status_code in (403, 404)
        assert _status(api, acting, _SEE, note_id)["state"] == "awaiting"

    def test_a_progress_note_or_an_unpaired_author_does_not_wait(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        practice: _Practice,
    ) -> None:
        unpaired = _note(engine, tenant_schema, practice.supervisees, "intake")
        assert _signed(api, acting, unpaired)["state"] == "none"
        _pair(api, acting)
        progress = _note(engine, tenant_schema, practice.supervisees, "soap")
        assert _signed(api, acting, progress)["state"] == "none"

    def test_a_visit_before_the_pairing_starts_does_not_wait(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        practice: _Practice,
    ) -> None:
        _pair(api, acting, starts_on=(date.today() + timedelta(days=2)).isoformat())
        note_id = _note(engine, tenant_schema, practice.supervisees, "intake")
        assert _signed(api, acting, note_id)["state"] == "none"

    def test_a_supervisor_who_also_treats_the_client_cosigns(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        practice: _Practice,
    ) -> None:
        _co_treating(api, acting, _SEE, practice.supervisees, _SUP)
        _pair(api, acting)
        note_id = _note(engine, tenant_schema, practice.supervisees, "intake")
        assert _signed(api, acting, note_id)["state"] == "awaiting"
        assert _status(api, acting, _SUP, note_id)["can_cosign"] is True
        cosigned = api.post(f"/api/notes/{note_id}/cosign", json=_COSIGNER)
        assert cosigned.status_code == 200, cosigned.text
        assert cosigned.json()["state"] == "cosigned"

    def test_a_supervisor_who_also_treats_the_client_cannot_cosign_after_the_pairing_ends(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        practice: _Practice,
    ) -> None:
        _co_treating(api, acting, _SEE, practice.supervisees, _SUP)
        pairing = _pair(api, acting)
        note_id = _note(engine, tenant_schema, practice.supervisees, "intake")
        assert _signed(api, acting, note_id)["state"] == "awaiting"
        acting["id"] = _OWNER
        assert api.post(f"/api/practice/supervision/{pairing['id']}/end").status_code == 200
        assert _opens(api, acting, _SUP, practice.supervisees)
        assert _status(api, acting, _SUP, note_id)["can_cosign"] is False
        cosign = api.post(f"/api/notes/{note_id}/cosign", json=_COSIGNER)
        assert cosign.status_code == 403, cosign.text
        assert cosign.json()["error"]["code"] == "NOT_THE_SUPERVISOR"

    def test_another_supervisor_on_a_shared_client_cannot_cosign(
        self,
        api: TestClient,
        acting: dict[str, str],
        engine: Engine,
        tenant_schema: str,
        practice: _Practice,
    ) -> None:
        _co_treating(api, acting, _SEE, practice.supervisees, _OTHER)
        _pair(api, acting)
        _pair(api, acting, sup=_SUP2, see=_OTHER)
        assert _opens(api, acting, _SUP2, practice.supervisees)
        note_id = _note(engine, tenant_schema, practice.supervisees, "intake")
        _signed(api, acting, note_id)
        assert _status(api, acting, _SUP2, note_id)["can_cosign"] is False
        cosign = api.post(f"/api/notes/{note_id}/cosign", json=_COSIGNER)
        assert cosign.status_code == 403, cosign.text
        assert _status(api, acting, _SEE, note_id)["state"] == "awaiting"
