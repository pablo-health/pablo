# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The unbilled-sessions queue — Billing's top-level working surface.

Billing used to be a page inside Settings, which meant the nav item never
landed a clinician anywhere they'd actually work. This is the surface it
should have been from the start: sessions that happened (a finalized note
exists) and were never successfully charged, newest first, each linking back
to the session where the charge action already lives.

"Unbilled" is derived at read time from the note's ``finalized_at`` and the
charge ledger's ``status`` — there is no stored billed/unbilled flag to drift
out of sync with either. A session is in the queue when its note is finalized
and, if it has an appointment, that appointment carries no ``succeeded``
charge. A finalized session with no appointment at all has nothing to check
against and stays in the queue too — there is no ledger entry that could ever
clear it, which correctly reflects that nobody has recorded charging for it.

The amount shown is the resolved rate a charge would use today (client
override, else appointment-type default), the same resolution the charge
action itself applies — not a stored or historical figure, so it can move if
the rate changes before the clinician acts on the row.

A row also says whether the client has coverage on file, so the page can
offer "File claim" beside "Charge card", and carries the newest claim on the
visit when there is one. A paid claim settles the visit the way a succeeded
charge does and drops the row; a claim anywhere short of that keeps the row,
showing where the claim stands rather than offering to file it again.

For a covered client the row also carries the copay, so the queue can offer
to take it on the card on file. Collecting it does NOT settle the visit and
does not drop the row: the payer has still not been billed, and the claim is
the thing that ends this session's life in the queue.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request

from ..auth.service import require_baa_acceptance
from ..db.models import DEFAULT_CHARGE_CURRENCY
from ..models import AuditAction, User
from ..models.audit import ResourceType
from ..models.billing_queue import (
    UnbilledClaimSummary,
    UnbilledQueueResponse,
    UnbilledSessionItem,
)
from ..payments.copay import copay_cents
from ..permissions.clinician_roles import rate_visible
from ..repositories import (
    NotesRepository,
    PatientRepository,
    TherapySessionRepository,
    get_appointment_repository,
    get_appointment_type_repository,
    get_claim_repository,
    get_patient_coverage_repository,
    get_patient_payment_repository,
)
from ..scheduling_engine.services.rate_resolver import resolve_rate_cents
from ..services import AuditService, get_audit_service
from .sessions import get_notes_repository, get_patient_repository, get_session_repository

if TYPE_CHECKING:
    from ..repositories.claims import ClaimRepository
    from ..repositories.coverage import PatientCoverageRepository
    from ..repositories.patient_payment import PatientPaymentRepository
    from ..scheduling_engine.repositories.appointment import AppointmentRepository
    from ..scheduling_engine.repositories.appointment_type import AppointmentTypeRepository

router = APIRouter(prefix="/api/billing", tags=["billing"])

#: The charge kinds that mean this visit has been paid for and the row can
#: go. Only the full-rate session charge does: a copay is a part payment on
#: a visit the payer has yet to be billed for, and the remaining ledger
#: kinds (a remittance's patient responsibility, an adjustment, a write-off,
#: a credit) are money facts about a visit that was already claimed.
_SETTLING_CHARGE_KINDS = frozenset({"session"})


def visit_is_paid(payments: PatientPaymentRepository, appointment_id: str) -> bool:
    """A session charge holds money for the visit: succeeded, or disputed until it resolves."""
    kinds = payments.paid_charge_kinds([appointment_id]).get(appointment_id, set())
    return bool(kinds & _SETTLING_CHARGE_KINDS)


#: An order of magnitude above a busy year's unbilled sessions. The queue
#: surfaces recent unbilled work, not a full practice history, so this caps
#: what would otherwise be an unbounded read across every finalized note.
UNBILLED_QUEUE_NOTE_LIMIT = 500


