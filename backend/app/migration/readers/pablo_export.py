# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Read a Pablo export: the practice archive, or one chart's archive.

The layout is the one ``docs/reference/export-format.md`` publishes. Every
file is checked against ``manifest.json`` before anything is read, and a
chart archive inside a practice archive is checked against its own manifest
too; a file that is missing or does not match stops the read with
:class:`PabloExportError` naming it. An archive written in a newer version
than this install writes is refused rather than read in part.

Records keep the source install's own ids, which is what the import ledger
keys on.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ...models.export import SCHEMA_VERSION, PatientExportDocument
from ..ledger import MAX_ARCHIVE_BYTES

SOURCE_SYSTEM = "pablo_export"
MANIFEST = "manifest.json"
#: The patient.json lists that this version does not land, by key.
NOT_LANDED_LISTS = (
    "outcome_measures",
    "message_threads",
    "medications",
    "charges",
    "coverage",
    "claims",
)
#: Archive files that land as chart documents, by manifest kind.
DOCUMENT_KINDS = ("document", "statement", "superbill")


class PabloExportError(ValueError):
    """The archive cannot be read as a Pablo export; the message names the file."""


@dataclass(frozen=True)
class PabloClient:
    source_id: str
    first_name: str
    last_name: str
    birth_date: date | None
    sex: str | None
    email: str | None
    phone: str | None
    address_line1: str | None
    address_line2: str | None
    city: str | None
    state: str | None
    postal_code: str | None
    status: str
    path: str
    digest: str

    @property
    def display_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()


@dataclass(frozen=True)
class PabloNote:
    source_id: str
    client_id: str
    note_type: str
    restricted: bool
    #: What the clinician signed off on: the edited content, else the draft.
    content: dict[str, Any]
    created_at: datetime
    finalized_at: datetime | None
    session_id: str | None
    session_date: datetime | None
    #: The clinician on the visit the note's session was held for, when known.
    author_name: str | None
    path: str
    digest: str


@dataclass(frozen=True)
class PabloAppointment:
    source_id: str
    client_id: str
    start: datetime
    end: datetime
    timezone: str
    appointment_type: str
    status: str
    clinician_name: str | None
    place_of_service: str | None
    note_type: str
    service_code: str | None
    session_id: str | None
    path: str
    digest: str


@dataclass(frozen=True)
class PabloDiagnosis:
    source_id: str
    client_id: str
    icd10_code: str | None
    description: str | None
    assessed_at: datetime
    confirmed: bool
    instrument: str
    path: str
    digest: str


@dataclass(frozen=True)
class PabloDocument:
    """A file in a chart archive that lands as a chart document."""

    source_id: str
    client_id: str
    kind: str
    category: str
    filename: str
    content_type: str
    #: The chart archive's path in the practice archive; empty for a lone chart.
    archive: str
    #: The file's path inside the chart archive.
    member: str
    digest: str

    @property
    def path(self) -> str:
        return f"{self.archive}/{self.member}" if self.archive else self.member


@dataclass(frozen=True)
class PabloExportArchive:
    root: str
    schema_version: str
    #: The verified files the records were read from; documents are read from these.
    files: _Files = field(compare=False, repr=False)
    clients: tuple[PabloClient, ...] = ()
    notes: tuple[PabloNote, ...] = ()
    appointments: tuple[PabloAppointment, ...] = ()
    diagnoses: tuple[PabloDiagnosis, ...] = ()
    documents: tuple[PabloDocument, ...] = ()
    #: Submitted intake forms, which are web pages and not chart documents.
    intake_forms: int = 0
    #: Rows of each list in ``NOT_LANDED_LISTS``, plus ``transcripts``.
    not_landed: tuple[tuple[str, int], ...] = ()
    has_audit_log: bool = False

    @property
    def provider_names(self) -> tuple[str, ...]:
        return tuple(sorted({n.author_name for n in self.notes if n.author_name}))


# --------------------------------------------------------------------------- files


class _Files:
    """A verified archive's files, from a directory or ZIP bytes."""

    def __init__(self, read: Any, label: str) -> None:
        self._read = read
        self.label = label
        try:
            self.manifest = self._json(MANIFEST)
        except PabloExportError as exc:
            raise PabloExportError(
                f"{label}{MANIFEST} is missing or unreadable, so this is not a Pablo export."
            ) from exc
        self.kinds: dict[str, str] = {}
        self.size = 0
        _check_version(self.manifest.get("schema_version"), f"{label}{MANIFEST}")
        for entry in self.manifest.get("files") or []:
            path = str(entry["path"])
            data = self._raw(path)
            if len(data) != entry["bytes"] or _sha256(data) != entry["sha256"]:
                raise PabloExportError(
                    f"{label}{path} does not match its checksum in {MANIFEST}. "
                    "The file was changed after it was exported."
                )
            self.kinds[path] = str(entry["kind"])
            self.size += len(data)

    def _raw(self, path: str) -> bytes:
        try:
            data: bytes = self._read(path)
        except (KeyError, FileNotFoundError, IsADirectoryError) as exc:
            raise PabloExportError(f"{self.label}{path} is listed but missing.") from exc
        return data

    def read(self, path: str) -> bytes:
        if path not in self.kinds:
            raise PabloExportError(f"{self.label}{path} is not listed in {MANIFEST}.")
        return self._raw(path)

    def _json(self, path: str) -> dict[str, Any]:
        try:
            value = json.loads(self._raw(path))
        except ValueError as exc:
            raise PabloExportError(f"{self.label}{path} is not valid JSON.") from exc
        if not isinstance(value, dict):
            raise PabloExportError(f"{self.label}{path} is not a JSON object.")
        return value

    def json(self, path: str) -> dict[str, Any]:
        self.read(path)
        return self._json(path)


