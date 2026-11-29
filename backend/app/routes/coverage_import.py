# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Import insurance on file for many existing clients from one CSV.

* ``GET /api/patients/coverage/import/template`` — the CSV to fill in.
* ``POST /api/patients/coverage/import`` — apply a filled-in copy.

Practice owner or admin only, since one upload writes many charts. A row
naming a client the caller cannot see reads exactly as one naming nobody.
The audit rows and logs carry counts and row ids, never a value from the file.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Request, Response, UploadFile

from ..api_errors import BadRequestError
from ..auth.service import require_active_subscription, require_baa_acceptance
from ..migration.readers.coverage_csv import CoverageCsvError, read_coverage_csv, template_csv
from ..models.audit import AuditAction, ResourceType
from ..models.coverage import CoverageImportProblem, CoverageImportResponse
from ..repositories import (
    get_patient_coverage_repository,
    get_patient_repository,
    get_payer_repository,
)
from ..services import AuditService, get_audit_service
from ..services.coverage_import import import_coverage
from ._deps import read_capped_upload
from .users import require_practice_admin

if TYPE_CHECKING:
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
    audit: AuditService = Depends(get_audit_service),
) -> CoverageImportResponse:
    """Apply a filled-in template; the rows it could not apply say what to fix."""
    content = await read_capped_upload(file, frozenset({".csv"}))
    try:
        parsed = read_coverage_csv(content)
    except CoverageCsvError as exc:
        raise BadRequestError(str(exc)) from exc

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
    audit.log(
        AuditAction.CLIENTS_COVERAGE_IMPORTED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id="import",
        changes=counts,
    )
    # ``created`` is a LogRecord attribute, so the counts go under prefixed keys.
    logger.info("coverage_import_applied", extra={f"rows_{k}": v for k, v in counts.items()})
    return CoverageImportResponse(
        **counts,
        rows=[
            CoverageImportProblem(row_number=p.row_number, problem=p.problem)
            for p in result.rejected
        ],
    )
