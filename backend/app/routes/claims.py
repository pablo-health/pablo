# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Claims: build one from a session, check it, correct or void it.

Routes
------

* ``POST /api/claims/from-session/{appointment_id}`` — snapshot the visit,
  the client's coverage and the practice's billing identity into a
  ``draft`` claim. 422 when the client has no active coverage.
* ``GET /api/claims?state=&from=&to=`` — the tracker: every claim the
  caller can see, newest first, narrowed by state and service-date range,
  each with the deadline it is under and what to do next.
* ``GET /api/claims/{claim_id}`` — the claim with its lines, plus what the
  detail view derives at read time: the scrub's current findings, the hops
  it has passed, its deadlines and the names its ids stand for — and
  every receipt the pipeline recorded (see ``app.routes.claim_status`` for
  the on-demand status check).
* ``POST /api/claims/{claim_id}/validate`` — run the scrub. With a blocking
  finding: 422 (``CLAIM_VALIDATION_FAILED``) carrying every finding in
  ``details.findings``, and the claim stays a draft. Without: the claim
  becomes ``validated`` and the response carries any warnings. 409 unless
  the claim is a draft.
* ``POST /api/claims/{claim_id}/correct`` — a replacement claim (frequency
  ``7``) rebuilt from today's sources, naming this one as its parent.
  409 on a draft: a draft is simply rebuilt.
* ``POST /api/claims/{claim_id}/void`` — a void (frequency ``8``) of this
  claim. 409 on a draft, which has never been filed and has nothing to void.
* ``GET /api/patients/{patient_id}/claims`` — the client's claims, newest
  first.

A claim past ``draft`` is never edited in place; ``correct`` and ``void``
are the only ways it changes, and both leave the original row untouched.

Access
------

The client must be one the caller can see, decided by reading them through
the request's tenant-scoped repository exactly as the coverage routes do;
an absent or ungranted client — or a claim belonging to one — is **404,
never 403**. Every route is audited: a claim carries diagnosis codes and a
named person's demographics. The audit rows carry the claim id, its
control number, its state, the payer row id and the parent claim id.
Nothing off the card and nothing clinical ever reaches an audit payload or
a log line.
"""

from __future__ import annotations

from collections.abc import Callable  # at run time: FastAPI evaluates the lookup's signature
from dataclasses import asdict
from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel

from ..api_errors import NotFoundError, UnprocessableEntityError
from ..auth.service import require_baa_acceptance
from ..billing_access import read_enrollment_status
from ..claims import reminders
from ..claims.assembly import (
    AppointmentNotFoundError,
    ClaimBuildError,
    ClaimSources,
    ClientNotFoundError,
    build_claim_from_session,
    build_corrected_claim,
    build_void_claim,
)
from ..claims.deadlines import deadlines_for
from ..claims.events import resolve_compliance_reminder
from ..claims.hold_receiver import hand_over
from ..claims.holds import PATIENT_RESPONSIBILITY_KIND, settle, withheld_cents
from ..claims.receipts import sent_on
from ..claims.reviewed_codes import reviewed_codes_reader
from ..claims.scrub import new_patient_seen_before, rendering_in_network, scrub
from ..claims.tracker import hops, named_receipts, next_action_for
from ..claims.transitions import ClaimNotValidError, advance
from ..db import get_db_session
from ..models.audit import AuditAction, ResourceType
from ..models.claims import (
    BuildClaimRequest,
    Claim,
    ClaimDeadlinesResponse,
    ClaimDetailResponse,
    ClaimListResponse,
    ClaimResponse,
    ClaimState,
    ClaimTrackerItem,
    ClaimTrackerResponse,
    ClaimValidationFailed,
    FindingResponse,
    ValidateClaimResponse,
)
from ..models.claims_holds import (
    FINDINGS_THAT_BILL,
    RemittanceHold,
    RemittanceHoldListResponse,
    RemittanceHoldResponse,
    ResolveHoldRequest,
)
from ..people_term_lookup import practice_row_for
from ..permissions import practice_roles
from ..repositories import (
    get_appointment_repository,
    get_appointment_type_repository,
    get_claim_receipt_repository,
    get_claim_repository,
    get_clinician_profile_repository,
    get_notes_repository,
    get_patient_coverage_repository,
    get_patient_payment_repository,
    get_patient_repository,
    get_payer_repository,
    get_remittance_hold_repository,
    get_user_repository,
)
from ..services import AuditService, get_audit_service
from ..services.practice_billing_profile import load_billing_profile
from ..utcnow import utc_now
from ._deps import client_not_found, visible_patient
from .claim_access import (
    ClaimSourceReader,
    LastSeenLookup,
    _practice_timezone,
    client_name,
    require_claim,
    visit_paid,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sqlalchemy.orm import Session

    from ..claims.scrub import Finding
    from ..db.models import ClaimReminderRow
    from ..models import User
    from ..models.coverage import Payer
    from ..models.patient import Patient
    from ..repositories.claim_receipts import ClaimReceiptRepository
    from ..repositories.claims import ClaimRepository
    from ..repositories.clinician_profile import ClinicianProfileRepository
    from ..repositories.coverage import PatientCoverageRepository, PayerRepository
    from ..repositories.note import NotesRepository
    from ..repositories.patient import PatientRepository
    from ..repositories.patient_payment import PatientPaymentRepository
    from ..repositories.remittance_hold import RemittanceHoldRepository
    from ..repositories.user import UserRepository
    from ..scheduling_engine.repositories.appointment import AppointmentRepository
    from ..scheduling_engine.repositories.appointment_type import AppointmentTypeRepository

router = APIRouter(prefix="/api/claims", tags=["claims"])
patient_claims_router = APIRouter(prefix="/api/patients", tags=["claims"])


def get_billing_profile_loader() -> Mapping[str, object]:
    """The practice's billing profile, read when a claim is built."""
    return load_billing_profile(get_db_session())