@router.get("/unbilled-sessions", response_model=UnbilledQueueResponse)
def get_unbilled_sessions(
    request: Request,
    user: User = Depends(require_baa_acceptance),
    notes_repo: NotesRepository = Depends(get_notes_repository),
    session_repo: TherapySessionRepository = Depends(get_session_repository),
    patient_repo: PatientRepository = Depends(get_patient_repository),
    appointment_repo: AppointmentRepository = Depends(get_appointment_repository),
    appointment_type_repo: AppointmentTypeRepository = Depends(get_appointment_type_repository),
    payments_repo: PatientPaymentRepository = Depends(get_patient_payment_repository),
    coverage_repo: PatientCoverageRepository = Depends(get_patient_coverage_repository),
    claims_repo: ClaimRepository = Depends(get_claim_repository),
    audit: AuditService = Depends(get_audit_service),
) -> UnbilledQueueResponse:
    notes = notes_repo.list_finalized(user.id, limit=UNBILLED_QUEUE_NOTE_LIMIT)
    if not notes:
        return UnbilledQueueResponse(items=[])

    session_ids = [note.session_id for note in notes if note.session_id is not None]
    sessions = session_repo.get_multiple(session_ids, user.id)
    appointments_by_session = appointment_repo.get_by_session_ids(session_ids, user.id)

    appointment_ids = [a.id for a in appointments_by_session.values()]
    paid_kinds = payments_repo.paid_charge_kinds(appointment_ids)
    settled_appointment_ids = {
        appointment_id
        for appointment_id, kinds in paid_kinds.items()
        if kinds & _SETTLING_CHARGE_KINDS
    }
    # The newest claim on each visit. A paid one settles the visit the way a
    # succeeded charge does; anything else keeps the row, showing where the
    # claim stands instead of offering to file it again.
    claims_by_appointment = claims_repo.latest_by_appointment(appointment_ids)

    patient_ids = list({s.patient_id for s in sessions.values()})
    patients = patient_repo.get_multiple(patient_ids, user.id)
    priced = rate_visible(user.id, patient_ids)
    # The coverage row itself, not just "is there one": the copay the row
    # offers to collect is read off it.
    coverage_by_patient = coverage_repo.get_active_for_patients(patient_ids)
    appointment_types = {t.id: t for t in appointment_type_repo.list_by_user(user.id)}

    items: list[UnbilledSessionItem] = []
    for note in notes:
        if note.session_id is None:
            continue
        session = sessions.get(note.session_id)
        if session is None:
            continue

        appointment = appointments_by_session.get(note.session_id)
        if appointment is not None and appointment.id in settled_appointment_ids:
            continue
        claim = claims_by_appointment.get(appointment.id) if appointment is not None else None
        if claim is not None and claim.state == "paid":
            continue

        patient = patients.get(session.patient_id)
        appointment_type = None
        if appointment is not None and appointment.appointment_type_id is not None:
            appointment_type = appointment_types.get(appointment.appointment_type_id)
        amount_cents = resolve_rate_cents(
            patient.rate_cents if patient is not None else None, appointment_type
        )
        coverage = coverage_by_patient.get(session.patient_id)
        # A covering or supervising clinician still bills the session, without the rate.
        shows_rate = session.patient_id in priced

        items.append(
            UnbilledSessionItem(
                session_id=session.id,
                patient_id=session.patient_id,
                patient_name=patient.display_name if patient is not None else "Unknown",
                session_date=session.session_date,
                amount_cents=amount_cents if shows_rate else None,
                rate_hidden=not shows_rate,
                currency=DEFAULT_CHARGE_CURRENCY,
                appointment_id=appointment.id if appointment is not None else None,
                has_coverage=coverage is not None,
                copay_cents=copay_cents(coverage),
                claim=(
                    UnbilledClaimSummary(
                        id=claim.id,
                        control_number=claim.control_number,
                        state=claim.state,
                        frequency_code=claim.frequency_code,
                    )
                    if claim is not None
                    else None
                ),
            )
        )

    audit.log(
        AuditAction.SESSION_VIEWED,
        user,
        request,
        resource_type=ResourceType.SESSION,
        resource_id="unbilled-queue",
        changes={
            "count": len(items),
            "session_ids": [item.session_id for item in items],
        },
    )
    return UnbilledQueueResponse(items=items)
