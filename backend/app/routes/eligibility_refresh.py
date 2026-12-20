# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The eligibility refresh: start a run, watch it, recheck what the practice fixed.

* ``POST /api/eligibility/refresh-runs`` — start a run over every active client
  with active coverage. 409 while another run is open.
* ``GET /api/eligibility/refresh-runs/latest`` — the newest run, or ``null``.
* ``GET /api/eligibility/refresh-runs/{run_id}`` — the run and its passes.
* ``GET /api/eligibility/refresh-runs/{run_id}/report`` — who to contact, once
  the run has settled (409 before); only clients the reader may see.
* ``POST /api/eligibility/refresh-runs/{run_id}/recheck`` — re-run the items
  that failed for a fixable reason, as a new pass.
* ``POST /api/internal/jobs/collect-eligibility-refresh`` — the Cloud Tasks
  worker that polls the open pass and starts the next. The local stack has no
  queue, so there the same worker runs on a timer in this process.
* ``GET /api/eligibility/payer-profiles/{payer_id}`` — what refreshes have
  learned about one payer: payer-level counts, no client.

All the practice routes are a practice admin's (403 for anyone else). Every
check sent discloses a client to a payer, so each is audited when it goes out.
"""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from google.api_core.exceptions import AlreadyExists
from pydantic import BaseModel

from ..auth.service import (
    require_active_subscription,
    require_baa_acceptance,
    require_cloud_tasks_invoker,
)
from ..claims.clearinghouse import (
    ClearinghouseAccessDeniedError,
    ClearinghouseClient,
    ClearinghouseError,
    ClearinghouseNotProvisionedError,
    ClearinghouseRateLimitedError,
    ClearinghouseTransactionSettingError,
    ClearinghouseUnavailableError,
    describe_error,
)
from ..claims.eligibility import (
    BillingIdentity,
    EligibilityDeps,
    EligibilityNotPossibleError,
    eligibility_audit_changes,
    load_billing_identity,
)
from ..claims.eligibility_refresh import (
    COLLECT_JOB_PATH,
    Disclosure,
    NothingToRecheckError,
    RefreshInterruptedError,
    RefreshRunNotFoundError,
    RefreshRunOpenError,
    collect,
    fail_run,
    next_collect,
    recheck,
    start_run,
)
from ..claims.eligibility_refresh_report import latest_run_id, report_view, run_view
from ..claims.enrollment import clearinghouse_client_for_practice
from ..claims.payer_profiles import PayerProfileProvider, payer_profile_provider
from ..db import arm_current_user_id, get_db_session, set_tenant_schema
from ..db.eligibility_refresh_models import OPEN_RUN_STATUSES
from ..db.tenant_session import tenant_db_session
from ..models.audit import AuditAction, ResourceType
from ..models.audit_via import VIA_LIST
from ..models.eligibility_refresh import PayerProfile, RefreshReportResponse, RefreshRunResponse
from ..repositories import (
    get_patient_coverage_repository,
    get_patient_repository,
    get_payer_repository,
    get_user_repository,
)
from ..services import AuditService, get_audit_service
from ..services.audit_service import ACTOR_TYPE_CLINICIAN, ACTOR_TYPE_SYSTEM
from ..services.session_generation_worker import resolve_tenant_for_user
from ..utcnow import utc_now
from .coverage import get_billing_identity, get_clearinghouse_client
from .users import require_practice_admin

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from ..models import User
    from ..repositories.coverage import PatientCoverageRepository, PayerRepository
    from ..repositories.patient import PatientRepository
    from ..repositories.user import UserRepository

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/eligibility/refresh-runs",
    tags=["eligibility-refresh"],
    dependencies=[Depends(require_active_subscription), Depends(require_practice_admin)],
)
profiles_router = APIRouter(
    prefix="/api/eligibility/payer-profiles",
    tags=["eligibility-refresh"],
    dependencies=[Depends(require_active_subscription), Depends(require_practice_admin)],
)
jobs_router = APIRouter(
    prefix="/api/internal/jobs",
    tags=["eligibility-refresh"],
    dependencies=[Depends(require_cloud_tasks_invoker)],
)

PayersRepo = Annotated["PayerRepository", Depends(get_payer_repository)]
CoverageRepo = Annotated["PatientCoverageRepository", Depends(get_patient_coverage_repository)]
PatientsRepo = Annotated["PatientRepository", Depends(get_patient_repository)]
UsersRepo = Annotated["UserRepository", Depends(get_user_repository)]
CurrentUser = Annotated["User", Depends(require_baa_acceptance)]
Clearinghouse = Annotated[ClearinghouseClient | None, Depends(get_clearinghouse_client)]
Identity = Annotated[BillingIdentity | None, Depends(get_billing_identity)]
DbSession = Annotated["Session", Depends(get_db_session)]


def get_payer_profiles(session: DbSession) -> PayerProfileProvider:
    """The deployment's payer profiles, as the engine reaches them."""
    return payer_profile_provider(session)


