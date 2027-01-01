# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Coverage on file: the practice's payer list and each client's plan.

Routes
------

Practice-level, no client attached (not a PHI surface, same posture as
``/api/practice/billing-profile``):

* ``GET /api/payers`` — the practice's payer list, for the picker and Settings.
* ``POST /api/payers`` — add a payer; deadlines default for the payer id.
* ``PATCH /api/payers/{payer_row_id}`` — edit a payer, deadlines included.
* ``GET /api/payers/{payer_row_id}/enrollments`` — where the practice stands
  with the payer for each electronic transaction.
* ``POST /api/payers/{payer_row_id}/enrollments`` — the "Enroll with payer"
  button: file whatever the payer needs that is not on file yet.
* ``POST /api/payers/enrollments/refresh`` — the "Check for updates" button:
  one clearinghouse listing covers every open request the practice has, so
  this answers for all payers at once rather than one at a time. Floored per
  practice (``app.claims.enrollment.REFRESH_FLOOR_SECONDS``) — a press inside
  the floor gets the previous pass's answer back instead of a second vendor
  call.

Putting a plan on file for a payer with no enrollments yet files them too,
on the way through (``app.claims.enrollment.enroll_if_new``); that never
fails the save.

Per client, audited (a plan is protected health information about a named
person, and reading or writing it is a patient-record access):

* ``GET /api/patients/{patient_id}/coverage`` — the active primary coverage.
* ``POST /api/patients/{patient_id}/coverage`` — put a plan on file. Names a
  payer already on the list, or adds one from the card on the way through.
* ``PATCH /api/patients/{patient_id}/coverage`` — edit the active coverage.
* ``DELETE /api/patients/{patient_id}/coverage`` — take it off file. The row
  is deactivated, not deleted: a claim filed under it still has something to
  point at.
* ``POST /api/patients/{patient_id}/coverage/verify`` — the chart card's
  re-verify button: run an eligibility check now, through the practice's
  own clearinghouse account, and return the coverage with the answer.

Saving a plan (here, or at intake) also queues that same check on the
post-save task queue when the practice's ``eligibility_auto_check`` setting
is on (the default). ``POST /api/internal/jobs/check-eligibility`` is where
the queue delivers it; it scopes itself to the tenant the same way the
SOAP-generation worker does and is reachable only by the Cloud Tasks
invoker.

Access
------

Changing the practice's payer list or its enrollment with a payer is a
practice-wide setting, so those writes take ``require_practice_admin``: the
practice owner or an admin the owner named, and 403 ``NOT_PRACTICE_ADMIN``
for any other clinician. Reading the list, and refreshing where open
requests stand, stay open to every clinician in the practice.

The client must be one the caller may bill or holds a grant on, read through
the billing read as the payments routes do (``claim_access.billed_client``);
anyone else gets **404, never 403**, as a 403 would confirm the id exists.

What is logged: the audit rows carry the coverage row id and the payer row
id. The member id, the subscriber's name and date of birth never reach a log
line or an audit payload.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import TYPE_CHECKING, Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel

from ..auth.service import (
    TenantContext,
    get_tenant_context,
    require_active_subscription,
    require_baa_acceptance,
    require_cloud_tasks_invoker,
)
from ..claims.clearinghouse import (
    ClearinghouseClient,
    ClearinghouseError,
    ClearinghouseRateLimitedError,
    ClearinghouseUnavailableError,
)
from ..claims.eligibility import (
    BillingIdentity,
    CoverageNotFoundError,
    EligibilityAutoCheck,
    EligibilityCheckFailedError,
    EligibilityDeps,
    EligibilityNotPossibleError,
    eligibility_actor_type,
    eligibility_audit_changes,
    get_eligibility_auto_check,
    load_billing_identity,
    run_eligibility,
    summary_for_coverage,
)
from ..claims.eligibility_changes import changes_for_coverage
from ..claims.eligibility_schedule import has_upcoming_visit
from ..claims.enrollment import (
    ONE_CLICK,
    BillingProfileIncompleteError,
    PayerNotInDirectoryError,
    clearinghouse_client_for_practice,
    enroll_if_new,
    enrollment_process,
    enrollment_request,
    list_enrollments,
    moves_every_npi_under_the_tax_id,
    refresh_enrollment,
    refresh_enrollments_throttled,
    request_enrollments,
    required_transactions,
)
from ..claims.enrollment_tasks import (
    Answer,
    DocumentRejectedError,
    MissingAnswerError,
    Upload,
    answer_task,
)
from ..db import arm_current_user_id, get_db_session, set_tenant_schema
from ..models.audit import AuditAction, ResourceType
from ..models.coverage import (
    CoverageResponse,
    CreateCoverageRequest,
    CreatePayerRequest,
    EnrollmentDocumentResponse,
    EnrollmentDocumentUrlResponse,
    EnrollmentTaskFieldResponse,
    EnrollmentTaskLinkResponse,
    EnrollmentTaskListResponse,
    EnrollmentTaskResponse,
    EnrollmentTransactionType,
    PatientCoverage,
    Payer,
    PayerEnrollmentListResponse,
    PayerEnrollmentRefreshResponse,
    PayerEnrollmentResponse,
    PayerListResponse,
    PayerResponse,
    UpdateCoverageRequest,
    UpdatePayerRequest,
)
from ..models.eligibility import (
    EligibilityTrigger,  # noqa: TC001 — Pydantic resolves the field type at runtime
)
from ..repositories import (
    get_patient_coverage_repository,
    get_patient_repository,
    get_payer_repository,
    get_user_repository,
)
from ..repositories.coverage import ActiveCoverageExistsError
from ..services import AuditService, get_audit_service
from ..services.coverage_intake import new_payer
from ..services.session_generation_worker import resolve_tenant_for_user
from ..utcnow import utc_now
from ._deps import client_not_found, visible_patient
from .claim_access import BillingClients, billed_client
from .users import require_practice_admin

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from ..db.models import PayerEnrollmentRow
    from ..models import User
    from ..models.claims_transport import Enrollment, EnrollmentTask
    from ..repositories.coverage import PatientCoverageRepository, PayerRepository
    from ..repositories.patient import PatientRepository
    from ..repositories.user import UserRepository

