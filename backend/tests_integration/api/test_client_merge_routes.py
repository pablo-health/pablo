# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Merge and undo through the real routes, under row-level security, role by role.

One practice: its owner (who treats nobody), an admin, clinicians A and B, a
co-treating clinician C on both records, and an outsider with no grant. Each
test makes its own pair of A's and B's clients, so nothing carries over.

What each test would catch: a role that may merge refused, or one that may not
let through; an undo open to anyone but the owner; a merge without the typed
last name; a pending record merged; a merged-away chart that 200s, restores, or
shows in the archived list; a chart's merges listed, or its read audited, for a
client outside the practice; and a name in the audit rows.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from tests_integration.api.conftest import acting_as
from tests_integration.api.test_coverage import _scoped

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

os.environ.setdefault("ENVIRONMENT", "development")

_OWNER, _ADMIN, _A, _B, _C, _OUT = (str(uuid.uuid4()) for _ in range(6))
_CLINICIANS = {
    _OWNER: ("merge-owner@example.com", "Dana Owner"),
    _ADMIN: ("merge-admin@example.com", "Erin Admin"),
    _A: ("merge-a@example.com", "Avery Ashworth"),
    _B: ("merge-b@example.com", "Blair Bose"),
    _C: ("merge-c@example.com", "Casey Cho"),
    _OUT: ("merge-out@example.com", "Ola Outlander"),
}
#: The owner of another practice, who holds MERGE there and nothing here.
_RIVAL = str(uuid.uuid4())
_RIVALS = {_RIVAL: ("merge-rival@example.com", "Riley Rival")}


@pytest.fixture(scope="module")
def tenant_schema(engine: Engine) -> Iterator[str]:
    yield from _practice(engine, _OWNER, _CLINICIANS)


@pytest.fixture(scope="module")
def rival_schema(engine: Engine) -> Iterator[str]:
    yield from _practice(engine, _RIVAL, _RIVALS)


def _practice(engine: Engine, owner: str, clinicians: dict[str, tuple[str, str]]) -> Iterator[str]:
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
                name="Merges",
                schema_name=schema,
                owner_email=clinicians[owner][0],
                owner_user_id=owner,
                created_at=now,
            )
        )
        for user_id, (email, name) in clinicians.items():
            session.add(PlatformUserRow(id=user_id, email=email, name=name, created_at=now))
            session.add(
                EmailTenantMappingRow(
                    email=email, tenant_id=practice_id, practice_id=practice_id, created_at=now
                )
            )
        session.commit()
    if _ADMIN in clinicians:
        with engine.begin() as conn:
            _scoped(conn, schema, owner)
            conn.execute(
                text(
                    "INSERT INTO practice_admins (user_id, granted_by, granted_at)"
                    " VALUES (CAST(:u AS uuid), CAST(:o AS uuid), now())"
                ),
                {"u": _ADMIN, "o": owner},
            )
    yield schema
    with OrmSession(engine) as session:
        for user_id, (email, _name) in clinicians.items():
            session.query(EmailTenantMappingRow).filter_by(email=email).delete()
            session.query(PlatformUserRow).filter_by(id=user_id).delete()
        session.query(PracticeRow).filter_by(id=practice_id).delete()
        session.commit()
    with engine.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        conn.commit()


def _client(
    engine: Engine, schema: str, primary: str, *, created: str, status: str = "active"
) -> str:
    pid = str(uuid.uuid4())
    with engine.begin() as conn:
        _scoped(conn, schema, primary)
        conn.execute(
            text(
                "INSERT INTO patients (id, first_name, last_name, first_name_lower,"
                " last_name_lower, status, session_count, created_at, updated_at)"
                " VALUES (CAST(:p AS uuid), 'Xan', 'Client', 'xan', 'client', :st, 0,"
                " CAST(:c AS timestamptz), now())"
            ),
            {"p": pid, "c": created, "st": status},
        )
        for user, role in ((primary, "primary"), (_C, "co_treating")):
            _scoped(conn, schema, user)
            conn.execute(
                text(
                    "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role)"
                    " VALUES (CAST(:p AS uuid), :u, :u, :r)"
                ),
                {"p": pid, "u": user, "r": role},
            )
    return pid


@pytest.fixture
def pair(engine: Engine, tenant_schema: str) -> tuple[str, str]:
    """An older client of A's and a newer one of B's."""
    return (
        _client(engine, tenant_schema, _A, created="2025-01-01T00:00:00Z"),
        _client(engine, tenant_schema, _B, created="2026-06-01T00:00:00Z"),
    )