# Module-level aliases with string forward references, the way the coverage
# routes declare theirs: the repository types are imported only for type
# checking, and a string inside an ``Annotated`` built here is left alone by
# the framework, whereas an unresolvable name in a function signature is
# silently read as a query parameter.
CurrentUser = Annotated["User", Depends(require_baa_acceptance)]
DbSession = Annotated["Session", Depends(get_db_session)]
ClaimsRepo = Annotated["ClaimRepository", Depends(get_claim_repository)]
ReceiptsRepo = Annotated["ClaimReceiptRepository", Depends(get_claim_receipt_repository)]
PatientsRepo = Annotated["PatientRepository", Depends(get_patient_repository)]
AppointmentsRepo = Annotated["AppointmentRepository", Depends(get_appointment_repository)]
AppointmentTypesRepo = Annotated[
    "AppointmentTypeRepository", Depends(get_appointment_type_repository)
]
CoverageRepo = Annotated["PatientCoverageRepository", Depends(get_patient_coverage_repository)]
PayersRepo = Annotated["PayerRepository", Depends(get_payer_repository)]
ClinicianProfilesRepo = Annotated[
    "ClinicianProfileRepository", Depends(get_clinician_profile_repository)
]
UsersRepo = Annotated["UserRepository", Depends(get_user_repository)]
NotesRepo = Annotated["NotesRepository", Depends(get_notes_repository)]
HoldsRepo = Annotated["RemittanceHoldRepository", Depends(get_remittance_hold_repository)]
ChargesRepo = Annotated["PatientPaymentRepository", Depends(get_patient_payment_repository)]
#: The remittance would bill the client's share on top of the full rate they paid.
_PAID_SELF_PAY = "The client has already paid this visit in full, so a claim would bill them twice."
BillingProfile = Annotated["Mapping[str, object]", Depends(get_billing_profile_loader)]

_HOLD_NOT_FOUND = "Remittance hold not found."


