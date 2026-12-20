# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A practice export loads into another Pablo practice, and nothing is lost on the way.

A synthetic practice (``pablo_export_practice``) is exported the way the
route exports it, and that ZIP is uploaded to a fresh practice through the
import API, previewed and applied. Then the two charts are compared: the same
clients, the same note content key for key, the same appointment times, the
same documents by SHA-256. A second upload of the same ZIP adds nothing, and
undo takes everything back out.

``PABLO_EXPORT_CAPTURE=<path>`` also writes the exported ZIP to ``<path>``;
that is how ``tests/fixtures/pablo_export/practice.zip`` was captured.

Run: ``make test-integration``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text

from tests_integration.database.pablo_export_practice import (
    ADMIN,
    COLLEAGUE,
    NAMES,
    SeededPractice,
    archive_members,
    practice_archive,
    seed_practice,
    storage_root,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured; testcontainers sets DATABASE_URL and DATABASE_BACKEND.",
)

os.environ.setdefault("ENVIRONMENT", "development")

EXPORTED_AT = datetime(2026, 12, 19, 14, 0, tzinfo=UTC)


def _fresh_schema(engine: Engine, prefix: str) -> str:
    from app.db.provisioning import create_practice_schema

    with engine.connect() as conn:
        conn.execute(text("SET search_path = practice, platform, public"))
        conn.commit()
    name = f"practice_test_{prefix}_{uuid.uuid4().hex[:10]}"
    create_practice_schema(engine, name)
    return name


def _drop(engine: Engine, schema: str) -> None:
    shutil.rmtree(storage_root(schema), ignore_errors=True)
    with engine.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        conn.commit()


@pytest.fixture(scope="module")
def source(engine: Engine) -> Iterator[SeededPractice]:
    schema = _fresh_schema(engine, "pablo_export_src")
    yield seed_practice(engine, schema)
    _drop(engine, schema)


@pytest.fixture(scope="module")
def exported(engine: Engine, source: SeededPractice) -> bytes:
    content = practice_archive(engine, source.schema, EXPORTED_AT)
    capture = os.environ.get("PABLO_EXPORT_CAPTURE")
    if capture:
        Path(capture).write_bytes(content)
    return content


def _store_class() -> type:
    from app.services.file_storage import LocalFileStorage, UploadTarget

    class ServerSideStore(LocalFileStorage):
        """The local store, minting the browser upload target an import never uses."""

        def make_upload_target(self, **_kw: Any) -> UploadTarget:
            return UploadTarget(url="https://storage.example.test/upload", method="PUT")

    return ServerSideStore


def _ServerSideStore() -> Any:  # noqa: N802 -- stands in for a class
    return _store_class()()


_IMPORTER = "2f6b9d14-8c3e-4a75-b0d2-6e1a9c7f3b58"
_PRACTICE_ID = f"pablo-export-test-{uuid.uuid4().hex[:8]}"


@pytest.fixture
def target(engine: Engine) -> Iterator[str]:
    """A fresh practice the importer owns, with nothing in it."""
    schema = _fresh_schema(engine, "pablo_export_dst")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO platform.practices (id, name, schema_name, owner_email,"
                " owner_user_id, product, status, is_active, created_at)"
                " VALUES (:i, 'Round Trip', :s, 'round-trip@example.com',"
                " CAST(:o AS uuid), 'pablo', 'active', true, now())"
            ),
            {"i": _PRACTICE_ID, "s": schema, "o": _IMPORTER},
        )
    yield schema
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM platform.practices WHERE id = :p"), {"p": _PRACTICE_ID})
    _drop(engine, schema)