logger = logging.getLogger(__name__)

payers_router = APIRouter(
    prefix="/api/payers",
    tags=["payers"],
    dependencies=[Depends(require_active_subscription)],
)
router = APIRouter(prefix="/api/patients", tags=["patient-coverage"])
jobs_router = APIRouter(prefix="/api/internal/jobs", tags=["patient-coverage"])

# Every injected type is declared as a module-level ``Annotated`` alias, and
# every handler below annotates with one. A bare TYPE_CHECKING-only name left
# in a signature (``repo: UserRepository = Depends(...)``) makes the whole
# signature unresolvable, and the framework then falls back to reading each
# unresolved name as a query parameter — including the aliases either side of
# it, which are not query parameters at all. The routes still serve; only the
# OpenAPI document, which has to describe those phantom parameters, breaks.
PayersRepo = Annotated["PayerRepository", Depends(get_payer_repository)]
CoverageRepo = Annotated["PatientCoverageRepository", Depends(get_patient_coverage_repository)]
PatientsRepo = Annotated["PatientRepository", Depends(get_patient_repository)]
CurrentUser = Annotated["User", Depends(require_baa_acceptance)]
UsersRepo = Annotated["UserRepository", Depends(get_user_repository)]
DbSession = Annotated["Session", Depends(get_db_session)]
AutoCheck = Annotated[EligibilityAutoCheck, Depends(get_eligibility_auto_check)]

_NO_COVERAGE = "No coverage on file."
_PAYER_NOT_FOUND = "Payer not found."

#: Coverage fields an edit can change without making the stored eligibility
#: answer stale. Everything else describes who the payer is or who the
#: subscriber is — a different question, so the old answer to the old one is
#: discarded and asked again.
_ANSWER_KEEPING_FIELDS = frozenset({"copay_override_cents"})
_CLEARINGHOUSE_BUSY = "The clearinghouse is not answering right now. Try again in a minute."


def get_clearinghouse_client(
    ctx: TenantContext = Depends(get_tenant_context),
) -> ClearinghouseClient | None:
    """The practice's clearinghouse account, or ``None`` when none is configured."""
    return clearinghouse_client_for_practice(ctx.practice_id)


def get_billing_identity(user: CurrentUser) -> BillingIdentity | None:
    """Who the 270 is asked as: the practice's billing NPI, else the clinician's."""
    return load_billing_identity(get_db_session(), user)


def get_enrollment_trigger(
    ctx: TenantContext = Depends(get_tenant_context),
) -> Callable[[str, str], None]:
    """What a coverage save does about enrolling with its payer.

    A dependency so the coverage tests, which run on in-memory repositories,
    can swap the clearinghouse-backed trigger for a recorder.
    """

    def trigger(payer_row_id: str, user_id: str) -> None:
        enroll_if_new(get_db_session(), ctx.practice_id, payer_row_id=payer_row_id, user_id=user_id)

    return trigger


EnrollmentTrigger = Annotated["Callable[[str, str], None]", Depends(get_enrollment_trigger)]
Clearinghouse = Annotated[ClearinghouseClient | None, Depends(get_clearinghouse_client)]


def _to_payer_response(payer: Payer) -> PayerResponse:
    return PayerResponse(**payer.model_dump())


def _to_coverage_response(coverage: PatientCoverage, payer: Payer) -> CoverageResponse:
    fields = coverage.model_dump(
        exclude={"payer_id", "last_271", "previous_271", "previous_verified_at"}
    )
    return CoverageResponse(
        payer=_to_payer_response(payer),
        eligibility=summary_for_coverage(coverage),
        eligibility_changes=changes_for_coverage(coverage),
        **fields,
    )


def _require_payer(payers: PayerRepository, payer_row_id: str) -> Payer:
    payer = payers.get(payer_row_id)
    if payer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_PAYER_NOT_FOUND)
    return payer


def _require_active_coverage(
    coverage: PatientCoverageRepository, patient_id: str
) -> PatientCoverage:
    active = coverage.get_active(patient_id)
    if active is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_COVERAGE)
    return active


# ---------------------------------------------------------------------------
# Payers
# ---------------------------------------------------------------------------


@payers_router.get("", response_model=PayerListResponse)
def list_payers(
    payers: PayersRepo,
    _ctx: TenantContext = Depends(get_tenant_context),
) -> PayerListResponse:
    """The practice's payer list, by name."""
    data = [_to_payer_response(payer) for payer in payers.list()]
    return PayerListResponse(data=data, total=len(data))