def get_claim_sources(
    user: CurrentUser,
    claim_source: ClaimSourceReader,
    appointments: AppointmentsRepo,
    appointment_types: AppointmentTypesRepo,
    patients: PatientsRepo,
    coverage: CoverageRepo,
    payers: PayersRepo,
    clinician_profiles: ClinicianProfilesRepo,
    users: UsersRepo,
    billing_profile: BillingProfile,
    notes: NotesRepo,
) -> ClaimSources:
    """Everything the assembly reads, bound to this request's tenant."""
    return ClaimSources(
        appointments=appointments,
        appointment_types=appointment_types,
        patients=patients,
        coverage=coverage,
        payers=payers,
        clinician_profiles=clinician_profiles,
        users=users,
        billing_profile=lambda: billing_profile,
        is_staff=practice_roles.is_staff_here,
        timezone=_practice_timezone(users, user.id),
        claim_source=claim_source,
        reviewed_codes=reviewed_codes_reader(appointments, notes, user.id),
    )


Sources = Annotated[ClaimSources, Depends(get_claim_sources)]


def get_enrollment_lookup(user: CurrentUser) -> Callable[[Claim], str | None]:
    """Where a claim's clinician stands with its payer, as far as ``user`` may see."""

    def lookup(claim: Claim) -> str | None:
        practice = practice_row_for(user)
        if practice is None:
            return None
        return read_enrollment_status(get_db_session(), practice, user, claim)

    return lookup


Enrollment = Annotated["Callable[[Claim], str | None]", Depends(get_enrollment_lookup)]


def _require_past_draft(claim: Claim, verb: str) -> None:
    if claim.state == "draft":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A draft claim cannot be {verb}; edit the visit and rebuild it instead.",
        )


def _audit_changes(claim: Claim) -> dict[str, object]:
    return {
        "claim_id": claim.id,
        "control_number": claim.control_number,
        "state": claim.state,
        "frequency_code": claim.frequency_code,
        "payer_id": claim.payer_id,
        "parent_claim_id": claim.parent_claim_id,
    }


def _to_findings(findings: list[Finding]) -> list[FindingResponse]:
    return [
        FindingResponse(severity=f.severity, code=f.code, message=f.message, field=f.field)
        for f in findings
    ]


def _to_response(claim: Claim) -> ClaimResponse:
    return ClaimResponse(**claim.model_dump())


def _deadlines(claim: Claim, payer: Payer | None, today: date) -> ClaimDeadlinesResponse:
    """The claim's clocks; empty when its payer is no longer on file.

    A denial or a partial payment is stamped ``adjudicated_at`` when the
    remittance is posted, so that is when the correction and appeal clocks
    started.
    """
    if payer is None:
        return ClaimDeadlinesResponse()
    remittance_received_at = claim.adjudicated_at if claim.state in ("denied", "partial") else None
    found = deadlines_for(claim, payer, remittance_received_at, today=today)
    return ClaimDeadlinesResponse(**asdict(found))


def _to_tracker_item(
    claim: Claim, patient: Patient | None, payer: Payer | None, today: date
) -> ClaimTrackerItem:
    return ClaimTrackerItem(
        id=claim.id,
        control_number=claim.control_number,
        patient_id=claim.patient_id,
        patient_name=client_name(claim, patient),
        payer_id=claim.payer_id,
        payer_name=payer.name if payer is not None else None,
        state=claim.state,
        frequency_code=claim.frequency_code,
        parent_claim_id=claim.parent_claim_id,
        service_date=min((line.service_date for line in claim.lines), default=None),
        total_charge_cents=claim.total_charge_cents,
        total_paid_cents=claim.total_paid_cents,
        submitted_at=claim.submitted_at,
        last_receipt_at=claim.last_receipt_at,
        created_at=claim.created_at,
        updated_at=claim.updated_at,
        deadlines=_deadlines(claim, payer, today),
        next_action=next_action_for(claim),
    )


