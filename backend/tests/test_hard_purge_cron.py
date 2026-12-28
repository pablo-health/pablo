# Copyright (c) 2026 Pablo Health, LLC. All rights reserved under AGPL-3.0.

"""Unit tests for the optional compliance hard-purge Cloud Run Job."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, call, patch

import pytest
from app.jobs import hard_purge_cron
from app.jobs.hard_purge_retention_stub import (
    AuditOnlyRetentionStubWriter,
    SqlComplianceRetentionStubWriter,
    get_compliance_retention_stub_writer,
    register_compliance_retention_stub_writer,
)

from tests.versioned_gcs_fake import VersionedGcsClient


def test_default_writer_is_audit_only_when_nothing_is_registered() -> None:
    register_compliance_retention_stub_writer(None)
    writer = get_compliance_retention_stub_writer()
    assert isinstance(writer, AuditOnlyRetentionStubWriter)
    conn = MagicMock()
    assert writer.is_supported(conn) is True
    assert writer.stub_row_exists(conn, "pt-1") is False
    writer.insert_stub(conn, MagicMock())
    conn.execute.assert_not_called()


def test_an_explicitly_registered_writer_wins() -> None:
    hosted = SqlComplianceRetentionStubWriter()
    register_compliance_retention_stub_writer(hosted)
    try:
        assert get_compliance_retention_stub_writer() is hosted
    finally:
        register_compliance_retention_stub_writer(None)


def test_purge_audit_entry_carries_no_name_or_birth_date() -> None:
    """The audit entry is the only record of a purge: internal ID and time only."""
    conn = MagicMock()
    hard_purge_cron._append_purge_audit(conn, "practice", "pt-1")
    insert = next(
        c for c in conn.execute.call_args_list if "INSERT INTO audit_logs" in str(c.args[0])
    )
    sql = str(insert.args[0])
    params = insert.args[1]
    for column in ("first_name", "last_name", "date_of_birth", "name", "dob"):
        assert f" {column}," not in sql
    assert params["rid"] == params["pid"] == "pt-1"
    assert params["uid"] == "system:retention_job"
    assert params["actor_type"] == "system"
    assert params["changes"] == '{"source": "hard_purge_cron"}'


def test_only_the_hard_purge_job_sets_the_purge_setting() -> None:
    """The trust boundary for ``app.allow_patient_purge``: no request path sets it.

    The policies live in ``app.db.rls_inference.purge``; the checkin reset in
    ``app.db`` names it so a session-level set cannot ride a pooled
    connection. Anything else in ``app`` mentioning it is a new way in, and
    has to be looked at.
    """
    app_dir = Path(hard_purge_cron.__file__).resolve().parents[1]
    mentions = {
        path.relative_to(app_dir).as_posix()
        for path in app_dir.rglob("*")
        if path.suffix in {".py", ".sql"} and "app.allow_patient_purge" in path.read_text()
    }
    assert mentions == {
        "jobs/hard_purge_cron.py",
        "db/__init__.py",
        "db/rls_inference/purge.py",
        "db/tenant_template.sql",
    }
    setters = [
        line
        for module in ("__init__.py", "rls_inference/purge.py")
        for line in (app_dir / "db" / module).read_text().splitlines()
        if "allow_patient_purge" in line and ("SET " in line or "set_config" in line)
    ]
    assert setters == []


def test_parse_purge_before_defaults_to_now_minus_the_retention_period() -> None:
    freeze = datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC)
    with patch("app.jobs.hard_purge_cron.datetime") as dt_mod:
        dt_mod.UTC = UTC
        dt_mod.now.return_value = freeze
        dt_mod.timedelta = timedelta
        got = hard_purge_cron._parse_purge_before(None)
    assert got == freeze - timedelta(days=2555)


def test_parse_purge_before_iso_string() -> None:
    got = hard_purge_cron._parse_purge_before("2026-02-01T00:00:00Z")
    assert got == datetime(2026, 2, 1, 0, 0, 0, tzinfo=UTC)


def test_run_exits_two_when_stub_writer_unsupported() -> None:
    mock_conn = MagicMock()
    stub_writer = MagicMock()
    stub_writer.is_supported.return_value = False

    mock_cm = MagicMock()
    mock_cm.__enter__.return_value = mock_conn
    mock_cm.__exit__.return_value = None
    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_cm

    with (
        patch(
            "app.jobs.hard_purge_cron.get_compliance_retention_stub_writer",
            return_value=stub_writer,
        ),
        patch("app.jobs.hard_purge_cron.get_engine", return_value=mock_engine),
        patch(
            "app.jobs.hard_purge_cron.list_active_practice_registry",
            side_effect=AssertionError("must not list tenants until supported"),
        ),
    ):
        assert hard_purge_cron.run([]) == 2


def test_run_dry_run_exits_zero_when_stub_writer_supported() -> None:
    mock_conn = MagicMock()
    stub_writer = MagicMock()
    stub_writer.is_supported.return_value = True

    mock_cm = MagicMock()
    mock_cm.__enter__.return_value = mock_conn
    mock_cm.__exit__.return_value = None
    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_cm

    with (
        patch(
            "app.jobs.hard_purge_cron.get_compliance_retention_stub_writer",
            return_value=stub_writer,
        ),
        patch("app.jobs.hard_purge_cron.get_engine", return_value=mock_engine),
        patch("app.jobs.hard_purge_cron.list_active_practice_registry", return_value=[]),
    ):
        assert hard_purge_cron.run(["--dry-run"]) == 0


# ─── THERAPY-zu4: audio blob cleanup inside the per-patient txn ────────────


def test_audio_objects_for_patient_parses_single_and_stereo_paths() -> None:
    """``audio_gcs_path`` may hold one object name or comma-separated stereo."""
    mock_conn = MagicMock()
    mock_conn.execute.return_value.fetchall.return_value = [
        ("2026/05/05/sess-a/abc.wav",),
        ("2026/05/05/sess-b/therapist.wav, 2026/05/05/sess-b/client.wav",),
        (None,),
        ("",),
    ]
    objects = hard_purge_cron._audio_objects_for_patient(mock_conn, "practice", "pt-1")
    assert objects == [
        "2026/05/05/sess-a/abc.wav",
        "2026/05/05/sess-b/therapist.wav",
        "2026/05/05/sess-b/client.wav",
    ]


def test_audio_objects_for_patient_include_dictated_clips() -> None:
    """A dictation's audio sits beside the session's and is purged with it."""
    mock_conn = MagicMock()
    mock_conn.execute.return_value.fetchall.return_value = [("dictations/sess-a/d-1",)]
    objects = hard_purge_cron._audio_objects_for_patient(mock_conn, "practice", "pt-1")
    query = str(mock_conn.execute.call_args_list[-1].args[0])
    assert "FROM session_dictations WHERE patient_id = :pid" in query
    assert objects == ["dictations/sess-a/d-1"]


def test_delete_audio_blobs_noop_when_empty() -> None:
    with patch("app.jobs.hard_purge_cron._resolve_audio_storage") as resolver:
        hard_purge_cron._delete_audio_blobs([])
        resolver.assert_not_called()


def test_delete_audio_blobs_deletes_every_version_per_object() -> None:
    storage = MagicMock()
    with patch(
        "app.jobs.hard_purge_cron._resolve_audio_storage",
        return_value=(storage, "audio-bucket"),
    ):
        hard_purge_cron._delete_audio_blobs(["obj-a.wav", "obj-b.wav"])
    assert storage.delete_all_versions.call_args_list == [
        call(bucket="audio-bucket", object_name="obj-a.wav"),
        call(bucket="audio-bucket", object_name="obj-b.wav"),
    ]


def test_delete_audio_blobs_propagates_errors() -> None:
    """Storage failures must surface so the surrounding txn rolls back.

    (Already-gone objects never raise — provider deletes are idempotent;
    see test_file_storage.py.)
    """
    storage = MagicMock()
    storage.delete_all_versions.side_effect = RuntimeError("storage timeout")
    with (
        patch(
            "app.jobs.hard_purge_cron._resolve_audio_storage",
            return_value=(storage, "audio-bucket"),
        ),
        pytest.raises(RuntimeError, match="storage timeout"),
    ):
        hard_purge_cron._delete_audio_blobs(["obj.wav"])


def test_delete_speech_sibling_blobs_noop_when_empty() -> None:
    with patch("app.jobs.hard_purge_cron._resolve_audio_storage") as resolver:
        hard_purge_cron._delete_speech_sibling_blobs([])
        resolver.assert_not_called()


def test_delete_speech_sibling_blobs_lists_by_prefix_and_deletes_matches() -> None:
    storage = MagicMock()
    storage.list_names.side_effect = [
        ["obj-a.wav.speech.wav"],
        [],
    ]
    with patch(
        "app.jobs.hard_purge_cron._resolve_audio_storage",
        return_value=(storage, "audio-bucket"),
    ):
        hard_purge_cron._delete_speech_sibling_blobs(["obj-a.wav", "obj-b.wav"])
    assert storage.list_names.call_args_list == [
        call(bucket="audio-bucket", prefix="obj-a.wav.speech."),
        call(bucket="audio-bucket", prefix="obj-b.wav.speech."),
    ]
    storage.delete_all_versions.assert_called_once_with(
        bucket="audio-bucket", object_name="obj-a.wav.speech.wav"
    )


def test_delete_speech_sibling_blobs_propagates_errors() -> None:
    storage = MagicMock()
    storage.list_names.side_effect = RuntimeError("storage timeout")
    with (
        patch(
            "app.jobs.hard_purge_cron._resolve_audio_storage",
            return_value=(storage, "audio-bucket"),
        ),
        pytest.raises(RuntimeError, match="storage timeout"),
    ):
        hard_purge_cron._delete_speech_sibling_blobs(["obj.wav"])


# ─── PABLO-1w0: chat-row + document-blob cleanup on hard purge ─────────────


def test_delete_clinical_rows_purges_chat_and_documents_and_patient() -> None:
    """A hard purge must remove chat history and the patient — not just the
    legacy appointments/notes/sessions set (which left chat orphaned)."""
    mock_conn = MagicMock()
    hard_purge_cron._delete_clinical_rows(mock_conn, "practice", "pt-1")
    executed = " | ".join(str(call.args[0]) for call in mock_conn.execute.call_args_list)
    for table in (
        "DELETE FROM appointments",
        "DELETE FROM notes",
        "DELETE FROM therapy_sessions",
        "DELETE FROM patient_source_mappings",
        "DELETE FROM chat_messages",
        "DELETE FROM chat_conversations",
        "DELETE FROM patients",
    ):
        assert table in executed, f"missing {table!r}"


def test_delete_clinical_rows_reaches_every_table_no_cascade_does() -> None:
    """Tables whose cascade would keep or block (threads, tasks) are deleted by
    name, each one armed for the purge, and before the patients row. The tables
    that cascade from ``patients`` since ``8c5e65a0e56a`` are left to it.
    ``tests_integration/database/test_hard_purge_rls.py`` proves the rows go."""
    from app.db import PATIENT_PURGE_TABLES

    mock_conn = MagicMock()
    hard_purge_cron._delete_clinical_rows(mock_conn, "practice", "pt-1")
    deleted = [
        str(call.args[0]).split()[2]
        for call in mock_conn.execute.call_args_list
        if str(call.args[0]).startswith("DELETE FROM")
    ]
    assert deleted.index("patient_message_threads") < deleted.index("patients")
    assert deleted.index("tasks") < deleted.index("patients")
    assert deleted[-1] == "patients"
    for table in (
        "patient_intake_assignments",
        "patient_intake_submissions",
        "patient_charges",
        "patient_payment_methods",
        "companion_sessions",
        "companion_auth_challenges",
        "external_calendar_events",
    ):
        assert table not in deleted, f"{table!r} cascades from patients"
    for table in set(deleted) - {"chat_messages"}:
        assert "delete" in PATIENT_PURGE_TABLES.get(table, frozenset()), table


def test_document_objects_for_patient_collects_gcs_paths() -> None:
    mock_conn = MagicMock()
    mock_conn.execute.return_value.fetchall.return_value = [
        ("docs/pt-1/intake.pdf",),
        ("  docs/pt-1/labs.pdf  ",),
        (None,),
        ("",),
    ]
    objects = hard_purge_cron._document_objects_for_patient(mock_conn, "practice", "pt-1")
    assert objects == ["docs/pt-1/intake.pdf", "docs/pt-1/labs.pdf"]


def test_document_objects_for_patient_include_the_upload_behind_a_scanned_copy() -> None:
    from app.services.malware_scan import scanned_copy_name

    copy = scanned_copy_name("t/intake_artifact/d1", "ab")
    mock_conn = MagicMock()
    mock_conn.execute.return_value.fetchall.return_value = [(copy,)]
    objects = hard_purge_cron._document_objects_for_patient(mock_conn, "practice", "pt-1")
    assert objects == [copy, "t/intake_artifact/d1"]


def test_delete_document_blobs_noop_when_empty() -> None:
    with patch("app.jobs.hard_purge_cron._resolve_documents_storage") as resolver:
        hard_purge_cron._delete_document_blobs([])
        resolver.assert_not_called()


def test_delete_document_blobs_deletes_every_version_per_object() -> None:
    storage = MagicMock()
    with patch(
        "app.jobs.hard_purge_cron._resolve_documents_storage",
        return_value=(storage, "docs-bucket"),
    ):
        hard_purge_cron._delete_document_blobs(["docs/a.pdf", "docs/b.pdf"])
    assert storage.delete_all_versions.call_args_list == [
        call(bucket="docs-bucket", object_name="docs/a.pdf"),
        call(bucket="docs-bucket", object_name="docs/b.pdf"),
    ]


def test_purge_leaves_no_old_version_of_a_document_or_its_audio() -> None:
    """On a versioned bucket a plain delete keeps the old data; the purge must not."""
    from app.services.file_storage import GcsFileStorage

    client = VersionedGcsClient()
    client.write("docs/a.pdf", 1, 2)
    client.write("audio/s.wav", 5)
    client.write("audio/s.wav.speech.wav", 9)
    storage = GcsFileStorage(client_factory=lambda: client)
    with (
        patch(
            "app.jobs.hard_purge_cron._resolve_documents_storage",
            return_value=(storage, "docs-bucket"),
        ),
        patch(
            "app.jobs.hard_purge_cron._resolve_audio_storage",
            return_value=(storage, "audio-bucket"),
        ),
    ):
        hard_purge_cron._delete_document_blobs(["docs/a.pdf"])
        hard_purge_cron._delete_audio_blobs(["audio/s.wav"])
        hard_purge_cron._delete_speech_sibling_blobs(["audio/s.wav"])

    assert client.generations == {"docs/a.pdf": [], "audio/s.wav": [], "audio/s.wav.speech.wav": []}


def test_delete_document_blobs_logs_when_bucket_unconfigured() -> None:
    """Documents present but no bucket configured must not silently drop them
    nor raise — it logs loudly and returns (orphan visibility)."""
    with patch("app.jobs.hard_purge_cron._resolve_documents_storage", return_value=None):
        hard_purge_cron._delete_document_blobs(["docs/orphan.pdf"])  # no raise


def test_delete_document_blobs_propagates_errors() -> None:
    storage = MagicMock()
    storage.delete_all_versions.side_effect = RuntimeError("storage timeout")
    with (
        patch(
            "app.jobs.hard_purge_cron._resolve_documents_storage",
            return_value=(storage, "docs-bucket"),
        ),
        pytest.raises(RuntimeError, match="storage timeout"),
    ):
        hard_purge_cron._delete_document_blobs(["docs/x.pdf"])


def test_delete_clinical_rows_keeps_compliance_tasks() -> None:
    """A compliance task is the clinician's record; the task delete never takes one."""
    mock_conn = MagicMock()
    hard_purge_cron._delete_clinical_rows(mock_conn, "practice", "pt-1")
    (task_delete,) = [
        str(call.args[0])
        for call in mock_conn.execute.call_args_list
        if str(call.args[0]).startswith("DELETE FROM tasks")
    ]
    assert "category <> 'compliance'" in task_delete


