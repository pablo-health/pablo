# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Confirming a public-booking hold: its two tokens, and where the booking lands.

A hold carries two secrets. The confirmation token is mailed to the address on
the form and is the only one that confirms the hold or attaches it to an
existing chart. The manage token goes back in the booking response; it views
and cancels the booking, and never confirms it.
"""

from __future__ import annotations

import hashlib
import secrets
from typing import TYPE_CHECKING

from ..models.audit import ACTOR_TYPE_ANONYMOUS, AuditAction

if TYPE_CHECKING:
    from fastapi import Request

    from ..repositories.patient import PatientRepository
    from ..scheduling_engine.models.appointment import Appointment
    from ..scheduling_engine.services.scheduling import SchedulingService
    from ..services import AuditService
    from .public_booking import CoverageRepos, PublicBookingContext


def token_digest(token: str) -> str:
    """The SHA-256 hex digest stored in place of a token."""
    return hashlib.sha256(token.encode()).hexdigest()


def mint_token() -> tuple[str, str]:
    """A fresh token and its digest."""
    token = secrets.token_urlsafe(32)
    return token, token_digest(token)


def _carry_coverage_to_existing_chart(
    placeholder_id: str, existing_id: str, repos: CoverageRepos
) -> None:
    """Move a placeholder's intake coverage onto the chart it merged into.

    The existing chart's own coverage, if it has one, is never touched: the
    placeholder's row is deactivated instead, and what the client typed
    stays readable on it for a person to reconcile.
    """
    typed = repos.coverage.get_active(placeholder_id)
    if typed is None:
        return
    if repos.coverage.get_active(existing_id) is None:
        repos.coverage.update(typed.model_copy(update={"patient_id": existing_id}))
    else:
        repos.coverage.update(typed.model_copy(update={"active": False}))


def release_the_loser(
    appt: Appointment,
    ctx: PublicBookingContext,
    scheduling: SchedulingService,
    patient_repo: PatientRepository,
    http_request: Request,
    audit: AuditService,
) -> None:
    """The slot went to someone else while this hold sat pending or lapsed.

    Cancels this hold and soft-deletes its placeholder explicitly rather
    than relying on the request rolling back — the winner's write already
    committed, so this cleanup has to be its own, separately-committed
    step for the two paths to agree on a single non-cancelled appointment.
    """
    scheduling.cancel_appointment(appt.id, ctx.link.user_id)
    placeholder = patient_repo.get(appt.patient_id, ctx.link.user_id)
    if placeholder is not None and placeholder.status == "pending":
        patient_repo.delete(placeholder.id, ctx.link.user_id)
        audit.log_patient_action(
            AuditAction.PATIENT_DELETED,
            ctx.owner,
            http_request,
            placeholder,
            changes={"source": "public_booking_hold_lost_race"},
            actor_type=ACTOR_TYPE_ANONYMOUS,
        )
    audit.log_appointment_action(
        AuditAction.APPOINTMENT_UPDATED,
        ctx.owner,
        http_request,
        appt.id,
        patient_id=appt.patient_id,
        changes={"source": "public_booking", "status": "cancelled_slot_taken"},
        actor_type=ACTOR_TYPE_ANONYMOUS,
    )


def promote_pending_patient(
    appt: Appointment,
    ctx: PublicBookingContext,
    patient_repo: PatientRepository,
    repos: CoverageRepos,
    scheduling: SchedulingService,
    http_request: Request,
    audit: AuditService,
) -> Appointment:
    """Turn a confirmed hold's quarantined placeholder into a real chart.

    Only the emailed confirmation token reaches here, so the address is
    verified. When exactly one live chart carries it, the appointment moves
    onto that chart and the placeholder is dropped; the chart's own fields are
    never touched. Otherwise, with no match or several, the placeholder itself
    becomes an active patient. Callers must use the returned appointment, not
    their own copy.
    """
    placeholder = patient_repo.get(appt.patient_id, ctx.link.user_id)
    if placeholder is None or placeholder.status != "pending":
        return appt  # already promoted (e.g. the idempotent second confirm)

    existing = patient_repo.find_sole_by_email(str(placeholder.email), ctx.link.user_id)
    if existing is not None:
        appt = scheduling.update_appointment(appt.id, ctx.link.user_id, patient_id=existing.id)
        _carry_coverage_to_existing_chart(placeholder.id, existing.id, repos)
        patient_repo.delete(placeholder.id, ctx.link.user_id)
        audit.log_appointment_action(
            AuditAction.APPOINTMENT_UPDATED,
            ctx.owner,
            http_request,
            appt.id,
            patient_id=existing.id,
            changes={"source": "public_booking", "attached": "verified_email"},
            actor_type=ACTOR_TYPE_ANONYMOUS,
        )
        audit.log_patient_action(
            AuditAction.PATIENT_DELETED,
            ctx.owner,
            http_request,
            placeholder,
            changes={"source": "public_booking_placeholder_merged"},
            actor_type=ACTOR_TYPE_ANONYMOUS,
        )
        return appt

    placeholder.status = "active"
    patient_repo.update(placeholder)
    audit.log_patient_action(
        AuditAction.PATIENT_UPDATED,
        ctx.owner,
        http_request,
        placeholder,
        changes={"source": "public_booking", "status": "active"},
        actor_type=ACTOR_TYPE_ANONYMOUS,
    )
    return appt