@router.post(
    "/from-session/{appointment_id}",
    response_model=ClaimResponse,
    status_code=status.HTTP_201_CREATED,
)
def build_claim(
    appointment_id: str,
    request: Request,
    user: CurrentUser,
    sources: Sources,
    claims: ClaimsRepo,
    charges: ChargesRepo,
    payload: BuildClaimRequest | None = None,
    audit: AuditService = Depends(get_audit_service),
) -> ClaimResponse:
    """A draft claim for the visit, snapshotted from what is on file now."""
    add_on = payload.add_on if payload is not None else None
    try:
        claim = build_claim_from_session(appointment_id, user, sources, add_on=add_on)
    except (AppointmentNotFoundError, ClientNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Appointment not found."
        ) from exc
    except ClaimBuildError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=exc.detail
        ) from exc
    if visit_paid(charges, sources.claim_source, appointment_id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_PAID_SELF_PAY)

    created = claims.create(claim)
    audit.log(
        AuditAction.CLAIM_CREATED,
        user,
        request,
        resource_type=ResourceType.CLAIM,
        resource_id=created.id,
        patient_id=created.patient_id,
        changes={**_audit_changes(created), "appointment_id": appointment_id},
    )
    return _to_response(created)


def _to_detail(
    claim: Claim,
    patient: Patient | None,
    payer: Payer | None,
    receipts: ClaimReceiptRepository,
    enrollment: str | None,
    last_seen: Callable[[str, date], date | None],
    users: UserRepository,
) -> ClaimDetailResponse:
    """The claim as the detail view sees it, receipts and all.

    ``enrollment`` is the clinician's participation status with the payer, if known.
    """
    today = utc_now().date()
    collected = receipts.list_for_claim(claim.id)
    return ClaimDetailResponse(
        **claim.model_dump(),
        patient_name=client_name(claim, patient),
        payer_name=payer.name if payer is not None else None,
        findings=_to_findings(
            [
                *scrub(claim, today=today),
                *rendering_in_network(claim, enrollment),
                *new_patient_seen_before(claim, last_seen),
            ]
        ),
        hops=hops(claim, collected),
        deadlines=_deadlines(claim, payer, today),
        receipts=named_receipts(collected, users),
        next_action=next_action_for(claim),
    )


@router.get("", response_model=ClaimTrackerResponse)
def list_claims(
    request: Request,
    user: CurrentUser,
    claims: ClaimsRepo,
    patients: PatientsRepo,
    payers: PayersRepo,
    claim_source: ClaimSourceReader,
    audit: AuditService = Depends(get_audit_service),
    state: ClaimState | None = None,
    from_date: Annotated[date | None, Query(alias="from")] = None,
    to_date: Annotated[date | None, Query(alias="to")] = None,
) -> ClaimTrackerResponse:
    """The tracker: every claim on a client the caller can see, newest first.

    A claim on a client the caller cannot see is left out rather than
    refused, the same answer the per-claim routes give with their 404.
    """
    if from_date is not None and to_date is not None and to_date < from_date:
        raise UnprocessableEntityError("The range ends before it starts.")
    selected = claims.list_all(state=state, from_date=from_date, to_date=to_date)
    visible = patients.get_multiple(list({c.patient_id for c in selected}), user.id)
    if claim_source is None:
        selected = [c for c in selected if c.patient_id in visible]
    today = utc_now().date()
    payers_by_id = {payer_id: payers.get(payer_id) for payer_id in {c.payer_id for c in selected}}
    data = [
        _to_tracker_item(claim, visible.get(claim.patient_id), payers_by_id[claim.payer_id], today)
        for claim in selected
    ]
    audit.log(
        AuditAction.CLAIMS_LISTED,
        user,
        request,
        resource_type=ResourceType.CLAIM,
        resource_id="tracker",
        changes={
            "state": state,
            "from": from_date.isoformat() if from_date else None,
            "to": to_date.isoformat() if to_date else None,
            "count": len(data),
            "claim_ids": [claim.id for claim in data],
            "control_numbers": [claim.control_number for claim in data],
        },
    )
    return ClaimTrackerResponse(data=data, total=len(data))