def _directory(root: Path) -> Any:
    base = root.resolve()

    def read(path: str) -> bytes:
        target = (base / path).resolve()
        if not target.is_relative_to(base):
            raise FileNotFoundError(path)
        return target.read_bytes()

    return read


def _zip(data: bytes, label: str, room: int) -> tuple[Any, int]:
    """A ZIP's reader and its unpacked size, refused before any read past ``room`` bytes."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise PabloExportError(f"{label} is not a ZIP archive.") from exc
    # A member never inflates past its declared size, so the sum bounds every read.
    size = sum(info.file_size for info in archive.infolist())
    if size > room:
        raise PabloExportError(f"{label} unpacks to more than an export may hold.")
    return archive.read, size


def _check_version(value: Any, where: str) -> None:
    if not isinstance(value, str) or not value:
        raise PabloExportError(f"{where} does not name a schema version.")
    if _version(value) > _version(SCHEMA_VERSION):
        raise PabloExportError(
            f"This export was written in version {value}, newer than this Pablo reads "
            f"({SCHEMA_VERSION}). Update Pablo, then import it again."
        )


def _version(value: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in value.split("."))
    except ValueError as exc:
        raise PabloExportError(f"{value!r} is not a schema version.") from exc


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _digest(value: Any) -> str:
    return _sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode())


def _when(value: Any) -> datetime | None:
    return datetime.fromisoformat(value) if isinstance(value, str) and value else None


def _day(value: Any) -> date | None:
    return date.fromisoformat(value) if isinstance(value, str) and value else None


# --------------------------------------------------------------------------- one chart


@dataclass
class _Chart:
    clients: list[PabloClient]
    notes: list[PabloNote]
    appointments: list[PabloAppointment]
    diagnoses: list[PabloDiagnosis]
    documents: list[PabloDocument]
    intake_forms: int
    not_landed: dict[str, int]


def _patient_document(files: _Files) -> dict[str, Any]:
    document = files.json("patient.json")
    where = f"{files.label}patient.json"
    _check_version(document.get("schema_version"), where)
    files.read("schema.json")
    if document["schema_version"] == SCHEMA_VERSION:
        try:
            PatientExportDocument.model_validate(document)
        except ValidationError as exc:
            raise PabloExportError(f"{where} does not follow its schema.") from exc
    return document


def _read_chart(files: _Files, archive: str) -> _Chart:
    document = _patient_document(files)
    patient = document["patient"]
    client_id = str(patient["identifier"])
    path = f"{archive}/patient.json" if archive else "patient.json"
    client = PabloClient(
        source_id=client_id,
        first_name=patient.get("first_name") or "",
        last_name=patient.get("last_name") or "",
        birth_date=_day(patient.get("birth_date")),
        sex=patient.get("sex"),
        email=patient.get("email"),
        phone=patient.get("phone"),
        address_line1=patient.get("address_line1"),
        address_line2=patient.get("address_line2"),
        city=patient.get("city"),
        state=patient.get("state"),
        postal_code=patient.get("postal_code"),
        status=patient.get("status") or "active",
        path=path,
        digest=_digest(patient),
    )
    appointments = [
        PabloAppointment(
            source_id=str(a["id"]),
            client_id=client_id,
            start=datetime.fromisoformat(a["start"]),
            end=datetime.fromisoformat(a["end"]),
            timezone=a.get("timezone") or "UTC",
            appointment_type=a.get("appointment_type") or "Session",
            status=a.get("status") or "confirmed",
            clinician_name=a.get("clinician_name"),
            place_of_service=a.get("place_of_service"),
            note_type=a.get("note_type") or "soap",
            service_code=a.get("service_code"),
            session_id=a.get("session_id"),
            path=path,
            digest=_digest(a),
        )
        for a in document.get("appointments") or []
    ]
    author_of = {a.session_id: a.clinician_name for a in appointments if a.session_id}

    def note(ref: dict[str, Any], session: dict[str, Any] | None) -> PabloNote:
        session_id = str(session["id"]) if session else None
        return PabloNote(
            source_id=str(ref["id"]),
            client_id=client_id,
            note_type=str(ref["note_type"]),
            restricted=bool(ref.get("restricted")),
            content=ref.get("final_content") or {},
            created_at=datetime.fromisoformat(ref["created_at"]),
            finalized_at=_when(ref.get("finalized_at")),
            session_id=session_id,
            session_date=_when(session["session_date"]) if session else None,
            author_name=author_of.get(session_id) if session_id else None,
            path=path,
            digest=_digest(ref),
        )

    notes = [
        note(s["document_reference"], s)
        for s in document.get("sessions") or []
        if s.get("document_reference")
    ]
    notes += [note(ref, None) for ref in document.get("standalone_notes") or []]
    diagnoses = [
        PabloDiagnosis(
            source_id=str(d["id"]),
            client_id=client_id,
            icd10_code=d.get("icd10_code"),
            description=d.get("description"),
            assessed_at=datetime.fromisoformat(d["assessed_at"]),
            confirmed=d.get("status") == "confirmed" and bool(d.get("icd10_code")),
            instrument=str(d.get("instrument") or ""),
            path=path,
            digest=_digest(d),
        )
        for d in document.get("diagnoses") or []
    ]
    return _Chart(
        clients=[client],
        notes=notes,
        appointments=appointments,
        diagnoses=diagnoses,
        documents=_documents(files, document, client_id, archive),
        intake_forms=sum(1 for kind in files.kinds.values() if kind == "intake_form"),
        not_landed=_not_landed(document),
    )


def _documents(
    files: _Files, document: dict[str, Any], client_id: str, archive: str
) -> list[PabloDocument]:
    listed = {d["archive_path"]: d for d in document.get("documents") or []}
    out: list[PabloDocument] = []
    for member, kind in files.kinds.items():
        if kind not in DOCUMENT_KINDS:
            continue
        entry = listed.get(member, {})
        name = member.rsplit("/", 1)[-1]
        out.append(
            PabloDocument(
                # A billing PDF has no id of its own; the chart and its name are its key.
                source_id=str(entry.get("id") or f"{client_id}:{member}"),
                client_id=client_id,
                kind=kind,
                category=entry.get("category") or "chart",
                filename=entry.get("filename") or name,
                content_type=entry.get("content_type") or "application/pdf",
                archive=archive,
                member=member,
                digest=_sha256(files.read(member)),
            )
        )
    return out


def _not_landed(document: dict[str, Any]) -> dict[str, int]:
    counts = {key: len(document.get(key) or []) for key in NOT_LANDED_LISTS}
    counts["transcripts"] = sum(1 for s in document.get("sessions") or [] if s.get("transcript"))
    return counts


# --------------------------------------------------------------------------- entry points


def _open(source: Path) -> _Files:
    if source.is_dir():
        return _Files(_directory(source), "")
    read, _ = _zip(source.read_bytes(), source.name, MAX_ARCHIVE_BYTES)
    return _Files(read, "")


def read_pablo_export(source: Path) -> PabloExportArchive:
    """Read a practice archive or one chart's archive, as a directory or a ZIP."""
    files = _open(Path(source))
    charts: list[_Chart] = []
    archives = [p for p, kind in files.kinds.items() if kind == "archive"]
    if archives:
        room = MAX_ARCHIVE_BYTES - files.size
        for path in archives:
            read, size = _zip(files.read(path), path, room)
            room -= size
            charts.append(_read_chart(_Files(read, f"{path}: "), path))
    elif "patient.json" in files.kinds:
        charts.append(_read_chart(files, ""))
    elif not any(kind == "csv" for kind in files.kinds.values()):
        raise PabloExportError("This is not a Pablo export: it holds no client records.")
    not_landed: dict[str, int] = {}
    for chart in charts:
        for key, count in chart.not_landed.items():
            not_landed[key] = not_landed.get(key, 0) + count
    return PabloExportArchive(
        root=str(source),
        schema_version=str(files.manifest["schema_version"]),
        files=files,
        clients=tuple(c for chart in charts for c in chart.clients),
        notes=tuple(n for chart in charts for n in chart.notes),
        appointments=tuple(a for chart in charts for a in chart.appointments),
        diagnoses=tuple(d for chart in charts for d in chart.diagnoses),
        documents=tuple(d for chart in charts for d in chart.documents),
        intake_forms=sum(chart.intake_forms for chart in charts),
        not_landed=tuple(sorted((k, v) for k, v in not_landed.items() if v)),
        has_audit_log="audit_log.csv" in files.kinds,
    )


def read_document(archive: PabloExportArchive, document: PabloDocument) -> bytes:
    """One document's bytes from the files the read verified, checked against its digest."""
    if document.archive:
        read, _ = _zip(archive.files.read(document.archive), document.archive, MAX_ARCHIVE_BYTES)
        data: bytes = read(document.member)
    else:
        data = archive.files.read(document.member)
    if _sha256(data) != document.digest:
        raise PabloExportError(f"{document.path} changed since the archive was read.")
    return data


__all__ = [
    "SOURCE_SYSTEM",
    "PabloAppointment",
    "PabloClient",
    "PabloDiagnosis",
    "PabloDocument",
    "PabloExportArchive",
    "PabloExportError",
    "PabloNote",
    "read_document",
    "read_pablo_export",
]