def _merge(api: TestClient, x: str, y: str, last_name: str = "client") -> tuple[int, dict]:
    response = api.post(
        f"/api/patients/{y}/merge",
        json={"other_id": x, "confirm_same_person": True, "confirm_last_name": last_name},
    )
    return response.status_code, response.json()


def _grant(engine: Engine, schema: str, user: str, pid: str, role: str) -> None:
    with engine.begin() as conn:
        _scoped(conn, schema, user)
        conn.execute(
            text(
                "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role)"
                " VALUES (CAST(:p AS uuid), :u, :u, :r)"
            ),
            {"p": pid, "u": user, "r": role},
        )


@pytest.mark.parametrize(
    ("who", "status"),
    [(_OWNER, 200), (_ADMIN, 200), (_A, 403), (_C, 403), (_OUT, 404)],
)
def test_preview_role_matrix(
    api: TestClient,
    acting: dict[str, str],
    engine: Engine,
    tenant_schema: str,
    pair: tuple[str, str],
    who: str,
    status: int,
) -> None:
    if who == _A:  # primary on one record, co-treating on the other
        _grant(engine, tenant_schema, _A, pair[1], "co_treating")
    acting["id"] = who
    response = api.get(f"/api/patients/{pair[1]}/merge-preview", params={"other": pair[0]})
    assert response.status_code == status, response.text
    if status == 403:
        assert response.json()["error"]["code"] == "CLINICIAN_ROLE_FORBIDS"
    if status == 200:
        assert response.json()["survivor_id"] == pair[0]


def test_primary_on_both_may_merge(
    api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
) -> None:
    x = _client(engine, tenant_schema, _A, created="2025-01-01T00:00:00Z")
    y = _client(engine, tenant_schema, _A, created="2026-01-01T00:00:00Z")
    acting["id"] = _A
    status, body = _merge(api, x, y)
    assert status == 200, body
    assert body["survivor_id"] == x


@pytest.mark.parametrize(("who", "status"), [(_A, 403), (_C, 403), (_OUT, 404)])
def test_merge_refused_without_merge_on_both(
    api: TestClient,
    acting: dict[str, str],
    engine: Engine,
    tenant_schema: str,
    pair: tuple[str, str],
    who: str,
    status: int,
) -> None:
    if who == _A:
        _grant(engine, tenant_schema, _A, pair[1], "co_treating")
    acting["id"] = who
    assert _merge(api, *pair)[0] == status


def _hyphen_misplaced(pid: str) -> str:
    hexes = pid.replace("-", "")
    return f"{hexes[:-1]}-{hexes[-1]}"


@pytest.mark.parametrize(
    "malform",
    [
        lambda _: "not-a-uuid",
        lambda pid: f"urn:uuid:{pid}",
        lambda pid: "{{" + pid.replace("-", "") + "}}",
        _hyphen_misplaced,
    ],
    ids=["not-a-uuid", "urn", "braces", "hyphen"],
)
def test_an_owner_sending_a_malformed_id_gets_not_found(
    api: TestClient,
    acting: dict[str, str],
    pair: tuple[str, str],
    malform: Callable[[str], str],
) -> None:
    """Forms ``uuid.UUID`` accepts but the uuid cast rejects are a 404, not a 500."""
    x, y = pair
    bad = malform(x)
    acting["id"] = _OWNER
    preview = api.get(f"/api/patients/{bad}/merge-preview", params={"other": y})
    assert preview.status_code == 404, preview.text
    preview = api.get(f"/api/patients/{y}/merge-preview", params={"other": bad})
    assert preview.status_code == 404, preview.text
    assert _merge(api, bad, y)[0] == 404


@pytest.mark.parametrize("typed", ["Clinet", "", "  "])
def test_wrong_last_name_is_422_naming_the_field(
    api: TestClient, acting: dict[str, str], pair: tuple[str, str], typed: str
) -> None:
    acting["id"] = _OWNER
    status, body = _merge(api, *pair, last_name=typed)
    assert status == 422, body
    assert "confirm_last_name" in repr(body)
    # Nothing was merged: a correct confirmation still goes through.
    assert _merge(api, *pair, last_name="  CLIENT ")[0] == 200


def test_pending_record_is_refused(
    api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
) -> None:
    x = _client(engine, tenant_schema, _A, created="2025-01-01T00:00:00Z")
    y = _client(engine, tenant_schema, _B, created="2026-01-01T00:00:00Z", status="pending")
    acting["id"] = _OWNER
    status, body = _merge(api, x, y)
    assert status == 409, body
    assert body["error"]["code"] == "MERGE_PENDING_RECORD"