Profiles = Annotated[PayerProfileProvider, Depends(get_payer_profiles)]

_RUN_NOT_FOUND = "No such eligibility refresh."
_RUN_OPEN = "An eligibility refresh is already running. Wait for it to finish."
_STILL_RUNNING = "This eligibility refresh is still running."
_NOTHING_TO_RECHECK = "No client in this refresh has a check that a data fix could change."
_NO_PROFILE = "Nothing has been learned about this payer yet."
_VENDOR_REFUSED = "The insurance network refused the request. Check the practice's billing setup."
_VENDOR_ERROR = "The insurance network returned an error. Start the refresh again."
_SETUP_ERRORS = (
    ClearinghouseNotProvisionedError,
    ClearinghouseAccessDeniedError,
    ClearinghouseTransactionSettingError,
)


def _schedule_collect(
    session: Session,
    run_id: str,
    user_id: str,
    http_request: Request,
    delivered_as: str | None = None,
) -> None:
    """Queue the worker for when the open pass is due a poll.

    The run's state is committed first: the task polls from it, and the enqueue
    is a network call. AlreadyExists means another delivery queued this same
    poll. A queue failure leaves the run to stall; the next start or recheck
    closes it.
    """
    from ..jobs.task_queue import enqueue
    from ..settings import get_settings

    name, delay = next_collect(session, run_id, utc_now(), delivered_as=delivered_as)
    session.commit()
    try:
        settings = get_settings()
        if settings.is_development and settings.clearinghouse_base_url:
            _collect_in_process(
                CollectRefreshJob(run_id=run_id, user_id=user_id), name, delay, http_request
            )
            return
        enqueue(
            settings.eligibility_check_task_queue,
            COLLECT_JOB_PATH,
            {"run_id": run_id, "user_id": user_id},
            dedup_key=name,
            delay_seconds=delay,
        )
    except AlreadyExists:
        logger.info("eligibility_refresh_collect_already_queued run_id=%s", run_id)
    except Exception:
        logger.warning("eligibility_refresh_schedule_failed run_id=%s", run_id, exc_info=True)


def _resume_interrupted(session: Session, run_id: str, user_id: str, http_request: Request) -> None:
    """Queue the collect for a run a failed start or recheck left open; it resumes the pass."""
    try:
        session.rollback()
        view = run_view(session, run_id)
        if view is not None and view.status in OPEN_RUN_STATUSES:
            _schedule_collect(session, run_id, user_id, http_request)
    except Exception:
        logger.warning("eligibility_refresh_resume_failed run_id=%s", run_id, exc_info=True)


#: The stand-in answers within seconds; the real poll schedule would outlast a local test.
# Also applies to a recording proxy in front of the real vendor: it is polled every 2 s.
_IN_PROCESS_MAX_DELAY_SECONDS = 2
_in_process_names: set[str] = set()
_in_process_lock = threading.Lock()


def _collect_in_process(
    job: CollectRefreshJob, name: str, delay: int, http_request: Request
) -> None:
    """Run the worker on a timer, refusing a name already used, as the queue does."""
    with _in_process_lock:
        if name in _in_process_names:
            raise AlreadyExists(name)
        _in_process_names.add(name)
    delay = min(delay, _IN_PROCESS_MAX_DELAY_SECONDS)
    timer = threading.Timer(delay, _run_collect_in_process, (job, name, http_request))
    timer.daemon = True
    timer.start()


def _run_collect_in_process(job: CollectRefreshJob, name: str, http_request: Request) -> None:
    """The worker as the queue would deliver it; audited against the request that started it."""
    try:
        tenant = resolve_tenant_for_user(job.user_id)
        if tenant is None:
            logger.warning("in-process collect: no active tenant for run %s", job.run_id)
            return
        with tenant_db_session(tenant[1], job.user_id):
            collect_refresh_job(
                job,
                http_request,
                get_patient_coverage_repository(),
                get_payer_repository(),
                get_patient_repository(),
                get_user_repository(),
                get_audit_service(),
                delivered_as=name,
            )
    except Exception:
        logger.warning(
            "eligibility_refresh_in_process_collect_failed run_id=%s", job.run_id, exc_info=True
        )


