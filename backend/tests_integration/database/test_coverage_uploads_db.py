# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Kept coverage CSV uploads on real Postgres: keep, list, re-import, delete, expire.

The routes run as clinician A on an armed tenant session; storage is the real
local-filesystem provider over a temporary folder.

Run: ``make test-integration``.
"""

from __future__ import annotations

import logging
import os
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from app.api_errors import register_exception_handlers
from app.auth.service import (
    TenantContext,
    get_tenant_context,
    require_active_subscription,
    require_baa_acceptance,
)
from app.db import get_db_session
from app.db.coverage_upload_models import CoverageUploadRow
from app.migration.readers.coverage_csv import COLUMNS
from app.models.audit import AuditAction
from app.repositories import (
    get_patient_coverage_repository,
    get_patient_repository,
    get_payer_repository,
)
from app.repositories.audit import InMemoryAuditRepository
from app.repositories.postgres.coverage import (
    PostgresPatientCoverageRepository,
    PostgresPayerRepository,
)
from app.repositories.postgres.patient import PostgresPatientRepository
from app.routes import coverage_import
from app.routes.users import require_practice_admin
from app.services import AuditService, get_audit_service
from app.services.coverage_uploads import CoverageUploadStore, expire_uploads
from app.services.file_storage import LocalFileStorage
from app.utcnow import utc_now
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text, update
from sqlalchemy.orm import Session as OrmSession
from tests.user_fakes import clinician

from tests_integration.database.test_coverage_import_db import (  # noqa: F401 — fixtures, used by name
    _CLINICIAN_A,
    _client,
    as_clinician,
    tenant,
)

if TYPE_CHECKING:
    from sqlalchemy import Engine
    from sqlalchemy.orm import Session

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_URL = "/api/patients/coverage/import"
_MEMBER_ID = "W77700011"


def _csv(*, dob_header: str = "Date of Birth") -> bytes:
    header = [dob_header if c == "Date of Birth" else c for c in COLUMNS]
    values = {
        "First Name": "Ada",
        "Last Name": "Lovelace",
        "Date of Birth": "1990-01-31",
        "Payer Name": "Aetna",
        "Member ID": _MEMBER_ID,
    }
    row = [values.get(c, "") for c in COLUMNS]
    return "\r\n".join([",".join(header), ",".join(row)]).encode()


@pytest.fixture
def harness(
    as_clinician: Any,  # noqa: F811
    tenant: str,  # noqa: F811
    tmp_path: Path,
    engine: Engine,
) -> dict[str, Any]:
    session: Session = as_clinician(_CLINICIAN_A)
    patient_id = _client(session, _CLINICIAN_A, "Ada", "Lovelace", "1990-01-31")

    def open_session() -> Session:
        own = OrmSession(bind=engine)
        own.execute(text(f"SET search_path = {tenant}, platform, public"))
        return own

    store = CoverageUploadStore(
        session=session,
        open_session=open_session,
        storage=LocalFileStorage(),
        bucket=str(tmp_path),
        prefix=tenant,
        retention_days=30,
    )
    audit_repo = InMemoryAuditRepository()
    user = clinician(_CLINICIAN_A, "owner@example.com")

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(coverage_import.router)
    app.dependency_overrides[require_active_subscription] = lambda: user
    app.dependency_overrides[require_baa_acceptance] = lambda: user
    # Who may do this is pinned in the unit tests, against the real check.
    app.dependency_overrides[require_practice_admin] = lambda: None
    app.dependency_overrides[get_tenant_context] = lambda: TenantContext(
        user_id=_CLINICIAN_A, practice_id="practice-1", practice_schema=tenant
    )
    app.dependency_overrides[get_db_session] = lambda: session
    app.dependency_overrides[coverage_import.get_coverage_upload_store] = lambda: store
    app.dependency_overrides[get_patient_repository] = lambda: PostgresPatientRepository(session)
    app.dependency_overrides[get_payer_repository] = lambda: PostgresPayerRepository(session)
    app.dependency_overrides[get_patient_coverage_repository] = lambda: (
        PostgresPatientCoverageRepository(session)
    )
    app.dependency_overrides[get_audit_service] = lambda: AuditService(audit_repo)
    return {
        "client": TestClient(app),
        "session": session,
        "store": store,
        "bucket": tmp_path,
        "audit": audit_repo,
        "patient_id": patient_id,
    }


def _upload(harness: dict[str, Any], body: bytes) -> Any:
    files = {"file": ("plans.csv", body, "text/csv")}
    return harness["client"].post(_URL, files=files)


def _only_upload(harness: dict[str, Any]) -> dict[str, Any]:
    (upload,) = harness["client"].get(f"{_URL}/uploads").json()
    return dict(upload)


def _object(harness: dict[str, Any], upload_id: str) -> Path:
    row = harness["session"].get(CoverageUploadRow, upload_id)
    return Path(harness["bucket"]) / row.object_name


def _actions(harness: dict[str, Any]) -> list[tuple[str, str]]:
    entries = harness["audit"].list_for_user(_CLINICIAN_A)
    return [(e.action, e.resource_id) for e in reversed(entries)]


def test_an_upload_is_kept_listed_and_its_import_names_it(harness: dict[str, Any]) -> None:
    resp = _upload(harness, _csv())
    assert resp.status_code == 200
    assert resp.json()["created"] == 1

    upload = _only_upload(harness)
    assert upload["file_name"] == "plans.csv"
    assert (upload["rows_imported"], upload["rows_needing_look"]) == (1, 0)
    assert upload["deleted_at"] is None
    assert _object(harness, upload["id"]).read_bytes() == _csv()
    assert _object(harness, upload["id"]).parent.name == "coverage-imports"
    imported = [
        e
        for e in harness["audit"].list_for_user(_CLINICIAN_A)
        if e.action == AuditAction.CLIENTS_COVERAGE_IMPORTED
    ]
    assert imported[0].changes["upload_id"] == upload["id"]
    assert (AuditAction.CLIENTS_COVERAGE_UPLOADS_LISTED, "list") in _actions(harness)


def test_a_reimport_with_a_mapping_lands_what_a_corrected_file_would(
    harness: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    bad = _upload(harness, _csv(dob_header="DOB"))
    assert bad.status_code == 400
    upload = _only_upload(harness)
    assert upload["file_problem"] == "The header row is missing: Date of Birth."

    resp = harness["client"].post(
        f"{_URL}/uploads/{upload['id']}/import",
        json={"column_mapping": {"DOB": "Date of Birth"}},
    )
    assert resp.status_code == 200
    assert resp.json()["created"] == 1
    assert (AuditAction.CLIENTS_COVERAGE_UPLOAD_READ, upload["id"]) in _actions(harness)
    after = _only_upload(harness)
    assert (after["rows_imported"], after["file_problem"]) == (1, None)

    # The corrected file changes nothing: the mapped import wrote the same plan.
    corrected = _upload(harness, _csv())
    assert (corrected.json()["created"], corrected.json()["unchanged"]) == (0, 1)
    (plan,) = PostgresPatientCoverageRepository(harness["session"]).list_by_patient(
        harness["patient_id"]
    )
    assert plan.member_id == _MEMBER_ID
    assert _MEMBER_ID not in caplog.text
    assert "Lovelace" not in caplog.text


def test_delete_now_removes_the_file_and_a_reimport_then_conflicts(
    harness: dict[str, Any],
) -> None:
    _upload(harness, _csv())
    upload_id = _only_upload(harness)["id"]
    kept = _object(harness, upload_id)

    assert harness["client"].delete(f"{_URL}/uploads/{upload_id}").status_code == 204
    assert not kept.exists()
    assert _only_upload(harness)["deleted_at"] is not None
    assert (AuditAction.CLIENTS_COVERAGE_UPLOAD_DELETED, upload_id) in _actions(harness)
    # A second delete is a no-op, and the file can no longer be read.
    assert harness["client"].delete(f"{_URL}/uploads/{upload_id}").status_code == 204
    again = harness["client"].post(f"{_URL}/uploads/{upload_id}/import", json={})
    assert again.status_code == 409
    assert (AuditAction.CLIENTS_COVERAGE_UPLOAD_READ, upload_id) not in _actions(harness)


def test_an_unknown_upload_is_not_found(harness: dict[str, Any]) -> None:
    unknown = "00000000-0000-4000-8000-000000000000"
    assert harness["client"].delete(f"{_URL}/uploads/{unknown}").status_code == 404
    resp = harness["client"].post(f"{_URL}/uploads/{unknown}/import", json={})
    assert resp.status_code == 404


def test_no_route_returns_the_bytes(harness: dict[str, Any]) -> None:
    _upload(harness, _csv())
    listed = harness["client"].get(f"{_URL}/uploads")
    assert _MEMBER_ID not in listed.text
    gets = {
        route.path  # type: ignore[attr-defined]
        for route in coverage_import.router.routes
        if "GET" in route.methods  # type: ignore[attr-defined]
    }
    assert gets == {f"{_URL}/template", f"{_URL}/uploads"}


def _backdate(session: Session, upload_id: str) -> None:
    session.execute(
        update(CoverageUploadRow)
        .where(CoverageUploadRow.id == upload_id)
        .values(delete_after=utc_now() - timedelta(minutes=1))
    )
    session.flush()


def test_expiry_deletes_only_what_is_past_its_date(harness: dict[str, Any]) -> None:
    _upload(harness, _csv())
    _upload(harness, _csv())
    old, fresh = (u["id"] for u in harness["client"].get(f"{_URL}/uploads").json())
    _backdate(harness["session"], old)
    # Already gone from storage: the job still stamps the row.
    _object(harness, old).unlink()

    store = harness["store"]
    assert expire_uploads(store.session, store.storage, store.bucket, utc_now(), 100) == 1
    rows = {u["id"]: u for u in harness["client"].get(f"{_URL}/uploads").json()}
    assert rows[old]["deleted_at"] is not None
    assert rows[fresh]["deleted_at"] is None
    assert _object(harness, fresh).exists()
    resp = harness["client"].post(f"{_URL}/uploads/{old}/import", json={})
    assert resp.status_code == 409


def test_an_expired_upload_not_yet_swept_cannot_be_reimported(harness: dict[str, Any]) -> None:
    _upload(harness, _csv())
    upload_id = _only_upload(harness)["id"]
    _backdate(harness["session"], upload_id)
    resp = harness["client"].post(f"{_URL}/uploads/{upload_id}/import", json={})
    assert resp.status_code == 409
    assert _object(harness, upload_id).exists()
    # Deleting it now does not wait for the job.
    assert harness["client"].delete(f"{_URL}/uploads/{upload_id}").status_code == 204
    assert not _object(harness, upload_id).exists()


def test_the_job_skips_a_row_a_reimport_holds(
    harness: dict[str, Any],
    as_clinician: Any,  # noqa: F811
) -> None:
    _upload(harness, _csv())
    upload_id = _only_upload(harness)["id"]
    _backdate(harness["session"], upload_id)
    harness["session"].commit()
    # The re-import's lock: the row read FOR UPDATE, its transaction still open.
    assert harness["store"]._locked(upload_id) is not None

    job = as_clinician(_CLINICIAN_A)
    store = harness["store"]
    assert expire_uploads(job, store.storage, store.bucket, utc_now(), 100) == 0
    job.rollback()
    assert _object(harness, upload_id).exists()


def test_the_daily_job_expires_a_practice_in_its_own_session(
    harness: dict[str, Any],
    tenant: str,  # noqa: F811
) -> None:
    from app.jobs.coverage_upload_expiry import expire_tenant

    _upload(harness, _csv())
    upload_id = _only_upload(harness)["id"]
    _backdate(harness["session"], upload_id)
    harness["session"].commit()

    store = harness["store"]
    assert expire_tenant(tenant, store.storage, store.bucket, limit=10) == 1
    assert not _object(harness, upload_id).exists()
    assert _only_upload(harness)["deleted_at"] is not None


def test_the_row_decides_a_file_is_gone_even_if_storage_still_has_it(
    harness: dict[str, Any],
) -> None:
    _upload(harness, _csv())
    upload_id = _only_upload(harness)["id"]
    harness["session"].execute(
        update(CoverageUploadRow)
        .where(CoverageUploadRow.id == upload_id)
        .values(deleted_at=utc_now())
    )
    assert _object(harness, upload_id).exists()

    resp = harness["client"].post(f"{_URL}/uploads/{upload_id}/import", json={})

    assert resp.status_code == 409


def _boom(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError("failed mid-request")


def test_a_request_that_fails_after_keeping_leaves_a_row_that_expires_the_file(
    harness: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(coverage_import, "import_coverage", _boom)
    with pytest.raises(RuntimeError):
        _upload(harness, _csv())
    harness["session"].rollback()  # what the request middleware does on an exception

    upload_id = _only_upload(harness)["id"]
    assert _object(harness, upload_id).exists()
    _backdate(harness["session"], upload_id)
    store = harness["store"]
    assert expire_uploads(harness["session"], store.storage, store.bucket, utc_now(), 10) == 1
    assert not _object(harness, upload_id).exists()


def test_a_file_that_never_reached_storage_reads_as_deleted(
    harness: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(harness["store"].storage, "upload_bytes", _boom)
    with pytest.raises(RuntimeError):
        _upload(harness, _csv())
    harness["session"].rollback()

    upload_id = _only_upload(harness)["id"]
    resp = harness["client"].post(f"{_URL}/uploads/{upload_id}/import", json={})

    assert resp.status_code == 409
