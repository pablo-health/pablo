# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The off-request malware scan of a file a patient uploaded.

The finalize route schedules :func:`scan_patient_upload` with ``BackgroundTasks``
when the row landed ``scan_status='pending'``. It runs after the response, so it
takes plain ids, opens its own sessions and arms the uploading patient as the
principal. No session is held while the scanner works.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import TYPE_CHECKING
from uuid import uuid4

from ..db import arm_current_patient_id, create_standalone_session, request_principal_restored
from ..models.audit import AuditAction, ResourceType
from ..repositories.postgres.audit import PostgresAuditRepository
from ..repositories.postgres.patient_document import PostgresPatientDocumentRepository
from ..settings import get_settings
from .audit_service import AuditService
from .file_storage import file_storage_from_settings
from .malware_scan import SCAN_PENDING, ScanVerdict, scanned_copy_name, scanner_from_settings
from .upload_sniff import SNIFF_BYTES, sniffed_mime_type

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ..repositories import PatientDocumentRepository
    from .file_storage import FileStorageProvider

logger = logging.getLogger(__name__)


@contextmanager
def _patient_scope(
    practice_schema: str, patient_id: str
) -> Iterator[tuple[PatientDocumentRepository, AuditService]]:
    """A repository and audit writer on a fresh session armed as the patient; commits on exit."""
    with request_principal_restored():
        session = create_standalone_session(practice_schema)
        try:
            arm_current_patient_id(session, patient_id)
            yield (
                PostgresPatientDocumentRepository(session),
                AuditService(PostgresAuditRepository(session)),
            )
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()


def scan_patient_upload(*, document_id: str, patient_id: str, practice_schema: str) -> None:
    """Scan one pending upload and record the verdict.

    The verdict belongs to a copy under a name no upload URL was signed for,
    so a later PUT to the upload URL cannot change the bytes it describes.
    Bytes that no longer begin the way finalize sniffed them are flagged
    without a copy. A scanner that raises counts as UNAVAILABLE. A flagged
    file keeps its object in storage and gets one DOCUMENT_SCAN_BLOCKED audit row.
    """
    settings = get_settings()
    bucket = settings.patient_documents_gcs_bucket
    with _patient_scope(practice_schema, patient_id) as (repo, _):
        document = repo.get_for_patient_principal(document_id, patient_id)
    if document is None or document.scan_status != SCAN_PENDING or not bucket:
        return

    storage = file_storage_from_settings(settings)
    uploaded = document.gcs_path
    copy: str | None = None
    try:
        data = storage.download_bytes(bucket=bucket, object_name=uploaded)
        if sniffed_mime_type(data[:SNIFF_BYTES]) != document.mime_type:
            # Put after finalize's sniff: the scanner asks about malware, not type.
            verdict = ScanVerdict.INFECTED
        else:
            name = scanned_copy_name(uploaded, uuid4().hex)
            storage.upload_bytes(
                bucket=bucket, object_name=name, data=data, content_type=document.mime_type
            )
            copy = name
            verdict = scanner_from_settings(settings).scan(data)
    except Exception:
        # Ids only: a scanner's error text can carry the filename.
        logger.warning("patient upload scan failed: document_id=%s", document_id)
        verdict = ScanVerdict.UNAVAILABLE

    with _patient_scope(practice_schema, patient_id) as (repo, audit):
        recorded = repo.record_scan_verdict(document_id, patient_id, verdict.value, gcs_path=copy)
        if recorded and verdict is ScanVerdict.INFECTED:
            audit.log_patient_principal_action(
                action=AuditAction.DOCUMENT_SCAN_BLOCKED,
                request=None,
                patient_id=patient_id,
                resource_type=ResourceType.PATIENT_DOCUMENT,
                resource_id=document_id,
            )
    if copy is not None:
        # The row now names one object; the other holds bytes nothing serves.
        _delete_quietly(storage, bucket, uploaded if recorded else copy, document_id)


def _delete_quietly(
    storage: FileStorageProvider, bucket: str, object_name: str, document_id: str
) -> None:
    try:
        storage.delete_all_versions(bucket=bucket, object_name=object_name)
    except Exception:
        logger.warning("patient upload scan left an object behind: document_id=%s", document_id)