def _audit_changes(run_id: str, sent: Disclosure) -> dict[str, object]:
    return eligibility_audit_changes(sent.coverage, "refresh") | {
        "run_id": run_id,
        "sent_to_payer_id": sent.payer_id,
        "pass_kind": sent.pass_kind,
        "service_type": sent.service_type,
    }


@router.post("", response_model=RefreshRunResponse, status_code=status.HTTP_201_CREATED)
def start_refresh_run(
    request: Request,
    user: CurrentUser,
    session: DbSession,
    coverage: CoverageRepo,
    payers: PayersRepo,
    patients: PatientsRepo,
    client: Clearinghouse,
    identity: Identity,
    audit: AuditService = Depends(get_audit_service),
) -> RefreshRunResponse:
    """Start a run and send its first pass. 409 while a run is open or the practice cannot ask."""
    deps = EligibilityDeps(
        client=client, identity=identity, coverage=coverage, payers=payers, patients=patients
    )
    try:
        run, disclosed = start_run(session, deps, user, utc_now())
    except RefreshInterruptedError as exc:
        _resume_interrupted(session, exc.run_id, user.id, request)
        raise
    except RefreshRunOpenError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_RUN_OPEN) from exc
    except EligibilityNotPossibleError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    for sent in disclosed:
        audit.log(
            AuditAction.PATIENT_COVERAGE_VERIFIED,
            user,
            request,
            resource_type=ResourceType.PATIENT,
            resource_id=sent.coverage.patient_id,
            changes=_audit_changes(run.id, sent),
            actor_type=ACTOR_TYPE_CLINICIAN,
        )
    if run.status == "running":
        _schedule_collect(session, run.id, user.id, request)
    view = run_view(session, run.id)
    assert view is not None  # noqa: S101 — created above
    return view


@router.get("/latest", response_model=RefreshRunResponse | None)
def get_latest_refresh_run(session: DbSession) -> RefreshRunResponse | None:
    """The newest run, so the page finds one started earlier; ``null`` before the first."""
    run_id = latest_run_id(session)
    return run_view(session, run_id) if run_id else None


@router.get("/{run_id}", response_model=RefreshRunResponse)
def get_refresh_run(run_id: str, session: DbSession) -> RefreshRunResponse:
    """The run and each pass, with check counts."""
    view = run_view(session, run_id)
    if view is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_RUN_NOT_FOUND)
    return view


@router.get("/{run_id}/report", response_model=RefreshReportResponse)
def get_refresh_report(
    run_id: str,
    request: Request,
    user: CurrentUser,
    session: DbSession,
    profiles: Profiles,
    audit: AuditService = Depends(get_audit_service),
) -> RefreshReportResponse:
    """Each client the reader may see, grouped by what to do next. 409 while the run is open."""
    try:
        report = report_view(session, run_id)
    except RefreshRunOpenError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_STILL_RUNNING) from exc
    if report is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_RUN_NOT_FOUND)
    if report.payers:
        learned = profiles.read([p.payer_id for p in report.payers])
        for payer in report.payers:
            payer.profile = learned.get(payer.payer_id)
    with audit.batched(via=VIA_LIST):
        for row in report.rows:
            audit.log(
                AuditAction.PATIENT_COVERAGE_VIEWED,
                user,
                request,
                resource_type=ResourceType.PATIENT,
                resource_id=row.patient_id,
                changes={"run_id": run_id, "report_group": row.group},
            )
    logger.info(
        "eligibility_refresh_report run_id=%s clients=%d needs_action=%d",
        run_id,
        report.clients_checked,
        report.needs_action,
    )
    return report


