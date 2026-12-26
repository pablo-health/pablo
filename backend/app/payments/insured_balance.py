# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Whether a claim produced part of a client's balance.

A client's share of a claimed visit is set by the payer, and forgiving it is
a different decision from forgiving a self-pay bill: it needs a documented
reason and a practice admin's approval. The write-off route and the rate
pre-fill both ask here which visits a claim covers, so they agree.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..claims.watchdog import OPEN_STATES
from .balance import collected_cents, patient_balance

if TYPE_CHECKING:
    from collections.abc import Iterable

    from ..models.claims import Claim
    from ..models.payments import PatientCharge
    from ..repositories.claims import ClaimRepository

#: The frequency code of a claim that cancels its parent; it leaves the visit self-pay.
VOID_FREQUENCY_CODE = "8"
ORIGINAL_FREQUENCY_CODE = "1"


def claim_is_with_payer(claim: Claim) -> bool:
    """Not a void, which leaves the visit self-pay, nor an original draft, which no payer has."""
    return claim.frequency_code != VOID_FREQUENCY_CODE and not (
        claim.state == "draft" and claim.frequency_code == ORIGINAL_FREQUENCY_CODE
    )


def claimed_visits(claims: ClaimRepository, appointment_ids: Iterable[str]) -> set[str]:
    """The visits whose newest claim is with a payer, whatever its state."""
    wanted = sorted(set(appointment_ids))
    if not wanted:
        return set()
    latest = claims.latest_by_appointment(wanted)
    return {visit for visit, claim in latest.items() if claim_is_with_payer(claim)}


def open_claim_on_visit(claims: ClaimRepository, appointment_id: str) -> Claim | None:
    """The visit's newest claim while the payer may still bill the client a share of it.

    A void or a paid claim is not open: a void leaves the visit self-pay, and paid is settled.
    Nor is an original draft (frequency 1): no payer has it, and a draft cannot be voided.
    A replacement draft (frequency 7) stays open, because its parent is with a payer.
    """
    claim = claims.latest_by_appointment([appointment_id]).get(appointment_id)
    if claim is None or not claim_is_with_payer(claim) or claim.state not in OPEN_STATES:
        return None
    return claim


def has_insured_part(ledger: list[PatientCharge], claimed: set[str]) -> bool:
    """Whether what the client owes now includes a part a claim produced.

    That part is a ``patient_resp`` row its settling payment no longer covers,
    or a claimed visit still owing. Credits with no visit pay the oldest bills
    first; an admin-approved insured write-off pays the insured ones first.
    """
    summary = patient_balance(ledger)
    if summary.balance_cents <= 0:
        return False
    rows = sorted(ledger, key=lambda row: (row.created_at, row.id))
    # A settling payment counts only while it still holds the money: a refund
    # or a lost dispute puts the payer-set share back on the client.
    held = {row.id: collected_cents(row) for row in rows if row.appointment_id is None}
    visits = {visit.appointment_id: visit for visit in summary.by_visit}
    resp_visits = {row.appointment_id for row in rows if row.kind == "patient_resp"}
    bills: list[_Bill] = []
    pool = insured_pool = 0
    for row in rows:
        visit = row.appointment_id
        if visit is not None:
            if visit in visits:
                balance = visits.pop(visit).balance_cents
                bills.append(_Bill(max(balance, 0), visit in claimed or visit in resp_visits))
                pool += max(-balance, 0)
        elif row.kind == "patient_resp":
            paid = min(row.amount_cents, held.get(row.settled_by_charge_id or "", 0))
            if paid:
                held[row.settled_by_charge_id or ""] -= paid
            bills.append(_Bill(row.amount_cents - paid, insured=True))
        elif row.kind == "session":
            bills.append(_Bill(row.amount_cents, insured=False))
        elif row.kind == "write_off" and row.insured_balance:
            insured_pool += row.amount_cents
        elif row.kind in ("write_off", "credit"):
            pool += row.amount_cents
    pool += _pay_down([bill for bill in bills if bill.insured], insured_pool)
    pool += sum(held.values())
    _pay_down(bills, pool)
    return any(bill.insured and bill.owing > 0 for bill in bills)


@dataclass
class _Bill:
    owing: int
    insured: bool


def _pay_down(bills: list[_Bill], credit: int) -> int:
    """Apply ``credit`` to ``bills`` oldest first; return what is left over."""
    for bill in bills:
        paid = min(bill.owing, credit)
        bill.owing -= paid
        credit -= paid
    return credit