@pytest.fixture
def client(target: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[TestClient]:
    from app.auth.service import (
        TenantContext,
        get_current_user,
        get_current_user_id,
        get_current_user_no_mfa,
        get_tenant_context,
        require_active_subscription,
        require_baa_acceptance,
    )
    from app.db import arm_current_user_id, get_db_session
    from app.main import app
    from app.models import User
    from app.settings import get_settings
    from fastapi.testclient import TestClient

    user = User(
        id=_IMPORTER,
        email="round-trip@example.com",
        name="Morgan Lee",
        created_at=datetime(2024, 1, 1, tzinfo=UTC),
        baa_accepted_at=datetime(2024, 1, 1, tzinfo=UTC),
        baa_version="2024-01-01",
    )
    monkeypatch.setattr(
        "app.db.middleware._resolve_schema_from_request", lambda _r: (target, "resolved")
    )
    monkeypatch.setattr("app.migration.jobs.archive_base", lambda: tmp_path / "archives")
    monkeypatch.setattr("app.routes.migration.archive_base", lambda: tmp_path / "archives")
    # Documents land in a local store, so they can be read back and hashed.
    monkeypatch.setenv("PATIENT_DOCUMENTS_GCS_BUCKET", str(storage_root(target)))
    monkeypatch.setattr(
        "app.services.file_storage.file_storage_from_settings", lambda _s: _ServerSideStore()
    )
    get_settings.cache_clear()

    def _ctx() -> TenantContext:
        arm_current_user_id(get_db_session(), _IMPORTER)
        return TenantContext(user_id=_IMPORTER, practice_id=_PRACTICE_ID, practice_schema=target)

    app.dependency_overrides[get_current_user_id] = lambda: _IMPORTER
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_current_user_no_mfa] = lambda: user
    app.dependency_overrides[require_active_subscription] = lambda: user
    app.dependency_overrides[require_baa_acceptance] = lambda: user
    app.dependency_overrides[get_tenant_context] = _ctx
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()


# --------------------------------------------------------------------------- helpers


def _upload(client: TestClient, archive: bytes) -> dict[str, Any]:
    resp = client.post(
        "/api/migration/runs",
        files={"file": ("practice-export.zip", archive, "application/zip")},
        data={"source": "pablo_export"},
    )
    assert resp.status_code == 202, resp.text
    body = client.get(f"/api/migration/runs/{resp.json()['id']}").json()
    assert body["state"] == "previewed", body.get("error")
    return dict(body)


def _apply(client: TestClient, run_id: str) -> dict[str, Any]:
    resp = client.post(f"/api/migration/runs/{run_id}/apply", json={})
    assert resp.status_code == 202, resp.text
    done = client.get(f"/api/migration/runs/{run_id}").json()
    assert done["state"] == "applied", done.get("error")
    return dict(done)


def _rows(engine: Engine, schema: str, user_id: str, sql: str) -> list[Any]:
    """Rows as ``user_id`` sees them, with their row policies armed."""
    with engine.connect() as conn:
        conn.execute(
            text("SELECT set_config('search_path', :p, true)"),
            {"p": f"{schema}, platform, public"},
        )
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": user_id})
        rows = list(conn.execute(text(sql)).all())
        conn.rollback()
    return rows


_CLIENTS = (
    "SELECT first_name, last_name, date_of_birth, email, phone, city, status FROM patients"
    " WHERE deleted_at IS NULL"
)
_NOTES = "SELECT note_type, content_edited, content FROM notes WHERE deleted_at IS NULL"
_APPOINTMENTS = "SELECT start_at, end_at, status FROM appointments"
# The source confirmed it on an assessment; here it is on the problem list.
_DIAGNOSES = (
    "SELECT determined_icd10 FROM diagnostic_assessments WHERE deleted_at IS NULL"
    " AND determined_icd10 IS NOT NULL UNION ALL SELECT icd10_code FROM patient_problems"
    " WHERE deleted_at IS NULL AND icd10_code IS NOT NULL"
)
_DOCUMENTS = "SELECT gcs_path FROM patient_documents WHERE deleted_at IS NULL"