def test_merged_away_chart_points_at_the_survivor_and_undo_is_owner_only(
    api: TestClient,
    acting: dict[str, str],
    engine: Engine,
    tenant_schema: str,
    pair: tuple[str, str],
) -> None:
    x, y = pair
    acting["id"] = _OWNER
    status, body = _merge(api, x, y)
    assert status == 200, body
    merge_id = body["merge_id"]

    acting["id"] = _A
    gone = api.get(f"/api/patients/{y}")
    assert gone.status_code == 404
    assert gone.json()["error"]["details"]["merged_into_id"] == x
    assert api.post(f"/api/patients/{y}/restore").status_code == 409
    archived = api.get("/api/patients", params={"include_deleted": "recent"})
    assert y not in archived.text
    history = api.get(f"/api/patients/{x}/merges").json()
    assert [m["merge_id"] for m in history] == [merge_id]
    acting["id"] = _OUT
    assert api.get(f"/api/patients/{x}/merges").status_code == 404
    assert api.get(f"/api/patient-merges/{merge_id}/undo-preview").status_code == 403

    for who in (_ADMIN, _A):
        acting["id"] = who
        assert api.post(f"/api/patient-merges/{merge_id}/undo").status_code == 403
    acting["id"] = _OWNER
    assert api.get(f"/api/patient-merges/{merge_id}/undo-preview").status_code == 200
    undone = api.post(f"/api/patient-merges/{merge_id}/undo")
    assert undone.status_code == 200, undone.text
    acting["id"] = _B
    assert api.get(f"/api/patients/{y}").status_code == 200

    for pid in (x, y):
        for action in ("client_merged", "client_merge_undone"):
            rows = _audit(engine, tenant_schema, action, pid)
            assert rows, f"no {action} on {pid}"
            flat = repr(rows)
            for email, name in _CLINICIANS.values():
                assert email not in flat
                assert all(part not in flat for part in name.split())
            assert "Xan" not in flat


def _card_and_history(
    engine: Engine, schema: str, user: str, pid: str, last4: str, story: str
) -> None:
    with engine.begin() as conn:
        _scoped(conn, schema, user)
        conn.execute(
            text(
                "INSERT INTO patient_payment_methods (id, patient_id, stripe_customer_id,"
                " card_brand, card_last4, created_by_user_id, created_at)"
                " VALUES (:id, CAST(:p AS uuid), 'cus_x', 'visa', :l4, :u, now())"
            ),
            {"id": f"pm_{uuid.uuid4().hex}", "p": pid, "l4": last4, "u": user},
        )
        conn.execute(
            text(
                "INSERT INTO patient_chart_history (id, patient_id, field_key, text,"
                " updated_at) VALUES (gen_random_uuid(), CAST(:p AS uuid),"
                " 'hospitalizations', :t, now())"
            ),
            {"p": pid, "t": story},
        )


def test_preview_shows_both_cards_and_texts_to_a_clinician_on_both(
    api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
) -> None:
    x = _client(engine, tenant_schema, _A, created="2025-01-01T00:00:00Z")
    y = _client(engine, tenant_schema, _A, created="2026-06-01T00:00:00Z")
    _card_and_history(engine, tenant_schema, _A, x, "4242", "Older")
    _card_and_history(engine, tenant_schema, _A, y, "1881", "Newer")
    acting["id"] = _A
    response = api.get(f"/api/patients/{y}/merge-preview", params={"other": x})
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["cards"] == {
        x: {"brand": "visa", "last4": "4242"},
        y: {"brand": "visa", "last4": "1881"},
    }
    assert preview["conflicts"]["card"] is True
    assert preview["conflicts"]["chart_history"] == [
        {
            "key": "hospitalizations",
            "label": "Hospitalizations and programs",
            "survivor": "Older",
            "merged": "Newer",
        }
    ]