# ---------------------------------------------------------------------------
# Remittance holds: a client bill the engine refused to write
# ---------------------------------------------------------------------------


def _require_hold(
    holds: HoldsRepo, patients: PatientRepository, hold_id: str, user_id: str
) -> tuple[RemittanceHold, Patient]:
    """404 for an absent hold, and for one whose client the caller cannot see.

    The row policy already hides another clinician's holds, so the first
    lookup usually answers. The client read is the same belt-and-braces
    the claim routes use, and it is 404 rather than 403 for the same
    reason: whether a hold exists on somebody else's client is itself
    something this caller has no business learning.
    """
    hold = holds.get(hold_id)
    if hold is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_HOLD_NOT_FOUND)
    patient = patients.get(hold.patient_id, user_id)
    if patient is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_HOLD_NOT_FOUND)
    return hold, patient


def _to_hold_response(hold: RemittanceHold) -> RemittanceHoldResponse:
    return RemittanceHoldResponse(
        id=hold.id,
        claim_id=hold.claim_id,
        control_number=hold.control_number,
        state=hold.state,
        reason=hold.reason,
        stated_cents=hold.stated_cents,
        computed_cents=hold.computed_cents,
        delta_cents=hold.delta_cents,
        patient_responsibility_cents=hold.patient_responsibility_cents,
        line_control_number=hold.line_control_number,
        codes=hold.codes,
        line_count=hold.line_count,
        payer_name=hold.payer_name,
        detected_at=hold.detected_at,
        acknowledged_at=hold.acknowledged_at,
        resolved_at=hold.resolved_at,
        finding=hold.finding,
    )


@router.get("/holds", response_model=RemittanceHoldListResponse)
def list_remittance_holds(
    request: Request,
    user: CurrentUser,
    holds: HoldsRepo,
    audit: AuditService = Depends(get_audit_service),
) -> RemittanceHoldListResponse:
    """Every remittance still withholding one of this clinician's client bills."""
    data = [_to_hold_response(hold) for hold in holds.list_open()]
    audit.log(
        AuditAction.CLAIM_REMITTANCE_HOLDS_LISTED,
        user,
        request,
        resource_type=ResourceType.CLAIM,
        resource_id="holds",
        changes={"hold_ids": [hold.id for hold in data], "count": len(data)},
    )
    return RemittanceHoldListResponse(data=data, total=len(data))


@router.post("/holds/{hold_id}/acknowledge", response_model=RemittanceHoldResponse)
def acknowledge_remittance_hold(
    hold_id: str,
    request: Request,
    user: CurrentUser,
    holds: HoldsRepo,
    patients: PatientsRepo,
    audit: AuditService = Depends(get_audit_service),
) -> RemittanceHoldResponse:
    """Say the disagreement has been seen. The hold stays open.

    Separate from resolving on purpose: reading a remittance and deciding
    what to bill are different acts, often days apart, and collapsing them
    would make "I have looked at this" cost a client a bill.

    Audited, and not only because the route reads a claim. It is a named
    person asserting they have seen a specific client's held balance, which
    is the fact that silences the short re-notification tier — so if that
    balance is still unbilled months later, the record says who knew.
    """
    hold, patient = _require_hold(holds, patients, hold_id, user.id)
    acknowledged = holds.acknowledge(hold.id, at=utc_now())
    if acknowledged is None:  # pragma: no cover — _require_hold just read it
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_HOLD_NOT_FOUND)
    hand_over(acknowledged, "acknowledged")
    audit.log(
        AuditAction.CLAIM_REMITTANCE_HOLD_ACKNOWLEDGED,
        user,
        request,
        resource_type=ResourceType.CLAIM,
        resource_id=hold.claim_id,
        patient=patient,
        changes={
            "hold_id": hold.id,
            "claim_id": hold.claim_id,
            "control_number": hold.control_number,
            "reason": hold.reason,
        },
    )
    return _to_hold_response(acknowledged)