def _chart(engine: Engine, schema: str, user_id: str) -> dict[str, Any]:
    """Everything the round trip promises to carry, in a form two practices can compare."""
    notes = [
        (kind, json.dumps({k: v for k, v in (edited or content).items() if k != "__source"}))
        for kind, edited, content in _rows(engine, schema, user_id, _NOTES)
    ]
    return {
        "clients": sorted(tuple(map(str, r)) for r in _rows(engine, schema, user_id, _CLIENTS)),
        "notes": sorted(notes),
        "appointments": sorted(tuple(r) for r in _rows(engine, schema, user_id, _APPOINTMENTS)),
        "diagnoses": sorted(r[0] for r in _rows(engine, schema, user_id, _DIAGNOSES)),
    }


def _document_hashes(engine: Engine, schema: str, user_id: str) -> list[str]:
    root = storage_root(schema)
    return sorted(
        hashlib.sha256((root / path).read_bytes()).hexdigest()
        for (path,) in _rows(engine, schema, user_id, _DOCUMENTS)
    )


# --------------------------------------------------------------------------- the journey


def test_a_practice_export_round_trips(
    client: TestClient, engine: Engine, source: SeededPractice, exported: bytes, target: str
) -> None:
    run = _upload(client, exported)
    preview = run["preview"]
    assert run["missing"] == [], "nothing to decide: every record is filed under its client"
    assert preview["authors"] == [NAMES[ADMIN], NAMES[COLLEAGUE]]
    assert {w["what"] for w in preview["cannot_land"]} >= {
        "intake_forms",
        "charges",
        "audit_log",
        "settings",
    }

    done = _apply(client, run["id"])
    counts = done["report"]["counts"]
    assert counts["contact"] == {"created": 3}
    assert counts["note"] == {"new": 3}
    assert counts["appointment"] == {"new": 4}
    assert counts["diagnosis"] == {"new": 1}
    assert counts["upload"] == {"new": 4}, done["report"]["not_landed"]
    # Nothing to propose from the notes, said so the screen stops waiting for it.
    assert done["report"]["chart_updates"]["checked"] == 0

    here = _chart(engine, target, _IMPORTER)
    assert here == _chart(engine, source.schema, ADMIN)
    # The uploaded file and each chart's statement, byte for byte.
    statements = {
        hashlib.sha256(data).hexdigest()
        for name, data in _chart_files(exported).items()
        if name.endswith(("statement.pdf", "release-of-information.pdf"))
    }
    assert set(_document_hashes(engine, target, _IMPORTER)) == statements

    # Who wrote each note travels with it.
    signers = _rows(
        engine,
        target,
        _IMPORTER,
        "SELECT content -> '__source' ->> 'signed_by' FROM notes WHERE deleted_at IS NULL",
    )
    assert sorted(str(s) for (s,) in signers) == sorted([NAMES[ADMIN], NAMES[COLLEAGUE], "None"])

    # The same archive again adds nothing.
    again = _upload(client, exported)
    assert {c["match_evidence"] for c in again["preview"]["clients"]} == {"ledger"}
    assert all(set(c) == {"unchanged"} for c in again["preview"]["counts"].values())
    second = _apply(client, again["id"])
    assert second["report"]["counts"]["note"] == {"unchanged": 3}
    assert _chart(engine, target, _IMPORTER) == here

    # Undo takes back everything the first run added.
    undone = client.post(f"/api/migration/runs/{run['id']}/undo", json={"include_edited": False})
    assert undone.status_code == 200, undone.text
    assert undone.json()["report"]["undo"]["kept"] == []
    assert _chart(engine, target, _IMPORTER) == {
        "clients": [],
        "notes": [],
        "appointments": [],
        "diagnoses": [],
    }
    assert _document_hashes(engine, target, _IMPORTER) == []
    sessions = _rows(
        engine, target, _IMPORTER, "SELECT count(*) FROM therapy_sessions WHERE deleted_at IS NULL"
    )
    assert sessions[0][0] == 0


