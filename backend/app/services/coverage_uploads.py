# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Coverage CSV uploads, kept in the documents bucket so an import can be re-run.

The bytes are read only here, server side, through :meth:`CoverageUploadStore.open`;
its caller writes the audit row. Nothing mints a URL to them. Rows are locked
while an upload is read or deleted, so a re-import and the expiry job never act on
the same file at once.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy import select

from ..db.coverage_upload_models import CoverageUploadRow

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from sqlalchemy.orm import Session

    from .file_storage import FileStorageProvider

_FOLDER = "coverage-imports"
_LIST_LIMIT = 100


class CoverageUploadGoneError(Exception):
    """The upload was deleted or has expired, so its file can no longer be read."""


@dataclass(frozen=True)
class CoverageUploadStore:
    session: Session
    #: Opens a session in the practice's schema for the row ``keep`` commits on its own.
    open_session: Callable[[], Session]
    storage: FileStorageProvider
    bucket: str
    #: The practice's folder in the bucket, its schema name.
    prefix: str
    retention_days: int

    def keep(
        self, *, user_id: str, file_name: str, data: bytes, now: datetime
    ) -> CoverageUploadRow | None:
        """Store the file and its row; None when the deployment keeps no uploads.

        The row commits first, on its own, so a request that fails later cannot
        leave a file that no row names and nothing would ever delete.
        """
        if self.retention_days == 0:
            return None
        upload_id = str(uuid.uuid4())
        object_name = f"{self.prefix}/{_FOLDER}/{upload_id}.csv"
        own = self.open_session()
        try:
            own.add(
                CoverageUploadRow(
                    id=upload_id,
                    uploaded_by_user_id=user_id,
                    uploaded_at=now,
                    file_name=file_name[-255:],
                    size_bytes=len(data),
                    object_name=object_name,
                    rows_imported=0,
                    rows_needing_look=0,
                    delete_after=now + timedelta(days=self.retention_days),
                )
            )
            own.commit()
        finally:
            own.close()
        # A row whose file never arrived reads as deleted and expires on its date.
        self.storage.upload_bytes(
            bucket=self.bucket, object_name=object_name, data=data, content_type="text/csv"
        )
        return self.session.get(CoverageUploadRow, upload_id)

    def list(self) -> list[CoverageUploadRow]:
        """The practice's uploads, newest first, deleted ones included."""
        query = select(CoverageUploadRow).order_by(CoverageUploadRow.uploaded_at.desc())
        return list(self.session.scalars(query.limit(_LIST_LIMIT)))

    def open(self, upload_id: str, now: datetime) -> tuple[CoverageUploadRow, bytes] | None:
        """The row and its file's bytes; None for an unknown id."""
        row = self._locked(upload_id)
        if row is None:
            return None
        if row.deleted_at is not None or row.delete_after <= now:
            raise CoverageUploadGoneError(upload_id)
        if self.storage.fetch_metadata(bucket=self.bucket, object_name=row.object_name) is None:
            raise CoverageUploadGoneError(upload_id)
        return row, self.storage.download_bytes(bucket=self.bucket, object_name=row.object_name)

    def delete(self, upload_id: str, now: datetime) -> CoverageUploadRow | None:
        """Delete the file and stamp the row; a second delete changes nothing."""
        row = self._locked(upload_id)
        if row is not None and row.deleted_at is None:
            _delete(self.session, self.storage, self.bucket, row, now)
        return row

    def _locked(self, upload_id: str) -> CoverageUploadRow | None:
        return self.session.get(
            CoverageUploadRow, upload_id, with_for_update=True, populate_existing=True
        )


def expire_uploads(
    session: Session, storage: FileStorageProvider, bucket: str, now: datetime, limit: int
) -> int:
    """Delete up to ``limit`` files past their date; rows another request holds wait."""
    query = (
        select(CoverageUploadRow)
        .where(CoverageUploadRow.deleted_at.is_(None), CoverageUploadRow.delete_after <= now)
        .order_by(CoverageUploadRow.delete_after)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    rows = list(session.scalars(query))
    for row in rows:
        _delete(session, storage, bucket, row, now)
    return len(rows)


def _delete(
    session: Session,
    storage: FileStorageProvider,
    bucket: str,
    row: CoverageUploadRow,
    now: datetime,
) -> None:
    storage.delete(bucket=bucket, object_name=row.object_name)
    row.deleted_at = now
    session.flush()
