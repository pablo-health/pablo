# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The Pablo export reader and its preview, over a captured practice export.

``fixtures/pablo_export/practice.zip`` is the real practice export of a
synthetic practice (see that folder's README). Every file is checked before
anything is read, a changed byte anywhere stops the read with the file's
name, and what is read matches what the archive says it holds.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from backend.app.migration.ledger import LedgerEntry
from backend.app.migration.preview import ExistingPatient, PreviewInputs, decisions_complete
from backend.app.migration.preview_pablo import build_pablo_preview
from backend.app.migration.readers import pablo_export
from backend.app.migration.readers.pablo_export import (
    PabloExportArchive,
    PabloExportError,
    read_document,
    read_pablo_export,
)

if TYPE_CHECKING:
    from collections.abc import Callable

FIXTURE = Path(__file__).parent / "fixtures" / "pablo_export" / "practice.zip"
ADA, GRACE = "60db3b8d-d825-495f-818b-961d6869bd90", "6861f260-79e7-4db8-9366-fa7c64d5f054"


def _members(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _with_manifest(members: dict[str, bytes], edit: Callable[[dict], None]) -> dict[str, bytes]:
    manifest = json.loads(members["manifest.json"])
    edit(manifest)
    return {**members, "manifest.json": json.dumps(manifest).encode()}


def _write(tmp_path: Path, members: dict[str, bytes], name: str = "export.zip") -> Path:
    path = tmp_path / name
    path.write_bytes(_zip(members))
    return path


def _flip(data: bytes) -> bytes:
    return bytes([data[0] ^ 1]) + data[1:]


def _sealed(members: dict[str, bytes]) -> dict[str, bytes]:
    """``members`` with every listed file's size and checksum set to what it now holds."""

    def reseal(manifest: dict) -> None:
        for entry in manifest["files"]:
            if entry["path"] in members:
                entry["bytes"] = len(members[entry["path"]])
                entry["sha256"] = hashlib.sha256(members[entry["path"]]).hexdigest()

    return _with_manifest(members, reseal)


def _with_chart(
    outer: dict[str, bytes], client_id: str, edit: Callable[[dict[str, bytes]], None]
) -> dict[str, bytes]:
    """The practice archive with one chart's files edited, both manifests resealed."""
    chart = _chart_path(outer, client_id)
    inner = _members(outer[chart])
    edit(inner)
    return _sealed({**outer, chart: _zip(_sealed(inner))})


def _patient_json(edit: Callable[[dict], None]) -> Callable[[dict[str, bytes]], None]:
    def apply(inner: dict[str, bytes]) -> None:
        document = json.loads(inner["patient.json"])
        edit(document)
        inner["patient.json"] = json.dumps(document).encode()

    return apply


@pytest.fixture(scope="module")
def outer() -> dict[str, bytes]:
    return _members(FIXTURE.read_bytes())


@pytest.fixture(scope="module")
def archive() -> PabloExportArchive:
    return read_pablo_export(FIXTURE)


def _chart_path(outer: dict[str, bytes], client_id: str) -> str:
    return next(n for n in outer if n.startswith(f"patients/{client_id}/"))


# --------------------------------------------------------------------------- reading


def test_counts_match_what_the_archive_says_it_holds(
    archive: PabloExportArchive, outer: dict[str, bytes]
) -> None:
    manifest = json.loads(outer["manifest.json"])
    charts = [f for f in manifest["files"] if f["kind"] == "archive"]
    assert len(archive.clients) == len(charts) == 3
    appointments = list(csv.DictReader(io.StringIO(outer["appointments.csv"].decode("utf-8-sig"))))
    assert sorted(a.source_id for a in archive.appointments) == sorted(
        r["appointment_id"] for r in appointments
    )
    notes = documents = 0
    for chart in charts:
        inner = _members(outer[chart["path"]])
        patient = json.loads(inner["patient.json"])
        notes += sum(1 for s in patient["sessions"] if s["document_reference"])
        notes += len(patient["standalone_notes"])
        kinds = [f["kind"] for f in json.loads(inner["manifest.json"])["files"]]
        documents += sum(k in {"document", "statement", "superbill"} for k in kinds)
    assert len(archive.notes) == notes == 3
    assert len(archive.documents) == documents == 4
    assert archive.intake_forms == 1
    assert [d.icd10_code for d in archive.diagnoses] == ["F41.1"]
    assert archive.schema_version == "1.4"
    assert archive.has_audit_log is True
    assert dict(archive.not_landed) == {"charges": 1}


def test_notes_keep_their_content_and_who_wrote_them(archive: PabloExportArchive) -> None:
    by_client = {(n.client_id, n.note_type): n for n in archive.notes}
    soap = by_client[(ADA, "soap")]
    assert soap.content["subjective"]["client_narrative"] == (
        "Sleeping six hours, up from four.\nWorries ease after the evening walk."
    )
    assert soap.author_name == "Dana Reyes"
    assert soap.session_date is not None
    assert soap.finalized_at is not None
    assert by_client[(GRACE, "soap")].author_name == "Sam Ortiz"
    standalone = by_client[(ADA, "narrative")]
    assert standalone.session_id is None
    assert standalone.author_name is None, "the export names no author for a note without a visit"
    assert archive.provider_names == ("Dana Reyes", "Sam Ortiz")


def test_a_document_reads_back_as_its_exported_bytes(archive: PabloExportArchive) -> None:
    (upload,) = [d for d in archive.documents if d.kind == "document"]
    assert upload.filename == "release-of-information.pdf"
    assert upload.category == "chart"
    data = read_document(archive, upload)
    assert hashlib.sha256(data).hexdigest() == upload.digest
    assert data.startswith(b"%PDF-")


def test_an_unpacked_archive_reads_the_same_as_the_zip(
    tmp_path: Path, outer: dict[str, bytes], archive: PabloExportArchive
) -> None:
    for name, data in outer.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(data)
    unpacked = read_pablo_export(tmp_path)
    assert unpacked.clients == archive.clients
    assert unpacked.notes == archive.notes
    assert unpacked.documents == archive.documents


def test_one_charts_own_export_reads_as_one_client(tmp_path: Path, outer: dict[str, bytes]) -> None:
    path = tmp_path / "chart.zip"
    path.write_bytes(outer[_chart_path(outer, ADA)])
    chart = read_pablo_export(path)
    assert [c.source_id for c in chart.clients] == [ADA]
    assert len(chart.notes) == 2
    assert {d.path for d in chart.documents} == {
        "billing/statement.pdf",
        next(d.member for d in chart.documents if d.kind == "document"),
    }
    assert read_document(chart, chart.documents[0])


def test_an_archive_with_no_clients_reads_as_empty(tmp_path: Path, outer: dict[str, bytes]) -> None:
    kept = {n: d for n, d in outer.items() if not n.startswith("patients/")}

    def drop_charts(manifest: dict) -> None:
        manifest["files"] = [f for f in manifest["files"] if f["kind"] != "archive"]

    empty = read_pablo_export(_write(tmp_path, _with_manifest(kept, drop_charts)))
    assert empty.clients == ()
    assert empty.notes == ()


# --------------------------------------------------------------------------- refusing


def test_every_file_the_manifest_lists_is_checked(tmp_path: Path, outer: dict[str, bytes]) -> None:
    listed = [f["path"] for f in json.loads(outer["manifest.json"])["files"]]
    checked = [p for p in listed if outer[p]]
    assert len(checked) == len(listed) - 1, "only the empty audit log has no byte to change"
    for path in checked:
        tampered = {**outer, path: _flip(outer[path])}
        with pytest.raises(PabloExportError, match=f"^{path} does not match its checksum"):
            read_pablo_export(_write(tmp_path, tampered))


def test_a_changed_file_inside_a_chart_archive_is_named(
    tmp_path: Path, outer: dict[str, bytes]
) -> None:
    chart = _chart_path(outer, ADA)
    inner = _members(outer[chart])
    inner["patient.json"] = inner["patient.json"].replace(b"Sleeping six", b"Sleeping nine")
    rebuilt = _zip(inner)

    def reseal(manifest: dict) -> None:
        for entry in manifest["files"]:
            if entry["path"] == chart:
                entry["bytes"] = len(rebuilt)
                entry["sha256"] = hashlib.sha256(rebuilt).hexdigest()

    resealed = _with_manifest({**outer, chart: rebuilt}, reseal)
    with pytest.raises(PabloExportError, match=f"^{chart}: patient.json does not match"):
        read_pablo_export(_write(tmp_path, resealed))


def test_a_listed_file_that_is_missing_is_named(tmp_path: Path, outer: dict[str, bytes]) -> None:
    gone = {n: d for n, d in outer.items() if n != "clients.csv"}
    with pytest.raises(PabloExportError, match=r"^clients\.csv is listed but missing"):
        read_pablo_export(_write(tmp_path, gone))


def test_a_newer_export_is_refused_before_anything_is_read(
    tmp_path: Path, outer: dict[str, bytes]
) -> None:
    def newer(manifest: dict) -> None:
        manifest["schema_version"] = "1.5"

    with pytest.raises(PabloExportError, match=r"written in version 1\.5, newer than"):
        read_pablo_export(_write(tmp_path, _with_manifest(outer, newer)))


def test_something_else_entirely_is_refused(tmp_path: Path) -> None:
    with pytest.raises(PabloExportError, match=r"^manifest\.json is missing or unreadable"):
        read_pablo_export(_write(tmp_path, {"notes.txt": b"hello"}))
    not_zip = tmp_path / "export.zip"
    not_zip.write_bytes(b"not a zip")
    with pytest.raises(PabloExportError, match="is not a ZIP archive"):
        read_pablo_export(not_zip)


# --------------------------------------------------------------------------- preview


def test_the_preview_lands_every_record_and_lists_what_stays_behind(
    archive: PabloExportArchive,
) -> None:
    p = build_pablo_preview(archive, PreviewInputs())
    assert p["source_system"] == "pablo_export"
    assert p["counts"] == {
        "contact": {"new": 3},
        "note": {"new": 3},
        "appointment": {"new": 4},
        "diagnosis": {"new": 1},
        "upload": {"new": 4},
    }
    assert all(r["landable"] and r["card_id"] == r["candidates"][0] for r in p["records"])
    assert p["authors"] == ["Dana Reyes", "Sam Ortiz"]
    assert [(c["what"], c["count"]) for c in p["cannot_land"]] == [
        ("intake_forms", 1),
        ("charges", 1),
        ("audit_log", 1),
        ("settings", 0),
    ]
    assert decisions_complete(p, {}) == []
    assert "Sleeping" not in json.dumps(p), "a preview holds labels and dates, never note text"


def test_a_second_preview_after_landing_is_all_unchanged(archive: PabloExportArchive) -> None:
    first = build_pablo_preview(archive, PreviewInputs())
    ledger = {
        (r["record_type"], r["source_id"]): LedgerEntry(
            r["record_type"], r["source_id"], "t", "id", _digest(archive, r), "landed", "run-1"
        )
        for r in first["records"]
    }
    ledger.update(
        {
            ("contact", c.source_id): LedgerEntry(
                "contact", c.source_id, "patients", f"p-{c.source_id}", c.digest, "landed", "run-1"
            )
            for c in archive.clients
        }
    )
    again = build_pablo_preview(archive, PreviewInputs(ledger=ledger))
    assert all(set(c) == {"unchanged"} for c in again["counts"].values())
    assert {c["match_evidence"] for c in again["clients"]} == {"ledger"}


def _digest(archive: PabloExportArchive, record: dict) -> str:
    pools = {
        "note": archive.notes,
        "appointment": archive.appointments,
        "diagnosis": archive.diagnoses,
        "upload": archive.documents,
    }
    return next(
        x.digest for x in pools[record["record_type"]] if x.source_id == record["source_id"]
    )


def test_a_client_already_here_is_matched_or_asked_about(archive: PabloExportArchive) -> None:
    same = ExistingPatient("p-1", "Ada", "Brightwater", date(1988, 4, 12), None)
    named_only = ExistingPatient("p-2", "Grace", "Calloway", None, None)
    p = build_pablo_preview(archive, PreviewInputs(existing_patients=[same, named_only]))
    by_id = {c["card_id"]: c for c in p["clients"]}
    assert by_id[ADA]["existing_patient_id"] == "p-1"
    assert by_id[GRACE]["existing_patient_id"] is None
    assert p["questions"]["duplicates"] == [{"card_id": GRACE, "possible_duplicates": ["p-2"]}]
    assert decisions_complete(p, {}) == [f"duplicate decision for client {GRACE}"]


def test_a_manifest_path_outside_the_unpacked_upload_is_never_read(
    tmp_path: Path, outer: dict[str, bytes]
) -> None:
    secret = b"a file beside the upload, not in it"
    (tmp_path / "x").write_bytes(secret)
    root = tmp_path / "upload"

    def escape(manifest: dict) -> None:
        sha = hashlib.sha256(secret).hexdigest()
        entry = {"path": "../x", "bytes": len(secret), "sha256": sha, "kind": "csv"}
        manifest["files"].append(entry)

    for name, data in _with_manifest(outer, escape).items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    with pytest.raises(PabloExportError, match=r"^\.\./x is listed but missing"):
        read_pablo_export(root)


def test_a_file_the_chart_manifest_does_not_list_is_refused(
    tmp_path: Path, outer: dict[str, bytes]
) -> None:
    chart = _chart_path(outer, ADA)
    inner = _members(outer[chart])

    def unlist(manifest: dict) -> None:
        manifest["files"] = [f for f in manifest["files"] if f["path"] != "schema.json"]

    rebuilt = _zip(_with_manifest(inner, unlist))
    with pytest.raises(PabloExportError, match=f"^{chart}: schema.json is not listed"):
        read_pablo_export(_write(tmp_path, _sealed({**outer, chart: rebuilt})))


def test_a_chart_written_in_a_newer_version_is_refused(
    tmp_path: Path, outer: dict[str, bytes]
) -> None:
    def newer(document: dict) -> None:
        document["schema_version"] = "1.5"

    edited = _with_chart(outer, ADA, _patient_json(newer))
    with pytest.raises(PabloExportError, match=r"written in version 1\.5, newer than"):
        read_pablo_export(_write(tmp_path, edited))


def test_a_chart_that_breaks_its_schema_is_refused(tmp_path: Path, outer: dict[str, bytes]) -> None:
    def broken(document: dict) -> None:
        document["patient"]["first_name"] = 123

    edited = _with_chart(outer, ADA, _patient_json(broken))
    with pytest.raises(PabloExportError, match=r"patient\.json does not follow its schema"):
        read_pablo_export(_write(tmp_path, edited))


def test_a_document_that_no_longer_matches_the_read_is_refused(
    archive: PabloExportArchive,
) -> None:
    (upload,) = [d for d in archive.documents if d.kind == "document"]
    with pytest.raises(PabloExportError, match="changed since the archive was read"):
        read_document(archive, replace(upload, digest="0" * 64))


def test_a_chart_that_unpacks_past_the_size_cap_is_refused_before_it_is_read(
    tmp_path: Path, outer: dict[str, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pablo_export, "MAX_ARCHIVE_BYTES", 1_000_000)

    def pad(inner: dict[str, bytes]) -> None:
        inner["padding.bin"] = bytes(2_000_000)

    padded = _with_chart(outer, ADA, pad)
    chart = _chart_path(outer, ADA)
    assert len(padded[chart]) < 100_000, "a small file on disk that inflates past the cap"
    with pytest.raises(PabloExportError, match=f"^{chart} unpacks to more than an export may hold"):
        read_pablo_export(_write(tmp_path, padded))


def test_an_unsigned_draft_stays_in_the_export_file(archive: PabloExportArchive) -> None:
    draft, *signed = archive.notes
    drafted = replace(archive, notes=(replace(draft, finalized_at=None), *signed))
    p = build_pablo_preview(drafted, PreviewInputs())
    record = next(r for r in p["records"] if r["source_id"] == draft.source_id)
    assert record["landable"] is False
    assert record["reason"] == "unsigned drafts stay in the export file"
    behind = {c["what"]: c for c in p["cannot_land"]}
    assert behind["unsigned_drafts"]["count"] == 1
    assert behind["unsigned_drafts"]["reason"] == "Unsigned drafts stay in the export file (1)."