@pytest.mark.parametrize(
    ("who", "granted_older"), [(_OWNER, False), (_ADMIN, False), (_ADMIN, True)]
)
def test_preview_shows_text_and_card_only_where_the_caller_holds_a_role(
    api: TestClient,
    acting: dict[str, str],
    engine: Engine,
    tenant_schema: str,
    pair: tuple[str, str],
    who: str,
    granted_older: bool,
) -> None:
    """Merging does not grant reading: chart-history text is the chart's, by grant only."""
    x, y = pair
    _card_and_history(engine, tenant_schema, _A, x, "4242", "SECRET-OLD")
    _card_and_history(engine, tenant_schema, _B, y, "1881", "SECRET-NEW")
    if granted_older:
        _grant(engine, tenant_schema, who, x, "co_treating")
    acting["id"] = who
    assert api.get(f"/api/patients/{y}/chart-history").status_code == 404
    response = api.get(f"/api/patients/{y}/merge-preview", params={"other": x})
    assert response.status_code == 200, response.text
    preview = response.json()
    assert "SECRET-NEW" not in response.text
    assert "1881" not in response.text
    assert preview["conflicts"]["card"] is True
    row = {"key": "hospitalizations", "label": "Hospitalizations and programs"}
    if granted_older:
        assert preview["cards"] == {x: {"brand": "visa", "last4": "4242"}}
        assert preview["conflicts"]["chart_history"] == [{**row, "survivor": "SECRET-OLD"}]
    else:
        assert preview["cards"] == {}
        assert preview["conflicts"]["chart_history"] == [row]


def test_undo_preview_names_a_field_edited_since(
    api: TestClient,
    acting: dict[str, str],
    engine: Engine,
    tenant_schema: str,
    pair: tuple[str, str],
) -> None:
    acting["id"] = _OWNER
    status, body = _merge(api, *pair)
    assert status == 200, body
    with engine.begin() as conn:
        _scoped(conn, tenant_schema, _A)
        conn.execute(
            text("UPDATE patients SET pronouns = 'they/them' WHERE id = CAST(:p AS uuid)"),
            {"p": pair[0]},
        )
    preview = api.get(f"/api/patient-merges/{body['merge_id']}/undo-preview")
    assert preview.status_code == 200, preview.text
    assert preview.json()["kept_edits"] == ["pronouns"]


def test_undo_until_is_null_once_the_window_has_passed(
    api: TestClient,
    acting: dict[str, str],
    engine: Engine,
    tenant_schema: str,
    pair: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    acting["id"] = _OWNER
    status, body = _merge(api, *pair)
    assert status == 200, body
    [open_merge] = api.get(f"/api/patients/{pair[0]}/merges").json()
    assert open_merge["undo_until"] is not None
    later = datetime.now(UTC) + timedelta(days=31)
    monkeypatch.setattr("app.routes.client_merge.utc_now", lambda: later)
    [closed] = api.get(f"/api/patients/{pair[0]}/merges").json()
    assert closed["state"] == "done"
    assert closed["undo_until"] is None


def test_merges_of_a_client_outside_the_practice_is_404_and_not_audited(
    api: TestClient,
    acting: dict[str, str],
    engine: Engine,
    tenant_schema: str,
    rival_schema: str,
    pair: tuple[str, str],
    fastapi_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, y = pair
    acting["id"] = _OWNER
    status, body = _merge(api, x, y)
    assert status == 200, body
    made_up = str(uuid.uuid4())
    # The owner treats neither client and still sees the merge; a made-up id is a 404.
    assert [m["merge_id"] for m in api.get(f"/api/patients/{x}/merges").json()] == [
        body["merge_id"]
    ]
    missing = api.get(f"/api/patients/{made_up}/merges")
    assert missing.status_code == 404, missing.text

    rival = acting_as(fastapi_app, monkeypatch, rival_schema, _RIVALS, _RIVAL)
    next(rival)
    try:
        for pid in (x, y, made_up):
            foreign = api.get(f"/api/patients/{pid}/merges")
            assert foreign.status_code == 404, foreign.text
            assert foreign.json()["error"]["details"] == {"patient_id": pid}
        merge_id = body["merge_id"]
        assert api.get(f"/api/patient-merges/{merge_id}/undo-preview").status_code == 404
        assert api.post(f"/api/patient-merges/{merge_id}/undo").status_code == 404
    finally:
        rival.close()

    for pid in (x, y, made_up):
        assert _audit(engine, rival_schema, "patient_viewed", pid, as_user=_RIVAL) == []
    assert _audit(engine, tenant_schema, "patient_viewed", made_up) == []


def _audit(
    engine: Engine, schema: str, action: str, pid: str, *, as_user: str = _OWNER
) -> list[dict]:
    with engine.begin() as conn:
        _scoped(conn, schema, as_user)
        rows = conn.execute(
            text(
                "SELECT user_id, changes FROM audit_logs"
                " WHERE action = :a AND patient_id = CAST(:p AS uuid)"
            ),
            {"a": action, "p": pid},
        ).mappings()
        return [dict(row) for row in rows]
