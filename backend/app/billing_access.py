# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who may bill for the practice, and the one read that lets them.

:func:`can_bill` is the only test of the billing capability, so a caller never
checks "is owner" itself; ``practice_biller_sql`` is its form in a row policy.
:func:`read_claim_source` is the claim fields of any session in the practice,
read past the row policies through ``practice_claim_source``
(``app.db.practice_directory``); it refuses anyone :func:`can_bill` refuses.
:func:`read_enrollment_status` is the same for where the visit's clinician
stands with the claim's payer, and also answers that clinician.
:func:`read_billing_client` is one client's name and own rate, the only read of
the client the money routes make; it also answers a clinician holding a grant.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, fields
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from .credentialing.participation import DEFAULT_STATUS
from .db.practice_directory import (
    BILLING_CLIENT_FUNCTION,
    CLAIM_SOURCE_FUNCTION,
    ENROLLMENT_FUNCTION,
)
from .db.practice_owner import is_owner_or_admin
from .permissions import practice_roles

if TYPE_CHECKING:
    from datetime import date, datetime

    from sqlalchemy.orm import Session

    from .db.platform_models import PracticeRow
    from .models import User
    from .models.claims import Claim


def can_bill(practice: PracticeRow, user: User) -> bool:
    """Whether ``user`` may build, correct or void a claim for any session in ``practice``.

    The practice owner, a practice admin, or a member holding the biller role.
    """
    return is_owner_or_admin(practice, user) or practice_roles.holds_role_here(user.id, "biller")


@dataclass(frozen=True)
class ClaimSource:
    """One visit as a claim names it; the columns ``practice_claim_source`` returns.

    The coverage fields are ``None`` when the client has no active coverage,
    the fee when the visit has no type, the NPI and taxonomy when the
    clinician has no profile. The client's own rate is not read: a payer is
    billed the type's fee. ``visit_paid`` is ``None`` when the source was
    read through grants, whose caller reads the client's charges itself.
    """

    appointment_id: str
    clinician_id: str
    patient_id: str
    appointment_type_id: str | None
    start_at: datetime
    service_code: str | None
    unit_count: int | None
    modifiers: list[str] | None
    diagnosis_codes: list[str] | None
    place_of_service: str | None
    video_link: str | None
    first_name: str
    last_name: str
    date_of_birth: date | None
    sex: str | None
    address_line1: str | None
    address_line2: str | None
    city: str | None
    state: str | None
    postal_code: str | None
    phone: str | None
    coverage_id: str | None
    payer_id: str | None
    member_id: str | None
    group_number: str | None
    plan_name: str | None
    subscriber_relationship: str | None
    subscriber_first_name: str | None
    subscriber_last_name: str | None
    subscriber_date_of_birth: date | None
    subscriber_sex: str | None
    subscriber_address_line1: str | None
    subscriber_address_line2: str | None
    subscriber_city: str | None
    subscriber_state: str | None
    subscriber_postal_code: str | None
    default_fee_cents: int | None
    npi_number: str | None
    taxonomy_code: str | None
    visit_paid: bool | None = None
    # The visit's own billing codes and their state (app.claims.visit_coding).
    add_on_code: str | None = None
    codes_source: str | None = None
    note_em_code: str | None = None
    note_add_on_code: str | None = None
    billing_question: str | None = None
    billing_question_codes: list[str] | None = None
    codes_reopened: bool | None = None
    codes_changed_at: datetime | None = None


_IDS = frozenset(
    {
        "appointment_id",
        "clinician_id",
        "patient_id",
        "appointment_type_id",
        "coverage_id",
        "payer_id",
    }
)


def read_claim_source(
    db: Session, practice: PracticeRow, user: User, appointment_id: str
) -> ClaimSource | None:
    """The claim fields of ``appointment_id``, for someone who may bill; else ``None``.

    ``None`` too for an unknown or malformed id, or a deleted client, so a
    refusal and a miss look the same. ``db`` is the request's session, scoped
    to ``practice``'s schema with ``user`` armed.
    """
    if not can_bill(practice, user):
        return None
    try:
        wanted = uuid.UUID(appointment_id)
    except ValueError:
        return None
    # nosemgrep: avoid-sqlalchemy-text -- a constant function name; values are bound
    statement = text(f"SELECT * FROM {CLAIM_SOURCE_FUNCTION}(:id)")  # noqa: S608 — a constant
    row = db.execute(statement, {"id": wanted}).mappings().first()
    if row is None:
        return None
    values: dict[str, Any] = {
        f.name: (str(row[f.name]) if f.name in _IDS and row[f.name] is not None else row[f.name])
        for f in fields(ClaimSource)
    }
    return ClaimSource(**values)


@dataclass(frozen=True)
class BillingClient:
    """One live client as their bills name them: what ``practice_billing_client`` returns."""

    id: str
    first_name: str
    last_name: str
    rate_cents: int | None


def read_billing_client(
    db: Session, practice: PracticeRow | None, user: User, patient_id: str
) -> BillingClient | None:
    """``patient_id``'s name and rate, for someone who may bill or holds a live grant on them.

    ``None`` for anyone else, and for an unknown, deleted or non-canonical id,
    so a refusal and a miss look the same.
    """
    try:
        if str(uuid.UUID(patient_id)) != patient_id:
            return None
    except ValueError:
        return None
    bills = practice is not None and can_bill(practice, user)
    if not bills and not db.scalar(
        text("SELECT has_patient_access(CAST(:pid AS uuid), :uid)"),
        {"pid": patient_id, "uid": user.id},
    ):
        return None
    # nosemgrep: avoid-sqlalchemy-text -- a constant function name; values are bound
    statement = text(
        f"SELECT id, first_name, last_name, rate_cents FROM {BILLING_CLIENT_FUNCTION}(:id)"  # noqa: S608 — a constant
    )
    row = db.execute(statement, {"id": uuid.UUID(patient_id)}).first()
    if row is None:
        return None
    return BillingClient(str(row.id), row.first_name, row.last_name, row.rate_cents)


def read_enrollment_status(
    db: Session, practice: PracticeRow, user: User, claim: Claim
) -> str | None:
    """The visit's clinician's participation status with ``claim``'s payer, or ``None``.

    ``None`` when the claim names no visit, the visit is gone, or ``user`` is
    neither the claim's clinician nor someone who may bill. No row is
    out-of-network, as in ``participation.status_for``.
    """
    visit = next((line.appointment_id for line in claim.lines if line.appointment_id), None)
    if visit is None:
        return None
    if user.id != claim.owner_user_id and not can_bill(practice, user):
        return None
    try:
        ids = {"appointment": uuid.UUID(visit), "payer": uuid.UUID(claim.payer_id)}
    except ValueError:
        return None
    # nosemgrep: avoid-sqlalchemy-text -- a constant function name; values are bound
    statement = text(
        f"SELECT status FROM {ENROLLMENT_FUNCTION}(:appointment, :payer)"  # noqa: S608 — a constant
    )
    row = db.execute(statement, ids).first()
    if row is None:
        return None
    return str(row.status) if row.status is not None else DEFAULT_STATUS
