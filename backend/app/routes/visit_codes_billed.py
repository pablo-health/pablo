# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A colleague's visit codes, for someone who bills for the practice.

Whoever may bill (``billing_access.can_bill``) reads and sets any visit's codes,
grant or not, and never its note. What they set is always hand-set. The visit's own
clinician keeps their own path (``routes.visit_codes``).
"""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING

from pydantic import BaseModel

from ..api_errors import BadRequestError, ConflictError, ForbiddenError
from ..claims.visit_coding import (
    CHOSEN_FIELDS,
    BilledVisit,
    VisitCodes,
    read_billed_visit,
    write_billed,
)
from ..models.audit import AuditAction
from ..models.validators import normalize_service_code
from ..notes.mdm import EM_CODES
from ..people_term_lookup import practice_row_for
from ..utcnow import utc_now

if TYPE_CHECKING:
    from collections.abc import Collection

    from fastapi import Request

    from ..models import User
    from ..services import AuditService


class VisitCodesResponse(BaseModel):
    service_code: str | None
    add_on_code: str | None
    codes_source: str
    note_em_code: str | None
    note_add_on_code: str | None
    billing_question: str | None
    billing_question_codes: list[str] | None
    codes_reopened: bool
    may_choose: bool
    """Whether the caller may answer the question or set the codes."""

    @classmethod
    def of(cls, codes: VisitCodes, *, may_choose: bool) -> VisitCodesResponse:
        return cls(**asdict(codes), may_choose=may_choose)


def colleague_visit_billed(appointment_id: str, user: User) -> BilledVisit | None:
    """The visit, when ``user`` bills and is not its clinician; else ``None``."""
    billed = read_billed_visit(practice_row_for(user), user, appointment_id)
    return billed if billed is not None and billed.user_id != user.id else None


def set_billed_codes(
    billed: BilledVisit,
    em_code: str,
    add_on: str | None,
    user: User,
    request: Request,
    audit: AuditService,
) -> VisitCodesResponse:
    """Set the codes and close any open question; 409 while the note is unlocked."""
    written = (
        None if billed.codes.codes_reopened else write_billed(billed.id, em_code, add_on, utc_now())
    )
    if written is None:
        raise ConflictError("The note is unlocked; its codes can be set once it is signed again")
    audit.log_appointment_action(
        AuditAction.APPOINTMENT_UPDATED,
        user,
        request,
        billed.id,
        patient_id=billed.patient_id,
        changes={"changed_fields": sorted(CHOSEN_FIELDS)},
    )
    return VisitCodesResponse.of(written.codes, may_choose=True)


def bill_hand_edit(
    appointment_id: str,
    fields: Collection[str],
    code: str | None,
    user: User,
    request: Request,
    audit: AuditService,
) -> VisitCodesResponse | None:
    """An appointment edit of a colleague's service code by someone who bills; ``None`` if not.

    It may change the service code and nothing else. The add-on stays, unless the new
    code is not E/M, which an add-on cannot ride on.
    """
    if code is None:
        return None
    billed = colleague_visit_billed(appointment_id, user)
    if billed is None:
        return None
    if set(fields) != {"service_code"}:
        raise ForbiddenError(
            "Only the service code of a colleague's visit can be changed here",
            code="CLINICIAN_ROLE_FORBIDS",
        )
    code = normalize_service_code(code)
    if code is None:
        raise BadRequestError("Enter a service code")
    add_on = billed.codes.add_on_code if code in EM_CODES else None
    return set_billed_codes(billed, code, add_on, user, request, audit)
