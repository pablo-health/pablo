# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who sees a client's amounts, and which claims that leaves a caller.

A client's charges, balance and rate are for the clinicians ``VIEW_RATES``
names and for whoever may bill for the practice. A claim is narrower than the
client: the clinician who ran a visit files and follows the claim for it, and
sees that claim's amounts, whatever their role on the client.

Every claim route asks :func:`claims_shown` (through
``app.routes.claim_access``), and the chart export asks :func:`sees_amounts`,
so the rule changes here and nowhere else.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from ..billing_access import can_bill
from ..db import get_db_session
from ..db.models import AppointmentRow
from ..people_term_lookup import practice_row_for
from ..repositories.postgres.patient import _is_uuid
from .clinician_roles import ClinicianAction, for_client, rate_visible

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from ..models import User
    from ..models.claims import Claim


def may_bill(user: User) -> bool:
    """Whether ``user`` may bill for their practice (``billing_access.can_bill``)."""
    practice = practice_row_for(user)
    return practice is not None and can_bill(practice, user)


def sees_amounts(user: User, patient_id: str) -> bool:
    """Whether ``user`` sees this client's charges, balance and rate."""
    return for_client(user, patient_id).may(ClinicianAction.VIEW_RATES) or may_bill(user)


def visits_run(user_id: str, appointment_ids: Iterable[str]) -> set[str]:
    """Which of the visits ``user_id`` ran: the appointment's own clinician.

    Never the claim's rendering provider, which is a name copied onto the claim.
    """
    ids = [visit for visit in appointment_ids if _is_uuid(visit)]
    if not ids:
        return set()
    rows = get_db_session().execute(
        select(AppointmentRow.id).where(
            AppointmentRow.id.in_(ids), AppointmentRow.user_id == user_id
        )
    )
    return {str(visit) for (visit,) in rows}


def claims_shown(user_id: str, claims: Sequence[Claim]) -> list[Claim]:
    """The claims of ``claims`` a caller who may not bill sees, in order.

    Every claim on a client whose amounts their role shows, and elsewhere only
    a claim for visits they ran themselves. A claim naming no visit is nobody's
    by that second rule.
    """
    by_role = rate_visible(user_id, {claim.patient_id for claim in claims})
    rest = [claim for claim in claims if claim.patient_id not in by_role]
    ran = visits_run(user_id, {visit for claim in rest for visit in _visits(claim)})
    return [
        claim
        for claim in claims
        if claim.patient_id in by_role or (_visits(claim) and _visits(claim) <= ran)
    ]


def _visits(claim: Claim) -> set[str]:
    return {line.appointment_id for line in claim.lines if line.appointment_id is not None}