class PayerDirectoryMatch(BaseModel):
    """One payer the clearinghouse directory knows about.

    ``requires_enrollment`` is the useful part and the reason this endpoint
    exists rather than a bare name search: the directory says, per transaction,
    whether the practice has to file an enrollment before it can use it. Told
    at pick time, that turns "add a payer" into "add a payer and see what it
    will ask of you" — told afterwards, it is a surprise.
    """

    payer_id: str
    name: str
    aliases: list[str] = []
    #: Transaction types this payer needs an enrollment request for, using the
    #: same names the enrollment surface uses: "837P", "270", "835".
    requires_enrollment: list[str] = []
    #: Transaction types where enrolling moves EVERY NPI under the practice's
    #: tax id, not just its own — colleagues included. Only when the directory
    #: says the payer supports TIN aggregation and not NPI; a payer offering
    #: both can be asked for the narrow one and carries no such consequence.
    moves_whole_tax_id: list[str] = []
    #: How long the payer takes to answer, per transaction, in the vendor's own
    #: words: INSTANT / HOURS / DAYS / WEEKS / OVER_4_WEEKS. Absent when the
    #: directory does not say, which must not be rendered as "quick".
    answer_timeframes: dict[str, str] = {}
    #: Transaction types that need nothing from the practice to file
    #: (the vendor's ONE_CLICK). The rest will stop and ask for something.
    files_without_asking: list[str] = []
    #: True when this payer wants a PTAN. Known up front rather than
    #: discovered days later when a request stops on a task.
    ptan_required: bool = False
    #: True when the practice already has this payer on its list, so the
    #: surface can say "already added" rather than offering a duplicate.
    already_added: bool = False


class PayerDirectoryResponse(BaseModel):
    matches: list[PayerDirectoryMatch]
    #: True when the clearinghouse is not reachable. The surface keeps the
    #: hand-typed path open rather than treating a vendor outage as "no such
    #: payer" — those are different answers and lead her to different actions.
    unavailable: bool = False


@payers_router.get("/directory", response_model=PayerDirectoryResponse)
def search_payer_directory(
    payers: PayersRepo,
    q: str,
    client: ClearinghouseClient | None = Depends(get_clearinghouse_client),
) -> PayerDirectoryResponse:
    """Find a payer by name in the clearinghouse's directory.

    The directory is the authority on which payers exist and what they need,
    which is why she should pick from it rather than type a code: 60054 is
    Aetna, and nobody knows that from memory. A wrong code is only discovered
    when an enrollment is filed against it.

    A clearinghouse that is not configured or not answering comes back as
    ``unavailable`` rather than as an empty result. "We cannot ask right now"
    and "no such payer" send her to different places, and conflating them would
    tell her to check a name that was never the problem.
    """
    if client is None:
        return PayerDirectoryResponse(matches=[], unavailable=True)

    try:
        hits = client.search_payers(q)
    except Exception:
        logger.warning("payer_directory_search_failed")
        return PayerDirectoryResponse(matches=[], unavailable=True)

    existing = {payer.payer_id for payer in payers.list()}
    return PayerDirectoryResponse(
        matches=[
            PayerDirectoryMatch(
                payer_id=hit.primaryPayerId,
                name=hit.displayName,
                aliases=hit.aliases,
                requires_enrollment=required_transactions(hit.transactionSupport),
                moves_whole_tax_id=[
                    tx
                    for tx in required_transactions(hit.transactionSupport)
                    if moves_every_npi_under_the_tax_id(hit, tx)
                ],
                answer_timeframes={
                    tx: process.timeframe
                    for tx in required_transactions(hit.transactionSupport)
                    if (process := enrollment_process(hit, tx)) is not None
                    and process.timeframe is not None
                },
                files_without_asking=[
                    tx
                    for tx in required_transactions(hit.transactionSupport)
                    if (process := enrollment_process(hit, tx)) is not None
                    and process.type == ONE_CLICK
                ],
                ptan_required=hit.enrollment.ptanRequired,
                already_added=hit.primaryPayerId in existing,
            )
            for hit in hits
        ]
    )


@payers_router.post(
    "",
    response_model=PayerResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_practice_admin)],
)
def create_payer(
    payload: CreatePayerRequest,
    payers: PayersRepo,
    _ctx: TenantContext = Depends(get_tenant_context),
) -> PayerResponse:
    """Add a payer. A carve-out must name a payer already on the list."""
    if payload.carveout_of is not None:
        _require_payer(payers, payload.carveout_of)
    payer = payers.create(
        new_payer(
            name=payload.name,
            payer_id=payload.payer_id,
            is_carveout=payload.is_carveout,
            carveout_of=payload.carveout_of,
            timely_filing_days=payload.timely_filing_days,
            corrected_claim_days=payload.corrected_claim_days,
            appeal_days=payload.appeal_days,
        )
    )
    return _to_payer_response(payer)


@payers_router.patch(
    "/{payer_row_id}",
    response_model=PayerResponse,
    dependencies=[Depends(require_practice_admin)],
)
def update_payer(
    payer_row_id: str,
    payload: UpdatePayerRequest,
    payers: PayersRepo,
    _ctx: TenantContext = Depends(get_tenant_context),
) -> PayerResponse:
    """Edit a payer. Partial: a field the caller did not send keeps its value."""
    payer = _require_payer(payers, payer_row_id)
    changes = payload.model_dump(exclude_unset=True)
    carveout_of = changes.get("carveout_of")
    if carveout_of is not None:
        if carveout_of == payer.id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="A payer cannot be a carve-out of itself.",
            )
        _require_payer(payers, carveout_of)
    updated = payers.update(payer.model_copy(update=changes))
    return _to_payer_response(updated)