def test_task_document_uris_restore_the_job_id_when_the_read_fails() -> None:
    """Reading as a task's owner never outlives the query that needs it."""
    mock_conn = MagicMock()
    owners = MagicMock()
    owners.fetchall.return_value = [("owner-1",)]

    def execute(stmt: Any, params: dict[str, Any] | None = None) -> Any:
        sql = str(stmt)
        if "SELECT DISTINCT user_id" in sql:
            return owners
        if sql.startswith("WITH RECURSIVE"):
            raise RuntimeError("boom")
        return MagicMock()

    mock_conn.execute.side_effect = execute
    with pytest.raises(RuntimeError):
        hard_purge_cron._task_document_uris_for_patient(mock_conn, "practice", "pt-1")
    last = mock_conn.execute.call_args_list[-1]
    assert "set_config('app.current_user_id'" in str(last.args[0])
    assert last.args[1] == {"uid": "system:retention_job"}


def test_delete_task_document_blobs_deletes_each_uri() -> None:
    storage = MagicMock()
    with patch("app.jobs.hard_purge_cron._resolve_compliance_storage", return_value=storage):
        hard_purge_cron._delete_task_document_blobs(["gs://b/one", "file:///srv/two"])
    assert [call.args[0] for call in storage.delete_all_versions.call_args_list] == [
        "gs://b/one",
        "file:///srv/two",
    ]


