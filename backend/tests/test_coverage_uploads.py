# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The kept coverage uploads with no database: what is kept, and the expiry job's run.

Reading, deleting and expiring kept files run on Postgres in
``tests_integration/database/test_coverage_uploads_db.py``.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from app.auth.service import TenantContext
from app.jobs import coverage_upload_expiry
from app.routes.coverage_import import get_coverage_upload_store
from app.services.coverage_uploads import CoverageUploadStore
from app.services.file_storage import LocalFileStorage
from app.utcnow import utc_now

if TYPE_CHECKING:
    from pathlib import Path


def _store(tmp_path: Path, own: Any = None, retention_days: int = 30) -> CoverageUploadStore:
    return CoverageUploadStore(
        session=MagicMock(),
        open_session=lambda: own if own is not None else MagicMock(),
        storage=LocalFileStorage(),
        bucket=str(tmp_path),
        prefix="practice_x",
        retention_days=retention_days,
    )


def _kept_files(tmp_path: Path) -> list[Path]:
    return [p for p in tmp_path.rglob("*") if p.is_file()]


def test_a_kept_file_sits_in_the_practice_folder_until_its_date(tmp_path: Path) -> None:
    now = utc_now()
    own = MagicMock()
    _store(tmp_path, own).keep(user_id="u-1", file_name="plans.csv", data=b"a,b", now=now)

    (row,) = own.add.call_args.args
    assert (row.delete_after - now).days == 30
    own.commit.assert_called_once()
    (kept,) = _kept_files(tmp_path)
    assert kept.relative_to(tmp_path).parts[:2] == ("practice_x", "coverage-imports")
    assert kept.read_bytes() == b"a,b"


def test_a_retention_of_zero_keeps_nothing(tmp_path: Path) -> None:
    own = MagicMock()
    store = _store(tmp_path, own, retention_days=0)

    assert store.keep(user_id="u-1", file_name="plans.csv", data=b"a,b", now=utc_now()) is None
    assert _kept_files(tmp_path) == []
    own.add.assert_not_called()


def test_a_row_that_cannot_be_committed_means_no_file(tmp_path: Path) -> None:
    own = MagicMock()
    own.commit.side_effect = RuntimeError("insert failed")

    with pytest.raises(RuntimeError):
        _store(tmp_path, own).keep(user_id="u-1", file_name="plans.csv", data=b"a,b", now=utc_now())

    assert _kept_files(tmp_path) == []
    own.close.assert_called_once()


def _settings(bucket: str | None) -> Any:
    return SimpleNamespace(
        patient_documents_gcs_bucket=bucket,
        coverage_upload_retention_days=7,
        file_storage_provider="gcs",
    )


def test_the_store_follows_the_deployment(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant = TenantContext(user_id="u-1", practice_id="p-1", practice_schema="practice_x")
    assert get_coverage_upload_store(tenant, MagicMock(), _settings(None)) is None

    monkeypatch.setattr(
        "app.routes.coverage_import.file_storage_from_settings", lambda _s: LocalFileStorage()
    )
    store = get_coverage_upload_store(tenant, MagicMock(), _settings("docs"))
    assert store is not None
    assert (store.bucket, store.prefix, store.retention_days) == ("docs", "practice_x", 7)


def test_the_job_does_nothing_without_a_documents_bucket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coverage_upload_expiry, "get_settings", lambda: _settings(None))
    monkeypatch.setattr(coverage_upload_expiry, "list_active_practice_registry", _never)

    assert coverage_upload_expiry.run([]) == 0


def _never(*_a: Any) -> Any:
    raise AssertionError("the job should not walk the practices")


def test_one_failing_practice_does_not_stop_the_others(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(coverage_upload_expiry, "get_settings", lambda: _settings("docs"))
    monkeypatch.setattr(coverage_upload_expiry, "file_storage_from_settings", lambda _s: None)
    monkeypatch.setattr(coverage_upload_expiry, "get_engine", lambda: None)
    monkeypatch.setattr(
        coverage_upload_expiry,
        "list_active_practice_registry",
        lambda _e: [("practice_a", "p-a"), ("practice_b", "p-b")],
    )
    visited: list[str] = []

    def expire(schema: str, _storage: Any, bucket: str, *, limit: int) -> int:
        visited.append(schema)
        if schema == "practice_a":
            raise OSError("storage unavailable")
        return 2

    monkeypatch.setattr(coverage_upload_expiry, "expire_tenant", expire)

    assert coverage_upload_expiry.run(["--max-per-tenant", "5"]) == 1
    assert visited == ["practice_a", "practice_b"]
    assert "deleted=2 tenants_failed=1" in caplog.text
    assert "storage unavailable" not in caplog.text