def _to_enrollment_response(row: PayerEnrollmentRow) -> PayerEnrollmentResponse:
    return PayerEnrollmentResponse(
        transaction_type=row.transaction_type,  # type: ignore[arg-type]  # CHECK-constrained column
        vendor_request_id=row.vendor_request_id,
        status=row.status,  # type: ignore[arg-type]  # CHECK-constrained column
        instructions=row.instructions,
        updated_at=row.updated_at,
    )


def _enrollments_response(
    session: Session, payers: PayerRepository, payer_row_id: str
) -> PayerEnrollmentListResponse:
    payer = _require_payer(payers, payer_row_id)
    rows = list_enrollments(session, payer.id)
    return PayerEnrollmentListResponse(
        data=[_to_enrollment_response(row) for row in rows],
        enrollment_status=payer.enrollment_status,
    )


@payers_router.get("/{payer_row_id}/enrollments", response_model=PayerEnrollmentListResponse)
def get_payer_enrollments(
    payer_row_id: str,
    payers: PayersRepo,
    session: DbSession,
    _ctx: TenantContext = Depends(get_tenant_context),
) -> PayerEnrollmentListResponse:
    """Where the practice stands with this payer, per transaction."""
    return _enrollments_response(session, payers, payer_row_id)


@payers_router.post(
    "/{payer_row_id}/enrollments",
    response_model=PayerEnrollmentListResponse,
    dependencies=[Depends(require_practice_admin)],
)
def request_payer_enrollments(
    payer_row_id: str,
    payers: PayersRepo,
    session: DbSession,
    client: Clearinghouse,
    ctx: TenantContext = Depends(get_tenant_context),
) -> PayerEnrollmentListResponse:
    """Enroll with the payer: file every request it needs that is not on file.

    Answers with the full set afterwards, so a second press is harmless. The
    reasons it cannot file are each their own status: no clearinghouse
    configured or reachable (503), a billing profile still missing fields or
    a payer id the directory does not know (422, naming what is missing).
    """
    payer = _require_payer(payers, payer_row_id)
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No clearinghouse account is configured for this practice.",
        )
    try:
        request_enrollments(session, client, payer_row_id=payer.id, user_id=ctx.user_id)
    except (BillingProfileIncompleteError, PayerNotInDirectoryError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    except ClearinghouseUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The clearinghouse could not be reached. Try again later.",
        ) from exc
    except ClearinghouseError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The clearinghouse refused the enrollment request.",
        ) from exc
    return _enrollments_response(session, payers, payer_row_id)


# Open to every clinician, unlike the enrollment writes around it: a refresh
# files nothing and answers nothing. It asks the clearinghouse where requests
# already on file stand and records what it reports, which is what reading a
# single enrollment already does for anyone in the practice.
@payers_router.post("/enrollments/refresh", response_model=PayerEnrollmentRefreshResponse)
def refresh_payer_enrollments(
    session: DbSession,
    client: Clearinghouse,
    ctx: TenantContext = Depends(get_tenant_context),
) -> PayerEnrollmentRefreshResponse:
    """Check every open request in one listing; answer with how many changed.

    Practice-scoped, not per payer: a listing already covers every payer the
    practice has an open request with, so asking per payer would cost N
    vendor calls to answer one question. Floored per practice — a press
    inside the floor gets the previous pass's answer back, marked
    ``throttled``, with no second vendor call.
    """
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No clearinghouse account is configured for this practice.",
        )
    try:
        outcome = refresh_enrollments_throttled(session, client, practice_id=ctx.practice_id)
    except ClearinghouseUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_CLEARINGHOUSE_BUSY
        ) from exc
    except ClearinghouseError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The clearinghouse refused the refresh.",
        ) from exc
    return PayerEnrollmentRefreshResponse(
        changed=outcome.changed, checked_at=outcome.checked_at, throttled=outcome.throttled
    )


# ---------------------------------------------------------------------------
# What the payer is waiting for
# ---------------------------------------------------------------------------

#: The clearinghouse takes PDFs and nothing else. Both the type and the size
#: are checked here, so a file it was always going to refuse is refused while
#: the practice is still looking at the form rather than two requests later.
MAX_ENROLLMENT_DOCUMENT_BYTES = 10 * 1024 * 1024
_PDF_MAGIC = b"%PDF-"

_NO_ENROLLMENT = "No enrollment has been filed with this payer for that transaction."
_TASK_NOT_OPEN = "That task is not waiting on this practice."
_DOCUMENT_NOT_ON_ENROLLMENT = "No such document on this enrollment."
_NO_LINK_TO_RESOLVE = "No clearinghouse-hosted link at that position on this task."
_NOT_A_PDF = "The clearinghouse only takes PDFs."
_DOCUMENT_TOO_BIG = "That document is too large to send. The limit is 10 MB."
_NO_CLEARINGHOUSE = "No clearinghouse account is configured for this practice."
_CLEARINGHOUSE_REFUSED = "The clearinghouse would not answer about this enrollment."


def _require_clearinghouse(client: ClearinghouseClient | None) -> ClearinghouseClient:
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_NO_CLEARINGHOUSE
        )
    return client