def _as_admin(engine: Engine, schema: str, sql: str, **params: Any) -> None:
    """One edit to the source practice, made as its administrator."""
    with engine.begin() as conn:
        conn.execute(
            text("SELECT set_config('search_path', :p, true)"),
            {"p": f"{schema}, platform, public"},
        )
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": ADMIN})
        assert conn.execute(text(sql), params).rowcount == 1, sql


def _count(engine: Engine, schema: str, table: str) -> int:
    sql = f"SELECT count(*) FROM {table} WHERE deleted_at IS NULL"  # noqa: S608 -- fixed names
    return int(_rows(engine, schema, _IMPORTER, sql)[0][0])


@pytest.fixture
def changing_source(engine: Engine) -> Iterator[SeededPractice]:
    """A source practice of its own, for a test that edits it."""
    schema = _fresh_schema(engine, "pablo_export_chg")
    yield seed_practice(engine, schema)
    _drop(engine, schema)


def test_a_later_export_never_lands_a_record_twice_or_a_draft_at_all(
    client: TestClient, engine: Engine, changing_source: SeededPractice, target: str
) -> None:
    src = changing_source
    _as_admin(
        engine,
        src.schema,
        "UPDATE notes SET finalized_at = NULL WHERE id = CAST(:n AS uuid)",
        n=src.ids["ada:narrative"],
    )
    first = _upload(client, practice_archive(engine, src.schema, EXPORTED_AT))
    behind = {w["what"]: w["count"] for w in first["preview"]["cannot_land"]}
    assert behind["unsigned_drafts"] == 1
    done = _apply(client, first["id"])
    assert done["report"]["counts"]["note"] == {"new": 2}
    signed_at = _rows(
        engine, target, _IMPORTER, "SELECT count(*) FROM notes WHERE finalized_at IS NULL"
    )
    assert signed_at[0][0] == 0, "a draft never lands, so nothing here is signed by invention"
    notes, sessions = _count(engine, target, "notes"), _count(engine, target, "therapy_sessions")
    assert (notes, sessions) == (2, 2)

    _as_admin(
        engine,
        src.schema,
        "UPDATE notes SET content_edited = jsonb_build_object('note', 'Revised.')"
        " WHERE id = CAST(:n AS uuid)",
        n=src.ids["ada:soap"],
    )
    _as_admin(
        engine,
        src.schema,
        "UPDATE appointments SET status = 'completed' WHERE id = CAST(:a AS uuid)",
        a=src.ids["ada:upcoming"],
    )
    later = _upload(client, practice_archive(engine, src.schema, EXPORTED_AT))
    assert later["preview"]["counts"]["note"]["changed"] == 1
    assert later["preview"]["counts"]["appointment"]["changed"] == 1
    report = _apply(client, later["id"])["report"]
    assert report["counts"]["note"] == {"unchanged": 1, "conflict": 1}
    assert report["counts"]["appointment"] == {"unchanged": 3, "conflict": 1}
    tail = "not updated in this version"
    not_updated = {m["key"] for m in report["not_landed"] if m["reason"].endswith(tail)}
    assert not_updated == {
        f"note:{src.ids['ada:soap']}",
        f"appointment:{src.ids['ada:upcoming']}",
    }
    assert (_count(engine, target, "notes"), _count(engine, target, "therapy_sessions")) == (2, 2)
    statuses = _rows(engine, target, _IMPORTER, "SELECT status FROM appointments")
    assert sorted(s for (s,) in statuses) == ["cancelled", "completed", "completed", "confirmed"]


def _chart_files(exported: bytes) -> dict[str, bytes]:
    """Every file inside every chart archive in the practice archive."""
    out: dict[str, bytes] = {}
    for name, data in archive_members(exported).items():
        if name.endswith(".zip"):
            out.update({f"{name}/{k}": v for k, v in archive_members(data).items()})
    return out