def test_delete_task_document_blobs_noop_when_empty() -> None:
    with patch("app.jobs.hard_purge_cron._resolve_compliance_storage") as resolver:
        hard_purge_cron._delete_task_document_blobs([])
    resolver.assert_not_called()


# ─── purge ordering: blob deletes must precede the row deletes that ────────
# ─── reference them ─────────────────────────────────────────────────────────


class _RecordingResult:
    """Stand-in for a SQLAlchemy CursorResult, backed by canned rows."""

    def __init__(
        self,
        rows: list[tuple[Any, ...]] | None = None,
        mapping: dict[str, Any] | None = None,
    ) -> None:
        self._rows = rows or []
        self._mapping = mapping

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def mappings(self) -> _RecordingResult:
        return self

    def first(self) -> dict[str, Any] | None:
        return self._mapping


#: What the fake connection answers each storage-path query with, by a
#: fragment of its SQL.
_CANNED_ROWS: dict[str, list[tuple[Any, ...]]] = {
    "SELECT audio_gcs_path": [("2026/01/01/sess-1/audio.wav",)],
    "SELECT gcs_path FROM patient_documents": [("docs/pt-1/intake.pdf",)],
    "SELECT DISTINCT user_id FROM tasks": [("owner-1",)],
    "SELECT storage_uri FROM compliance_documents": [("gs://compliance/u/t/release.pdf",)],
}