def _require_enrollment_row(
    session: Session,
    payers: PayerRepository,
    payer_row_id: str,
    transaction_type: str,
) -> PayerEnrollmentRow:
    payer = _require_payer(payers, payer_row_id)
    row = enrollment_request(session, payer.id, transaction_type)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_ENROLLMENT)
    return row


def _read_enrollment(
    session: Session,
    client: ClearinghouseClient,
    row: PayerEnrollmentRow,
    user_id: str,
) -> Enrollment:
    """The enrollment as the clearinghouse has it now, with the row brought up to it."""
    try:
        enrollment = refresh_enrollment(session, client, row)
    except ClearinghouseUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_CLEARINGHOUSE_BUSY
        ) from exc
    except ClearinghouseError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=_CLEARINGHOUSE_REFUSED
        ) from exc
    # The refresh arms the session as whoever filed the request, so that the
    # reminder a status change writes lands under their row policy. Whoever is
    # reading the tasks is somebody else as often as not; hand it back.
    arm_current_user_id(session, user_id)
    return enrollment


def _to_task_response(task: EnrollmentTask, client: ClearinghouseClient) -> EnrollmentTaskResponse:
    manual = task.definition.manualTask if task.definition else None
    return EnrollmentTaskResponse(
        id=task.id,
        instructions=manual.instructions if manual else None,
        links=[
            EnrollmentTaskLinkResponse(
                label=link.label,
                url=link.url,
                resolvable=client.hosts_enrollment_documents(link.url),
            )
            for link in (manual.links if manual else [])
        ],
        fields=[
            EnrollmentTaskFieldResponse(
                key=wanted.key,
                label=wanted.label,
                field_type=wanted.fieldType,
                description=wanted.description,
            )
            for wanted in task.fields
        ],
    )


def _tasks_response(
    row: PayerEnrollmentRow, enrollment: Enrollment, client: ClearinghouseClient
) -> EnrollmentTaskListResponse:
    return EnrollmentTaskListResponse(
        data=[_to_task_response(task, client) for task in enrollment.open_tasks()],
        status=row.status,  # type: ignore[arg-type]  # CHECK-constrained column
        documents=[
            EnrollmentDocumentResponse(id=doc.id, name=doc.name, status=doc.status)
            for doc in enrollment.documents
        ],
    )


def _typed_answers(values: str) -> dict[str, str]:
    """The JSON object of typed answers that rode alongside the files."""
    try:
        parsed = json.loads(values or "{}")
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The typed answers were not readable.",
        ) from exc
    if not isinstance(parsed, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in parsed.items()
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Every typed answer has to be a piece of text.",
        )
    return parsed


def _uploads(keys: list[str] | None, files: list[UploadFile] | None) -> dict[str, Upload]:
    """Pair each PDF with the field it answers, reading it no further than the limit.

    The pairing is positional because the keys belong to the payer, not to
    us: they cannot be declared as named parts ahead of time.
    """
    keys = keys or []
    files = files or []
    if len(keys) != len(files):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Every uploaded document needs to say which field it answers.",
        )
    uploads: dict[str, Upload] = {}
    for key, upload in zip(keys, files, strict=True):
        content = upload.file.read(MAX_ENROLLMENT_DOCUMENT_BYTES + 1)
        if len(content) > MAX_ENROLLMENT_DOCUMENT_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=_DOCUMENT_TOO_BIG,
            )
        if not content.startswith(_PDF_MAGIC):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=_NOT_A_PDF
            )
        uploads[key] = Upload(filename=upload.filename or f"{key}.pdf", content=content)
    return uploads


@payers_router.get(
    "/{payer_row_id}/enrollments/{transaction_type}/tasks",
    response_model=EnrollmentTaskListResponse,
)
def get_enrollment_tasks(
    payer_row_id: str,
    transaction_type: EnrollmentTransactionType,
    payers: PayersRepo,
    session: DbSession,
    client: Clearinghouse,
    ctx: TenantContext = Depends(get_tenant_context),
) -> EnrollmentTaskListResponse:
    """What the payer is still waiting on, read from the clearinghouse.

    Read live rather than from the row, because what a task *wants* — its
    fields, and therefore the form the practice fills in — is only ever on
    the clearinghouse's copy. Reading also records the status it reports, so
    a request that has moved on its own stops showing as blocked the moment
    somebody looks at it.
    """
    row = _require_enrollment_row(session, payers, payer_row_id, transaction_type)
    reachable = _require_clearinghouse(client)
    enrollment = _read_enrollment(session, reachable, row, ctx.user_id)
    return _tasks_response(row, enrollment, reachable)