@router.post("/holds/{hold_id}/resolve", response_model=RemittanceHoldResponse)
def resolve_remittance_hold(
    hold_id: str,
    body: ResolveHoldRequest,
    request: Request,
    user: CurrentUser,
    holds: HoldsRepo,
    patients: PatientsRepo,
    charges: ChargesRepo,
    audit: AuditService = Depends(get_audit_service),
) -> RemittanceHoldResponse:
    """Bill the client what the payer stated, or waive it.

    Both answers are available for the whole life of the hold — never
    disabled, never gated on acknowledging first, never waiting on anybody
    outside the practice. The practice holds the client relationship and
    the authority over that balance.

    ``bill_as_stated`` writes exactly the ledger row that was withheld,
    recomputed against the ledger now rather than read from a stored copy.
    ``waived`` writes none. A hold somebody already resolved is returned
    as it stands: the first decision is the decision, and the second
    caller is a double-click or a second tab.
    """
    hold, patient = _require_hold(holds, patients, hold_id, user.id)
    if not hold.is_open:
        return _to_hold_response(hold)
    already_billed = sum(
        row.amount_cents
        for row in charges.list_charges(hold.patient_id)
        if row.claim_id == hold.claim_id and row.kind == PATIENT_RESPONSIBILITY_KIND
    )
    written = (
        withheld_cents(hold, already_billed=already_billed)
        if body.finding in FINDINGS_THAT_BILL
        else 0
    )
    resolved = settle(
        holds,
        hold,
        finding=body.finding,
        charges=charges,
        already_billed=already_billed,
        user_id=user.id,
        now=utc_now(),
    )
    if resolved is None:  # pragma: no cover — _require_hold just read it
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_HOLD_NOT_FOUND)
    resolve_compliance_reminder(
        get_db_session(),
        kind="remittance_held",
        control_number=hold.control_number,
        user_id=user.id,
    )
    audit.log(
        AuditAction.CLAIM_REMITTANCE_HOLD_RESOLVED,
        user,
        request,
        resource_type=ResourceType.CLAIM,
        resource_id=hold.claim_id,
        patient=patient,
        changes={
            "hold_id": hold.id,
            "claim_id": hold.claim_id,
            "control_number": hold.control_number,
            "reason": hold.reason,
            "finding": body.finding,
            "billed_cents": written,
        },
    )
    return _to_hold_response(resolved)


class ClaimReminderResponse(BaseModel):
    """One thing a claim still needs a person to do."""

    id: str
    claim_id: str
    control_number: str
    kind: str
    label: str
    due_date: date | None
    notes: str | None
    completed_at: datetime | None


class ClaimReminderListResponse(BaseModel):
    data: list[ClaimReminderResponse]
    total: int


def _to_reminder_response(reminder: ClaimReminderRow, control_number: str) -> ClaimReminderResponse:
    return ClaimReminderResponse(
        id=reminder.id,
        claim_id=reminder.claim_id,
        control_number=control_number,
        kind=reminder.kind,
        label=reminder.label,
        due_date=reminder.due_date,
        notes=reminder.notes,
        completed_at=reminder.completed_at,
    )


@router.get("/reminders", response_model=ClaimReminderListResponse)
def list_claim_reminders(
    request: Request,
    user: CurrentUser,
    session: DbSession,
    audit: AuditService = Depends(get_audit_service),
) -> ClaimReminderListResponse:
    """Everything the clinician's claims still need her to do.

    These used to be ``claim_*`` rows on the compliance dashboard, beside her
    licence renewal. They were moved because they are not the same kind of
    thing: a compliance item is about her and recurs on a cadence, a claim
    alert is about one patient's claim and ends when that claim moves. Sharing
    a table cost a foreign key and a unique constraint, and their absence was a
    duplicate-reminder bug.

    Being here rather than there also means being audited. The compliance
    routes are exempt — they are the clinician's own credentials — so these
    reads were never recorded. A claim is a patient's, and this read is now
    logged like every other one on this router.
    """
    open_reminders = reminders.list_open(session)
    data = [
        _to_reminder_response(reminder, control_number)
        for reminder, control_number in open_reminders
    ]
    audit.log(
        AuditAction.CLAIM_REMINDERS_LISTED,
        user,
        request,
        resource_type=ResourceType.CLAIM,
        resource_id="reminders",
        changes={
            "reminder_ids": [r.id for r in data],
            "kinds": sorted({r.kind for r in data}),
            "count": len(data),
        },
    )
    return ClaimReminderListResponse(data=data, total=len(data))