class _RecordingConn:
    """Fake connection that answers the real queries ``run()`` issues and
    appends every ``DELETE FROM`` it executes to a shared, order-preserving
    event log — the same log storage deletes below append to."""

    def __init__(self, events: list[str]) -> None:
        self._events = events

    def __enter__(self) -> _RecordingConn:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _RecordingResult:
        sql = str(stmt)
        if "SET search_path" in sql or "SET LOCAL" in sql or "set_config" in sql:
            if "allow_patient_purge" in sql:
                self._events.append("arm_purge")
            return _RecordingResult()
        if "SELECT id, first_name" in sql:
            return _RecordingResult(
                mapping={
                    "id": "pt-1",
                    "first_name": "Pat",
                    "last_name": "Doe",
                    "date_of_birth": None,
                }
            )
        for marker, rows in _CANNED_ROWS.items():
            if marker in sql:
                return _RecordingResult(rows=rows)
        if sql.startswith("INSERT INTO audit_logs"):
            return _RecordingResult()
        if sql.startswith("DELETE FROM"):
            table = sql.split()[2]
            self._events.append(f"row_delete:{table}")
            return _RecordingResult()
        raise AssertionError(f"unexpected SQL in purge-ordering test: {sql!r}")


class _RecordingStorage:
    def __init__(self, events: list[str], label: str) -> None:
        self._events = events
        self._label = label

    def delete_all_versions(self, *, bucket: str, object_name: str) -> None:
        self._events.append(f"blob_delete:{self._label}:{object_name}")

    def list_names(self, *, bucket: str, prefix: str) -> list[str]:
        return []