@payers_router.post(
    "/{payer_row_id}/enrollments/{transaction_type}/tasks/{task_id}",
    response_model=EnrollmentTaskListResponse,
    dependencies=[Depends(require_practice_admin)],
)
def answer_enrollment_task(
    payer_row_id: str,
    transaction_type: EnrollmentTransactionType,
    task_id: str,
    payers: PayersRepo,
    session: DbSession,
    client: Clearinghouse,
    values: Annotated[str, Form()] = "{}",
    document_fields: Annotated[list[str] | None, Form()] = None,
    documents: Annotated[list[UploadFile] | None, File()] = None,
    ctx: TenantContext = Depends(get_tenant_context),
) -> EnrollmentTaskListResponse:
    """Answer one task and mark it done, without a clearinghouse login.

    Multipart, because half of an answer is files. ``values`` is a JSON
    object of the typed answers under the task's own field keys;
    ``document_fields`` and ``documents`` are parallel lists pairing a field
    key with the PDF that answers it.

    Answers whole or not at all. A missing field is refused before a byte is
    sent (422), and a document the clearinghouse could not take leaves the
    task open (502) rather than completing it against a file that is not
    there.
    """
    row = _require_enrollment_row(session, payers, payer_row_id, transaction_type)
    reachable = _require_clearinghouse(client)
    text = _typed_answers(values)
    uploads = _uploads(document_fields, documents)

    enrollment = _read_enrollment(session, reachable, row, ctx.user_id)
    task = next(
        (item for item in enrollment.tasks if item.id == task_id and item.needs_the_practice),
        None,
    )
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_TASK_NOT_OPEN)

    try:
        answer_task(reachable, enrollment, task, Answer(text=text, documents=uploads))
    except MissingAnswerError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The payer still needs: " + ", ".join(exc.keys),
        ) from exc
    except DocumentRejectedError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The clearinghouse could not take the document. The task is still open.",
        ) from exc
    except ClearinghouseUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_CLEARINGHOUSE_BUSY
        ) from exc
    except ClearinghouseError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=_CLEARINGHOUSE_REFUSED
        ) from exc

    return _tasks_response(row, _read_enrollment(session, reachable, row, ctx.user_id), reachable)


@payers_router.get(
    "/{payer_row_id}/enrollments/{transaction_type}/tasks/{task_id}/links/{link_index}",
    response_model=EnrollmentDocumentUrlResponse,
)
def resolve_enrollment_task_link(
    payer_row_id: str,
    transaction_type: EnrollmentTransactionType,
    task_id: str,
    link_index: int,
    payers: PayersRepo,
    session: DbSession,
    client: Clearinghouse,
    ctx: TenantContext = Depends(get_tenant_context),
) -> EnrollmentDocumentUrlResponse:
    """Open a task link the clearinghouse hosts: the short-lived URL to fetch it from.

    Addressed by position in the task's own list of links, and that is the
    whole security argument: the URL is never taken from the caller, so no
    request can make the account key go somewhere the clearinghouse did not
    put in front of this practice. A link to the open web needs no help and
    is not served here — the browser already has ``url``.
    """
    row = _require_enrollment_row(session, payers, payer_row_id, transaction_type)
    reachable = _require_clearinghouse(client)
    enrollment = _read_enrollment(session, reachable, row, ctx.user_id)
    task = next((item for item in enrollment.tasks if item.id == task_id), None)
    manual = task.definition.manualTask if task and task.definition else None
    links = manual.links if manual else []
    if not 0 <= link_index < len(links) or not reachable.hosts_enrollment_documents(
        links[link_index].url
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_LINK_TO_RESOLVE)
    try:
        download = reachable.resolve_enrollment_link(links[link_index].url)
    except ClearinghouseUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_CLEARINGHOUSE_BUSY
        ) from exc
    except ClearinghouseError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=_CLEARINGHOUSE_REFUSED
        ) from exc
    return EnrollmentDocumentUrlResponse(url=download.downloadUrl)


@payers_router.get(
    "/{payer_row_id}/enrollments/{transaction_type}/documents/{document_id}",
    response_model=EnrollmentDocumentUrlResponse,
)
def get_enrollment_document_url(
    payer_row_id: str,
    transaction_type: EnrollmentTransactionType,
    document_id: str,
    payers: PayersRepo,
    session: DbSession,
    client: Clearinghouse,
    ctx: TenantContext = Depends(get_tenant_context),
) -> EnrollmentDocumentUrlResponse:
    """Where to fetch one of this enrollment's PDFs — the form to sign, or the signed one back.

    The document has to be on *this* practice's enrollment before a URL is
    handed out: the vendor's document ids are global, and a bare
    ``GET /documents/{id}`` would be an invitation to guess at another
    practice's paperwork.
    """
    row = _require_enrollment_row(session, payers, payer_row_id, transaction_type)
    reachable = _require_clearinghouse(client)
    enrollment = _read_enrollment(session, reachable, row, ctx.user_id)
    if enrollment.document(document_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=_DOCUMENT_NOT_ON_ENROLLMENT
        )
    try:
        download = reachable.download_enrollment_document(document_id)
    except ClearinghouseUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_CLEARINGHOUSE_BUSY
        ) from exc
    except ClearinghouseError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=_CLEARINGHOUSE_REFUSED
        ) from exc
    return EnrollmentDocumentUrlResponse(url=download.downloadUrl)


# ---------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------


@router.get("/{patient_id}/coverage", response_model=CoverageResponse)
def get_coverage(
    patient_id: str,
    request: Request,
    user: CurrentUser,
    coverage: CoverageRepo,
    payers: PayersRepo,
    clients: BillingClients,
    audit: AuditService = Depends(get_audit_service),
) -> CoverageResponse:
    """The client's active primary coverage.

    404 when there is none, matching the unknown-client shape: "is there a
    plan on file" is answered by an absent resource rather than an empty
    object every caller would have to special-case.
    """
    billed_client(clients, patient_id, client_not_found)
    active = _require_active_coverage(coverage, patient_id)
    payer = _require_payer(payers, active.payer_id)

    audit.log(
        AuditAction.PATIENT_COVERAGE_VIEWED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        changes={"coverage_id": active.id, "payer_id": payer.id},
    )
    return _to_coverage_response(active, payer)


