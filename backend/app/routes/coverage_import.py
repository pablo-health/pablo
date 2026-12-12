# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Import insurance on file for many existing clients from one CSV.

* ``GET /api/patients/coverage/import/template`` — the CSV to fill in.
* ``POST /api/patients/coverage/import`` — apply a filled-in copy.
* ``GET /api/patients/coverage/import/uploads`` — the files kept after an import.
* ``POST .../uploads/{id}/import`` — apply a kept file again, its headers mapped to ours.
* ``DELETE .../uploads/{id}`` — delete a kept file now.

Practice owner or admin only, since one upload writes many charts. A kept file's
bytes are read only to import them, and never returned. A row
naming a client the caller cannot see reads exactly as one naming nobody.
The audit rows and logs carry counts and row ids, never a value from the file.
"""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile, status

from ..api_errors import BadRequestError
from ..auth.service import (
    TenantContext,
    get_tenant_context,
    require_active_subscription,
    require_baa_acceptance,
)
from ..db import create_standalone_session, get_db_session
from ..migration.readers.coverage_csv import CoverageCsvError, read_coverage_csv, template_csv
from ..models.audit import AuditAction, ResourceType
from ..models.coverage import (
    CoverageImportProblem,
    CoverageImportResponse,
    CoverageReimportRequest,
    CoverageUploadResponse,
)
from ..repositories import (
    get_patient_coverage_repository,
    get_patient_repository,
    get_payer_repository,
)
from ..services import AuditService, get_audit_service
from ..services.coverage_import import import_coverage
from ..services.coverage_uploads import CoverageUploadGoneError, CoverageUploadStore
from ..services.file_storage import file_storage_from_settings
from ..settings import Settings, get_settings
from ..utcnow import utc_now
from ._deps import read_capped_upload
from .users import require_practice_admin

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from ..db.coverage_upload_models import CoverageUploadRow
    from ..models import User
    from ..repositories.coverage import PatientCoverageRepository, PayerRepository
    from ..repositories.patient import PatientRepository

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/patients/coverage/import",
    tags=["patient-coverage"],
    dependencies=[Depends(require_active_subscription)],
)

# Module-level aliases so the signatures resolve at runtime (see routes/coverage.py).
PayersRepo = Annotated["PayerRepository", Depends(get_payer_repository)]
CoverageRepo = Annotated["PatientCoverageRepository", Depends(get_patient_coverage_repository)]
PatientsRepo = Annotated["PatientRepository", Depends(get_patient_repository)]
CurrentUser = Annotated["User", Depends(require_baa_acceptance)]
DbSession = Annotated["Session", Depends(get_db_session)]


def get_coverage_upload_store(
    tenant: Annotated[TenantContext, Depends(get_tenant_context)],
    session: DbSession,
    settings: Annotated[Settings, Depends(get_settings)],
) -> CoverageUploadStore | None:
    """None when the deployment has no documents bucket, so nothing is kept."""
    bucket = settings.patient_documents_gcs_bucket
    if not bucket:
        return None
    return CoverageUploadStore(
        session=session,
        open_session=lambda: create_standalone_session(tenant.practice_schema),
        storage=file_storage_from_settings(settings),
        bucket=bucket,
        prefix=tenant.practice_schema or "default",
        retention_days=settings.coverage_upload_retention_days,
    )


Store = Annotated[CoverageUploadStore | None, Depends(get_coverage_upload_store)]
_UPLOAD_NOT_FOUND = "Upload not found."

_TEMPLATE_NAME = "insurance-on-file-template.csv"


@router.get(
    "/template",
    dependencies=[Depends(require_baa_acceptance), Depends(require_practice_admin)],
)
def coverage_import_template() -> Response:
    """The header row and one made-up example row."""
    return Response(
        content=template_csv(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{_TEMPLATE_NAME}"'},
    )


@router.post(
    "",
    response_model=CoverageImportResponse,
    dependencies=[Depends(require_practice_admin)],
)
async def import_coverage_csv(
    file: UploadFile,
    request: Request,
    user: CurrentUser,
    patients: PatientsRepo,
    payers: PayersRepo,
    coverage: CoverageRepo,
    store: Store,
    audit: AuditService = Depends(get_audit_service),
) -> CoverageImportResponse:
    """Apply a filled-in template; the rows it could not apply say what to fix."""
    content = await read_capped_upload(file, frozenset({".csv"}))
    kept = None
    if store is not None:
        name = Path(file.filename or "").name
        kept = store.keep(user_id=user.id, file_name=name, data=content, now=utc_now())
    response, counts = _import(
        content, None, kept, user, request, (patients, payers, coverage), audit
    )
    audit.log(
        AuditAction.CLIENTS_COVERAGE_IMPORTED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id="import",
        changes=counts,
    )
    return response


@router.get(
    "/uploads",
    response_model=list[CoverageUploadResponse],
    dependencies=[Depends(require_baa_acceptance), Depends(require_practice_admin)],
)
def list_coverage_uploads(
    request: Request,
    user: CurrentUser,
    store: Store,
    audit: AuditService = Depends(get_audit_service),
) -> list[CoverageUploadResponse]:
    """The kept files, newest first; deleted ones stay listed with ``deleted_at``."""
    rows = store.list() if store is not None else []
    audit.log(
        AuditAction.CLIENTS_COVERAGE_UPLOADS_LISTED,
        user,
        request,
        resource_type=ResourceType.COVERAGE_UPLOAD,
        resource_id="list",
        changes={"count": len(rows)},
    )
    return [_upload_view(row) for row in rows]


@router.post(
    "/uploads/{upload_id}/import",
    response_model=CoverageImportResponse,
    dependencies=[Depends(require_practice_admin)],
)
def reimport_coverage_upload(
    upload_id: uuid.UUID,
    body: CoverageReimportRequest,
    request: Request,
    user: CurrentUser,
    patients: PatientsRepo,
    payers: PayersRepo,
    coverage: CoverageRepo,
    store: Store,
    audit: AuditService = Depends(get_audit_service),
) -> CoverageImportResponse:
    """Apply a kept file again, through the same import as a fresh upload."""
    try:
        opened = store.open(str(upload_id), utc_now()) if store is not None else None
    except CoverageUploadGoneError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "This file has been deleted.") from exc
    if opened is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _UPLOAD_NOT_FOUND)
    row, content = opened
    audit.log(
        AuditAction.CLIENTS_COVERAGE_UPLOAD_READ,
        user,
        request,
        resource_type=ResourceType.COVERAGE_UPLOAD,
        resource_id=row.id,
    )
    response, counts = _import(
        content, body.column_mapping, row, user, request, (patients, payers, coverage), audit
    )
    audit.log(
        AuditAction.CLIENTS_COVERAGE_IMPORTED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id="import",
        changes=counts,
    )
    return response


@router.delete(
    "/uploads/{upload_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_baa_acceptance), Depends(require_practice_admin)],
)
def delete_coverage_upload(
    upload_id: uuid.UUID,
    request: Request,
    user: CurrentUser,
    store: Store,
    audit: AuditService = Depends(get_audit_service),
) -> Response:
    """Delete a kept file now. Deleting one already gone succeeds."""
    row = store.delete(str(upload_id), utc_now()) if store is not None else None
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _UPLOAD_NOT_FOUND)
    audit.log(
        AuditAction.CLIENTS_COVERAGE_UPLOAD_DELETED,
        user,
        request,
        resource_type=ResourceType.COVERAGE_UPLOAD,
        resource_id=row.id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _upload_view(row: CoverageUploadRow) -> CoverageUploadResponse:
    return CoverageUploadResponse.model_validate(row, from_attributes=True)


def _import(
    content: bytes,
    mapping: dict[str, str] | None,
    kept: CoverageUploadRow | None,
    user: User,
    request: Request,
    repos: tuple[PatientRepository, PayerRepository, PatientCoverageRepository],
    audit: AuditService,
) -> tuple[CoverageImportResponse, dict[str, int | str]]:
    """Read and apply the file, and the counts for the import's audit row.

    ``kept`` records the outcome on its upload row.
    """
    try:
        parsed = read_coverage_csv(content, mapping)
    except CoverageCsvError as exc:
        if kept is not None:
            kept.file_problem = str(exc)
        raise BadRequestError(str(exc)) from exc

    patients, payers, coverage = repos
    result = import_coverage(parsed, user.id, patients, payers, coverage)
    for write in result.writes:
        audit.log(
            write.action,
            user,
            request,
            resource_type=ResourceType.PATIENT,
            resource_id=write.patient_id,
            changes={"coverage_id": write.coverage_id, "payer_id": write.payer_id},
        )
    counts = {
        "created": result.created,
        "updated": result.updated,
        "unchanged": result.unchanged,
        "rejected": len(result.rejected),
    }
    if kept is not None:
        kept.rows_imported = result.created + result.updated + result.unchanged
        kept.rows_needing_look = len(result.rejected)
        kept.file_problem = None
    # ``created`` is a LogRecord attribute, so the counts go under prefixed keys.
    logger.info("coverage_import_applied", extra={f"rows_{k}": v for k, v in counts.items()})
    response = CoverageImportResponse(
        **counts,
        rows=[
            CoverageImportProblem(row_number=p.row_number, problem=p.problem)
            for p in result.rejected
        ],
    )
    upload = {"upload_id": kept.id} if kept is not None else {}
    return response, {**counts, **upload}