@router.post("/reminders/{reminder_id}/complete", response_model=ClaimReminderResponse)
def complete_claim_reminder(
    reminder_id: str,
    request: Request,
    user: CurrentUser,
    session: DbSession,
    audit: AuditService = Depends(get_audit_service),
) -> ClaimReminderResponse:
    """Mark one done.

    Idempotent — completing a completed reminder keeps the first timestamp,
    because when she finished it is the fact worth keeping.
    """
    found = reminders.get_with_control_number(session, reminder_id)
    if found is None:
        raise NotFoundError("Claim reminder not found")
    reminder, control_number = found
    was_open = reminder.completed_at is None
    reminders.complete(session, reminder)
    audit.log(
        AuditAction.CLAIM_REMINDER_COMPLETED,
        user,
        request,
        resource_type=ResourceType.CLAIM,
        resource_id=reminder.claim_id,
        changes={
            "reminder_id": reminder.id,
            "kind": reminder.kind,
            "control_number": control_number,
            "already_complete": not was_open,
        },
    )
    return _to_reminder_response(reminder, control_number)


# These sit ABOVE ``GET /{claim_id}`` on purpose. FastAPI matches routes in
# registration order, so a literal path declared after a single-segment
# parameter never gets a look in: ``/api/claims/holds`` would arrive at
# ``get_claim`` as ``claim_id="holds"`` and answer 404. Moving either block
# past the other silently breaks this surface, and nothing but a route test
# would notice.
@router.get("/{claim_id}", response_model=ClaimDetailResponse)
def get_claim(
    claim_id: str,
    request: Request,
    user: CurrentUser,
    enrollment: Enrollment,
    last_seen: LastSeenLookup,
    claims: ClaimsRepo,
    patients: PatientsRepo,
    payers: PayersRepo,
    receipts: ReceiptsRepo,
    users: UsersRepo,
    claim_source: ClaimSourceReader,
    audit: AuditService = Depends(get_audit_service),
) -> ClaimDetailResponse:
    claim, patient = require_claim(claims, patients, claim_id, user.id, claim_source)
    audit.log(
        AuditAction.CLAIM_VIEWED,
        user,
        request,
        resource_type=ResourceType.CLAIM,
        resource_id=claim.id,
        patient_id=claim.patient_id,
        changes=_audit_changes(claim),
    )
    payer = payers.get(claim.payer_id)
    return _to_detail(claim, patient, payer, receipts, enrollment(claim), last_seen, users)