@router.post(
    "/{patient_id}/coverage",
    response_model=CoverageResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_coverage(
    patient_id: str,
    payload: CreateCoverageRequest,
    request: Request,
    user: CurrentUser,
    coverage: CoverageRepo,
    payers: PayersRepo,
    clients: BillingClients,
    enroll: EnrollmentTrigger,
    auto_check: AutoCheck,
    audit: AuditService = Depends(get_audit_service),
) -> CoverageResponse:
    """Put a plan on file for a client.

    409 when the client already has an active coverage — edit that one, or
    take it off file first. One active primary coverage per client is the
    rule, and the database enforces it too.

    Queues an eligibility check when the practice has auto-check on; the
    answer lands on the row and shows on the next read. A payer with no
    enrollments on file gets them requested on the way through, so the
    practice is enrolled by the time a claim is ready.
    """
    billed_client(clients, patient_id, client_not_found)
    if coverage.get_active(patient_id) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This client already has coverage on file.",
        )

    if payload.new_payer is not None:
        payer = payers.create(
            new_payer(name=payload.new_payer.name, payer_id=payload.new_payer.payer_id)
        )
    else:
        payer = _require_payer(payers, payload.payer_id or "")

    now = utc_now()
    try:
        created = coverage.create(
            PatientCoverage(
                id=str(uuid.uuid4()),
                patient_id=patient_id,
                payer_id=payer.id,
                created_at=now,
                updated_at=now,
                **payload.model_dump(exclude={"payer_id", "new_payer"}),
            )
        )
    except ActiveCoverageExistsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This client already has coverage on file.",
        ) from exc

    audit.log(
        AuditAction.PATIENT_COVERAGE_CREATED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        changes={"coverage_id": created.id, "payer_id": payer.id},
    )
    auto_check(created.id, user.id, "save")
    enroll(payer.id, user.id)
    return _to_coverage_response(created, payer)


@router.patch("/{patient_id}/coverage", response_model=CoverageResponse)
def update_coverage(
    patient_id: str,
    payload: UpdateCoverageRequest,
    request: Request,
    user: CurrentUser,
    coverage: CoverageRepo,
    payers: PayersRepo,
    clients: BillingClients,
    enroll: EnrollmentTrigger,
    auto_check: AutoCheck,
    audit: AuditService = Depends(get_audit_service),
) -> CoverageResponse:
    """Edit the active coverage. Partial: an omitted field, or one sent unchanged, keeps its value.

    A changed plan is a different question to the payer, so the stored
    eligibility answer is cleared and (with auto-check on) asked again.
    Switching to a payer with no enrollments on file requests them, as a
    create would.

    The copay override is the exception: it says what this practice
    collects, not who the payer is, so editing it keeps the stored answer:
    the very figure the override falls back to.
    """
    billed_client(clients, patient_id, client_not_found)
    active = _require_active_coverage(coverage, patient_id)

    sent = payload.model_dump(exclude_unset=True)
    changes = {k: v for k, v in sent.items() if getattr(active, k) != v}
    if changes.get("payer_id") is not None:
        _require_payer(payers, changes["payer_id"])
    asks_again = bool(set(changes) - _ANSWER_KEEPING_FIELDS)
    updated = coverage.update(active.model_copy(update=changes))
    if asks_again:
        updated = coverage.shift_answer(updated.id, None, None)
    payer = _require_payer(payers, updated.payer_id)

    audit.log(
        AuditAction.PATIENT_COVERAGE_UPDATED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        changes={"coverage_id": updated.id, "payer_id": payer.id},
    )
    if asks_again:
        auto_check(updated.id, user.id, "save")
    if payer.id != active.payer_id:
        enroll(payer.id, user.id)
    return _to_coverage_response(updated, payer)


@router.post("/{patient_id}/coverage/verify", response_model=CoverageResponse)
def verify_coverage(
    patient_id: str,
    request: Request,
    user: CurrentUser,
    coverage: CoverageRepo,
    payers: PayersRepo,
    patients: PatientsRepo,
    client: ClearinghouseClient | None = Depends(get_clearinghouse_client),
    identity: BillingIdentity | None = Depends(get_billing_identity),
    audit: AuditService = Depends(get_audit_service),
) -> CoverageResponse:
    """Run an eligibility check now and return the coverage with the answer.

    409 when the practice cannot ask yet (no clearinghouse account, no NPI,
    a payer with no electronic id) — the detail says which, and nothing was
    sent. 503 when the clearinghouse is unreachable or rate-limiting; 502
    when it refused the inquiry outright. An AAA rejection from the payer
    is not an error here: it is stored and rendered as the check's answer.

    The check discloses the client to the payer, so it is audited whenever
    an inquiry went out — answered or not.
    """
    visible_patient(patients, patient_id, user.id, client_not_found)
    active = _require_active_coverage(coverage, patient_id)
    deps = EligibilityDeps(
        client=client, identity=identity, coverage=coverage, payers=payers, patients=patients
    )
    try:
        check = run_eligibility(active.id, user, deps)
    except EligibilityNotPossibleError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except CoverageNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_COVERAGE) from exc
    except EligibilityCheckFailedError as exc:
        audit.log(
            AuditAction.PATIENT_COVERAGE_VERIFIED,
            user,
            request,
            resource_type=ResourceType.PATIENT,
            resource_id=patient_id,
            patient=exc.patient,
            changes=eligibility_audit_changes(
                exc.coverage, "manual", failure=type(exc.cause).__name__
            ),
        )
        raise _clearinghouse_http_error(exc.cause) from exc

    audit.log(
        AuditAction.PATIENT_COVERAGE_VERIFIED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        patient=check.patient,
        changes=eligibility_audit_changes(check.coverage, "manual", summary=check.summary),
    )
    return _to_coverage_response(check.coverage, check.payer)


