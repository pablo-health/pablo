# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Whether a claim produced part of a client's balance.

A client's share of a claimed visit is set by the payer, and forgiving it is
a different decision from forgiving a self-pay bill: it needs a documented
reason and a practice admin's approval. The write-off route and the rate
pre-fill both ask here which visits a claim covers, so they agree.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .balance import patient_balance

if TYPE_CHECKING:
    from collections.abc import Iterable

    from ..models.payments import PatientCharge
    from ..repositories.claims import ClaimRepository

#: The frequency code of a claim that cancels its parent; it leaves the visit self-pay.
VOID_FREQUENCY_CODE = "8"
ORIGINAL_FREQUENCY_CODE = "1"


def claimed_visits(claims: ClaimRepository, appointment_ids: Iterable[str]) -> set[str]:
    """The visits whose newest claim is live, whatever its state.

    Not a void, which leaves the visit self-pay, nor an original draft, which
    no payer has yet; :func:`app.routes.patient_payments.open_claim_on_visit`
    draws the same two lines.
    """
    wanted = sorted(set(appointment_ids))
    if not wanted:
        return set()
    return {
        appointment_id
        for appointment_id, claim in claims.latest_by_appointment(wanted).items()
        if claim.frequency_code != VOID_FREQUENCY_CODE
        and not (claim.state == "draft" and claim.frequency_code == ORIGINAL_FREQUENCY_CODE)
    }


def has_insured_part(ledger: list[PatientCharge], claimed: set[str]) -> bool:
    """Whether what the client owes now includes a part a claim produced.

    That part is a ``patient_resp`` row no payment has settled, or a claimed
    visit still owing. A payment is a lump sum against the whole balance, so a
    balance mixing self-pay and insured parts counts as insured.
    """
    summary = patient_balance(ledger)
    if summary.balance_cents <= 0:
        return False
    if any(row.kind == "patient_resp" and row.settled_by_charge_id is None for row in ledger):
        return True
    return any(
        visit.appointment_id in claimed and visit.balance_cents > 0 for visit in summary.by_visit
    )