@router.post("/{run_id}/recheck", response_model=RefreshRunResponse)
def recheck_refresh_run(
    run_id: str,
    request: Request,
    user: CurrentUser,
    session: DbSession,
    coverage: CoverageRepo,
    payers: PayersRepo,
    patients: PatientsRepo,
    client: Clearinghouse,
    identity: Identity,
    audit: AuditService = Depends(get_audit_service),
) -> RefreshRunResponse:
    """Re-run the fixable failures as a new pass on the same run."""
    deps = EligibilityDeps(
        client=client, identity=identity, coverage=coverage, payers=payers, patients=patients
    )
    try:
        run, disclosed = recheck(session, deps, user, run_id, utc_now())
    except RefreshInterruptedError as exc:
        _resume_interrupted(session, exc.run_id, user.id, request)
        raise
    except RefreshRunNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_RUN_NOT_FOUND) from exc
    except RefreshRunOpenError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_RUN_OPEN) from exc
    except (NothingToRecheckError, EligibilityNotPossibleError) as exc:
        detail = _NOTHING_TO_RECHECK if isinstance(exc, NothingToRecheckError) else str(exc)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail) from exc
    for sent in disclosed:
        audit.log(
            AuditAction.PATIENT_COVERAGE_VERIFIED,
            user,
            request,
            resource_type=ResourceType.PATIENT,
            resource_id=sent.coverage.patient_id,
            changes=_audit_changes(run.id, sent),
            actor_type=ACTOR_TYPE_CLINICIAN,
        )
    if run.status == "running":
        _schedule_collect(session, run.id, user.id, request)
    view = run_view(session, run.id)
    assert view is not None  # noqa: S101 — found above
    return view


@profiles_router.get("/{payer_id}", response_model=PayerProfile)
def get_payer_profile(payer_id: str, profiles: Profiles) -> PayerProfile:
    """Payer-level counts from every practice's refreshes; 404 before the first."""
    profile = profiles.read([payer_id]).get(payer_id)
    if profile is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_PROFILE)
    return profile


class CollectRefreshJob(BaseModel):
    """Cloud Tasks payload: opaque ids only; the tenant is re-resolved from ``user_id``."""

    run_id: str
    user_id: str


@jobs_router.post("/collect-eligibility-refresh", status_code=status.HTTP_200_OK)
def collect_refresh_job(
    payload: CollectRefreshJob,
    http_request: Request,
    coverage: CoverageRepo,
    payers: PayersRepo,
    patients: PatientsRepo,
    user_repo: UsersRepo,
    audit: AuditService = Depends(get_audit_service),
    delivered_as: Annotated[str | None, Header(alias="X-CloudTasks-TaskName")] = None,
) -> dict[str, str]:
    """Worker: poll the run's open pass, record answers, send the next pass.

    While the run is open it queues itself again for the next poll and answers
    ``200``; ``503`` only when the vendor is unreachable or rate-limited, so the
    queue retries. A run this worker cannot move on, including on any other
    vendor error, is failed, never left open.
    """
    tenant = resolve_tenant_for_user(payload.user_id)
    if tenant is None:
        logger.warning("collect-eligibility-refresh: no active tenant for run %s", payload.run_id)
        return {"status": "unknown_tenant"}
    practice_id, schema = tenant
    session = get_db_session()
    set_tenant_schema(session, schema)
    arm_current_user_id(session, payload.user_id)
    user = user_repo.get(payload.user_id)
    if user is None:
        fail_run(session, payload.run_id, utc_now(), "The admin who started this refresh left.")
        return {"status": "unknown_user"}

    deps = EligibilityDeps(
        client=clearinghouse_client_for_practice(practice_id),
        identity=load_billing_identity(session, user),
        coverage=coverage,
        payers=payers,
        patients=patients,
    )
    try:
        state, disclosed = collect(
            session, deps, user, payload.run_id, utc_now(), delivered_as=delivered_as
        )
    except RefreshRunNotFoundError:
        return {"status": "not_found"}
    except EligibilityNotPossibleError as exc:
        fail_run(session, payload.run_id, utc_now(), str(exc))
        return {"status": "skipped"}
    except (ClearinghouseUnavailableError, ClearinghouseRateLimitedError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="clearinghouse unavailable"
        ) from exc
    except ClearinghouseError as exc:
        # Any other vendor error will not clear on a retry: close the run so a new one can start.
        logger.warning(
            "eligibility_refresh_vendor_error run_id=%s %s", payload.run_id, describe_error(exc)
        )
        session.rollback()
        reason = _VENDOR_REFUSED if isinstance(exc, _SETUP_ERRORS) else _VENDOR_ERROR
        fail_run(session, payload.run_id, utc_now(), reason)
        session.commit()
        return {"status": "failed"}
    for sent in disclosed:
        audit.log(
            AuditAction.PATIENT_COVERAGE_VERIFIED,
            user,
            http_request,
            resource_type=ResourceType.PATIENT,
            resource_id=sent.coverage.patient_id,
            changes=_audit_changes(payload.run_id, sent),
            actor_type=ACTOR_TYPE_SYSTEM,
        )
    if state in ("waiting", "running"):
        _schedule_collect(session, payload.run_id, payload.user_id, http_request, delivered_as)
    return {"status": state}