@router.post("/{claim_id}/validate", response_model=ValidateClaimResponse)
def validate_claim(
    claim_id: str,
    request: Request,
    user: CurrentUser,
    claims: ClaimsRepo,
    receipts: ReceiptsRepo,
    patients: PatientsRepo,
    charges: ChargesRepo,
    enrollment: Enrollment,
    last_seen: LastSeenLookup,
    claim_source: ClaimSourceReader,
    audit: AuditService = Depends(get_audit_service),
) -> ValidateClaimResponse:
    """Run the scrub; a clean claim becomes ``validated``, a blocked one stays a draft."""
    claim, _ = require_claim(claims, patients, claim_id, user.id, claim_source)
    if claim.state != "draft":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Only a draft claim can be validated; this one is {claim.state}.",
        )
    # A draft does not stop self-pay on its visit, so the visit may have been paid since.
    visits = {line.appointment_id for line in claim.lines if line.appointment_id is not None}
    if claim.frequency_code != "8" and any(visit_paid(charges, claim_source, v) for v in visits):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_PAID_SELF_PAY)
    try:
        validated = advance(claim, "validate", now=utc_now())
    except ClaimNotValidError as exc:
        raise UnprocessableEntityError(
            "The claim has blocking findings and stays a draft.",
            details=ClaimValidationFailed(findings=_to_findings(exc.findings)).model_dump(),
            code="CLAIM_VALIDATION_FAILED",
        ) from exc

    warnings = _to_findings(
        [
            *scrub(validated),
            *rendering_in_network(validated, enrollment(validated)),
            *new_patient_seen_before(validated, last_seen),
        ]
    )
    saved = claims.update(validated)
    receipts.add(sent_on(claim, saved, user.id, warnings, saved.updated_at))
    audit.log(
        AuditAction.CLAIM_VALIDATED,
        user,
        request,
        resource_type=ResourceType.CLAIM,
        resource_id=saved.id,
        patient_id=claim.patient_id,
        changes=_audit_changes(saved),
    )
    return ValidateClaimResponse(claim=_to_response(saved), findings=warnings)


@router.post(
    "/{claim_id}/correct",
    response_model=ClaimResponse,
    status_code=status.HTTP_201_CREATED,
)
def correct_claim(
    claim_id: str,
    request: Request,
    user: CurrentUser,
    sources: Sources,
    claims: ClaimsRepo,
    patients: PatientsRepo,
    claim_source: ClaimSourceReader,
    audit: AuditService = Depends(get_audit_service),
) -> ClaimResponse:
    """A replacement claim, rebuilt from today's sources, with this one as its parent."""
    parent, _ = require_claim(claims, patients, claim_id, user.id, claim_source)
    _require_past_draft(parent, "corrected")
    try:
        child = build_corrected_claim(parent, user, sources)
    except (AppointmentNotFoundError, ClientNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The visit this claim was built from is no longer on file; void it instead.",
        ) from exc
    except ClaimBuildError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=exc.detail
        ) from exc

    created = claims.create(child)
    audit.log(
        AuditAction.CLAIM_CORRECTED,
        user,
        request,
        resource_type=ResourceType.CLAIM,
        resource_id=created.id,
        patient_id=parent.patient_id,
        changes=_audit_changes(created),
    )
    return _to_response(created)


@router.post(
    "/{claim_id}/void",
    response_model=ClaimResponse,
    status_code=status.HTTP_201_CREATED,
)
def void_claim(
    claim_id: str,
    request: Request,
    user: CurrentUser,
    claims: ClaimsRepo,
    patients: PatientsRepo,
    claim_source: ClaimSourceReader,
    audit: AuditService = Depends(get_audit_service),
) -> ClaimResponse:
    """A void of this claim: the same claim restated with frequency ``8``."""
    parent, _ = require_claim(claims, patients, claim_id, user.id, claim_source)
    _require_past_draft(parent, "voided")
    created = claims.create(build_void_claim(parent))
    audit.log(
        AuditAction.CLAIM_VOIDED,
        user,
        request,
        resource_type=ResourceType.CLAIM,
        resource_id=created.id,
        patient_id=parent.patient_id,
        changes=_audit_changes(created),
    )
    return _to_response(created)


@patient_claims_router.get("/{patient_id}/claims", response_model=ClaimListResponse)
def list_patient_claims(
    patient_id: str,
    request: Request,
    user: CurrentUser,
    claims: ClaimsRepo,
    patients: PatientsRepo,
    audit: AuditService = Depends(get_audit_service),
) -> ClaimListResponse:
    """The client's claims, newest first."""
    patient = visible_patient(patients, patient_id, user.id, client_not_found)
    data = [_to_response(claim) for claim in claims.list_by_patient(patient_id)]
    audit.log(
        AuditAction.PATIENT_CLAIMS_VIEWED,
        user,
        request,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        patient=patient,
        changes={"claim_ids": [claim.id for claim in data]},
    )
    return ClaimListResponse(data=data, total=len(data))