def _clearinghouse_http_error(cause: ClearinghouseError) -> HTTPException:
    if isinstance(cause, ClearinghouseUnavailableError | ClearinghouseRateLimitedError):
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_CLEARINGHOUSE_BUSY
        )
    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail=f"The clearinghouse refused the check: {cause}",
    )


class CheckEligibilityJob(BaseModel):
    """Cloud Tasks payload for a queued eligibility check.

    Opaque identifiers only — no tenant schema, no member id. The worker
    re-resolves the tenant from ``user_id`` server-side.
    """

    coverage_id: str
    user_id: str
    trigger: EligibilityTrigger


@jobs_router.post("/check-eligibility", status_code=status.HTTP_200_OK)
def check_eligibility_job(  # noqa: PLR0911 — one answer per way a job is accounted for
    payload: CheckEligibilityJob,
    http_request: Request,
    coverage: CoverageRepo,
    payers: PayersRepo,
    patients: PatientsRepo,
    user_repo: UsersRepo,
    _invoker: None = Depends(require_cloud_tasks_invoker),
    audit: AuditService = Depends(get_audit_service),
) -> dict[str, str]:
    """Worker: the check queued by a coverage save, an intake or the claims pipeline.

    Invoked only by Cloud Tasks. Scopes the session to the job's tenant (the
    token carries none), then runs the re-verify button's check, audited as the
    owning clinician with the system as actor. A scheduled check whose client
    has no visit left is dropped unsent. Answers ``200`` once the job is
    accounted for, ``503`` on a transient clearinghouse failure so the queue
    retries with backoff.
    """
    tenant = resolve_tenant_for_user(payload.user_id)
    if tenant is None:
        logger.warning(
            "check-eligibility job: no active tenant for coverage %s — dropping",
            payload.coverage_id,
        )
        return {"status": "unknown_tenant"}
    practice_id, schema = tenant
    session = get_db_session()
    set_tenant_schema(session, schema)
    arm_current_user_id(session, payload.user_id)
    if payload.trigger == "scheduled" and not has_upcoming_visit(
        session, payload.coverage_id, utc_now()
    ):
        return {"status": "no_visit"}

    user = user_repo.get(payload.user_id)
    if user is None:
        return {"status": "unknown_user"}

    deps = EligibilityDeps(
        client=clearinghouse_client_for_practice(practice_id),
        identity=load_billing_identity(session, user),
        coverage=coverage,
        payers=payers,
        patients=patients,
    )
    try:
        check = run_eligibility(payload.coverage_id, user, deps)
    except CoverageNotFoundError:
        return {"status": "not_found"}
    except EligibilityNotPossibleError:
        logger.info(
            "check-eligibility job: practice cannot ask yet, coverage %s", payload.coverage_id
        )
        return {"status": "skipped"}
    except EligibilityCheckFailedError as exc:
        audit.log(
            AuditAction.PATIENT_COVERAGE_VERIFIED,
            user,
            http_request,
            resource_type=ResourceType.PATIENT,
            resource_id=exc.patient.id,
            patient=exc.patient,
            changes=eligibility_audit_changes(
                exc.coverage, payload.trigger, failure=type(exc.cause).__name__
            ),
            actor_type=eligibility_actor_type(payload.trigger),
        )
        if isinstance(exc.cause, ClearinghouseUnavailableError | ClearinghouseRateLimitedError):
            raise _clearinghouse_http_error(exc.cause) from exc
        logger.warning(
            "check-eligibility job: clearinghouse refused, coverage %s: %s",
            payload.coverage_id,
            type(exc.cause).__name__,
        )
        return {"status": "refused"}

    audit.log(
        AuditAction.PATIENT_COVERAGE_VERIFIED,
        user,
        http_request,
        resource_type=ResourceType.PATIENT,
        resource_id=check.patient.id,
        patient=check.patient,
        changes=eligibility_audit_changes(check.coverage, payload.trigger, summary=check.summary),
        actor_type=eligibility_actor_type(payload.trigger),
    )
    return {"status": check.summary.status}


@router.delete("/{patient_id}/coverage", status_code=status.HTTP_204_NO_CONTENT)
def deactivate_coverage(
    patient_id: str,
    request: Request,
    user: CurrentUser,
    coverage: CoverageRepo,
    clients: BillingClients,
    audit: AuditService = Depends(get_audit_service),
) -> Response:
    """Take the active coverage off file. The row stays, inactive."""
    billed_client(clients, patient_id, client_not_found)
    active = _require_active_coverage(coverage, patient_id)

    deactivated = coverage.update(active.model_copy(update={"active": False}))

    audit.log(
        AuditAction.PATIENT_COVERAGE_DEACTIVATED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        changes={"coverage_id": deactivated.id, "payer_id": deactivated.payer_id},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