class _RecordingComplianceStorage:
    """Compliance storage deletes by URI, not by bucket and name."""

    def __init__(self, events: list[str]) -> None:
        self._events = events

    def delete_all_versions(self, uri: str) -> None:
        self._events.append(f"blob_delete:compliance:{uri}")


def test_hard_purge_cron_deletes_blobs_before_referencing_rows() -> None:
    """Exercise ``run()`` against the REAL ``_delete_*`` functions with a fake
    connection/storage pair that records call order, rather than mocking the
    delete functions out. A future reordering inside ``run()`` — e.g. running
    ``_delete_clinical_rows`` before the blob deletes — must fail this test,
    since a GCS failure after the row delete would leave an audit entry
    claiming a deletion that left orphaned blobs behind."""
    events: list[str] = []
    fake_conn = _RecordingConn(events)

    class _FakeEngine:
        def connect(self) -> _RecordingConn:
            return fake_conn

        def begin(self) -> _RecordingConn:
            return fake_conn

    stub_writer = MagicMock()
    stub_writer.is_supported.return_value = True
    stub_writer.stub_row_exists.return_value = True

    with (
        patch(
            "app.jobs.hard_purge_cron.get_compliance_retention_stub_writer",
            return_value=stub_writer,
        ),
        patch("app.jobs.hard_purge_cron.get_engine", return_value=_FakeEngine()),
        patch(
            "app.jobs.hard_purge_cron.list_active_practice_registry",
            return_value=[("practice_one", "practice-1")],
        ),
        patch(
            "app.jobs.hard_purge_cron._fetch_purgeable_patient_ids",
            return_value=["pt-1"],
        ),
        patch(
            "app.jobs.hard_purge_cron._resolve_audio_storage",
            return_value=(_RecordingStorage(events, "audio"), "audio-bucket"),
        ),
        patch(
            "app.jobs.hard_purge_cron._resolve_documents_storage",
            return_value=(_RecordingStorage(events, "docs"), "docs-bucket"),
        ),
        patch(
            "app.jobs.hard_purge_cron._resolve_compliance_storage",
            return_value=_RecordingComplianceStorage(events),
        ),
    ):
        rc = hard_purge_cron.run([])

    assert rc == 0
    blob_indices = [i for i, e in enumerate(events) if e.startswith("blob_delete:")]
    row_indices = [i for i, e in enumerate(events) if e.startswith("row_delete:")]
    assert blob_indices, f"expected blob deletes to run, got: {events}"
    assert row_indices, f"expected row deletes to run, got: {events}"
    assert max(blob_indices) < min(row_indices), (
        f"blob deletes must all precede row deletes, got order: {events}"
    )
    # A file attached to the client's to-do goes from storage too, before the
    # task row whose cascade takes its document row.
    assert "blob_delete:compliance:gs://compliance/u/t/release.pdf" in events, events
    # The per-patient transaction arms the purge setting before touching a row.
    assert events[0] == "arm_purge", events


def test_purge_runs_with_no_writer_registered() -> None:
    """Self-hosted: nothing registered, and the purge still runs end to end."""
    events: list[str] = []
    fake_conn = _RecordingConn(events)

    class _FakeEngine:
        def connect(self) -> _RecordingConn:
            return fake_conn

        def begin(self) -> _RecordingConn:
            return fake_conn

    register_compliance_retention_stub_writer(None)
    with (
        patch("app.jobs.hard_purge_cron.get_engine", return_value=_FakeEngine()),
        patch(
            "app.jobs.hard_purge_cron.list_active_practice_registry",
            return_value=[("practice_one", "practice-1")],
        ),
        patch(
            "app.jobs.hard_purge_cron._fetch_purgeable_patient_ids",
            return_value=["pt-1"],
        ),
        patch(
            "app.jobs.hard_purge_cron._resolve_audio_storage",
            return_value=(_RecordingStorage(events, "audio"), "audio-bucket"),
        ),
        patch(
            "app.jobs.hard_purge_cron._resolve_documents_storage",
            return_value=(_RecordingStorage(events, "docs"), "docs-bucket"),
        ),
        patch(
            "app.jobs.hard_purge_cron._resolve_compliance_storage",
            return_value=_RecordingComplianceStorage(events),
        ),
    ):
        assert hard_purge_cron.run([]) == 0

    assert "row_delete:patients" in events
