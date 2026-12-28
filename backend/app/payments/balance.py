# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What a client owes, computed from the charge ledger and stored nowhere.

A balance is arithmetic over rows, not a column. A stored one drifts the
first time a webhook lands out of order or a remittance posts twice, and the
drift is invisible because a stored number always looks like an answer.

The rules, once, here:

* **Owed** — ``session`` (the full-rate visit charge) and ``patient_resp``
  (what the payer says the client owes). A bill stays a bill; a payment
  CANCELS it rather than erasing it.
* **One bill per visit.** A ``session`` row is the bill and an attempt to pay
  it, so a declined card, a refund or a lost dispute followed by a fresh
  attempt leaves several. Only the newest one on a visit is owed
  (:func:`visit_bills`); every attempt still counts on the collected side.
  Two that both collected then read as a refund owed, not as nothing.

  Getting that backwards is the bug this module had first. If a paid bill
  stopped being owed, a ``session`` row — both the bill and its own payment
  attempt — would lose its owed side on success while keeping its collected
  side, and every client who had paid would read as owed a refund. Keeping
  both sides makes a paid session net to zero.
* **Collected** — ``session``, ``copay`` and ``payment`` rows in a status
  where the practice holds the funds, less what was refunded. ``refunded``,
  ``failed`` and ``dispute_lost`` collected nothing; ``disputed`` is money held
  but at risk and counts as collected until it resolves.
* **A refund is never owed again.** Money handed back on the ``session`` row
  that bills a visit lowers that bill by the same amount (:func:`refund_forgiven`),
  but only as far as the visit still owes: refunding a duplicate charge or an
  overpayment returns a credit and forgives nothing. Collecting it again is a
  new charge the clinician makes, and that charge is the visit's bill. A
  ``session`` charge on no visit is its own bill, so its refund forgives in full.
  Except for a client with a row on no visit that pays bills
  (:func:`pays_on_no_visit`): which bill it paid is unknown, so no refund forgives.
* ``payment`` exists so money can be collected against a bill somebody else
  raised. A ``session`` charge cannot: it is itself a bill, so settling a
  ``patient_resp`` with one would re-bill the amount it was paying off.
* **Written off** — ``write_off`` rows reduce the balance with nobody paying.
* ``contractual_adjustment`` is owed by nobody and never touches the balance.
  Summarised separately so a statement can explain where the rest of the
  practice's rate went.
* ``credit`` reduces the balance and may take it negative — that is the
  point. A negative balance is a refund the practice owes; rendering it as
  zero would hide that.

Ledger amounts are positive magnitudes (the table enforces it); sign is
applied here, by kind, so no reader elsewhere has to remember which are
negative.

:func:`outcome_is_known` answers a different question that every caller of
the arithmetic needs beside it: whether the rows are the whole story. They
are not, for a client whose payer sends its remittances somewhere else — see
that function.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from ..models.coverage import Payer
    from ..models.payments import PatientCharge
    from ..repositories.patient_payment import PatientPaymentRepository


def outcome_is_known(payer: Payer | None) -> bool:
    """Whether this client's settled amounts reach us at all.

    A balance is only the whole of what a client owes if we learn what the
    payer paid and what it left them. That answer arrives as an 835 and
    becomes a ``patient_resp`` row. Where the 835 goes to a previous
    clearinghouse or a billing service instead, no row is ever written — so
    the client's share of an insured visit is not WRONG on the balance, it is
    absent from it, and absent reads as nothing owed.

    That is the failure worth naming: a stale figure at least looks like a
    figure, while a missing one looks like a settled account. She does not
    chase what she cannot see.

    A client with no coverage on file is private pay. There is no payer, no
    remittance to wait for and nothing unknown, so their balance is the whole
    of it.
    """
    return payer is None or payer.enroll_remittance


#: Kinds that put money on the client's tab. Owed regardless of status: a
#: bill is a bill until it is paid off, written off or credited away.
OWED_KINDS = frozenset({"session", "patient_resp"})

#: The kind that is a visit's bill and its own payment attempt at once.
SESSION_KIND = "session"

#: The charge kinds that mean a visit has been paid for. Only the full-rate
#: session charge does: a copay is a part payment on a visit the payer has yet
#: to be billed for, and the remaining kinds are money facts about a visit that
#: was already claimed.
SETTLING_CHARGE_KINDS = frozenset({SESSION_KIND})

#: Kinds that represent money the client actually handed over.
COLLECTED_KINDS = frozenset({"session", "copay", "payment"})

#: Statuses in which money is in the practice's hands. ``disputed`` is here
#: deliberately: the funds are held pending the cardholder's bank, and the
#: ledger has a distinct ``dispute_lost`` for the outcome where they are not.
MONEY_ARRIVED = frozenset({"succeeded", "part_refunded", "disputed"})


@dataclass(frozen=True)
class VisitBalance:
    """One visit's line on a statement.

    ``appointment_id`` is ``None`` for the rows that hang off no visit — a
    late-cancellation fee, a credit, a balance the practice raised by hand.
    They are collapsed into a single unattributed line rather than dropped,
    because a statement whose lines do not sum to its total is worse than one
    with an "other" row.
    """

    appointment_id: str | None
    owed_cents: int = 0
    collected_cents: int = 0
    written_off_cents: int = 0
    adjusted_cents: int = 0
    credited_cents: int = 0

    @property
    def balance_cents(self) -> int:
        return self.owed_cents - self.collected_cents - self.written_off_cents - self.credited_cents


@dataclass(frozen=True)
class BalanceSummary:
    """What the client owes the practice, and the arithmetic behind it."""

    owed_cents: int = 0
    collected_cents: int = 0
    written_off_cents: int = 0
    adjusted_cents: int = 0
    credited_cents: int = 0
    by_visit: Sequence[VisitBalance] = field(default_factory=tuple)

    @property
    def balance_cents(self) -> int:
        """Positive means the client owes; negative means the practice does."""
        return self.owed_cents - self.collected_cents - self.written_off_cents - self.credited_cents


@dataclass
class _Bucket:
    """Mutable accumulator; frozen into a :class:`VisitBalance` at the end."""

    owed: int = 0
    collected: int = 0
    written_off: int = 0
    adjusted: int = 0
    credited: int = 0
    refunded: int = 0
    loose_refunded: int = 0

    @property
    def forgiven(self) -> int:
        """The part of the refunds the bill would otherwise owe again."""
        before = self.owed - self.collected - self.written_off - self.credited
        return min(self.refunded, max(before, 0)) + self.loose_refunded


def _buckets(rows: list[PatientCharge]) -> dict[str | None, _Bucket]:
    """Each visit's sums, keyed by appointment id; ``None`` holds the rows on no visit."""
    bills = visit_bills(rows)
    unsure = {charge.patient_id for charge in rows if pays_on_no_visit(charge)}
    per_visit: dict[str | None, _Bucket] = defaultdict(_Bucket)
    for charge in rows:
        bucket = per_visit[charge.appointment_id]
        amount = charge.amount_cents
        owed = is_owed(charge, bills)
        if owed:
            bucket.owed += amount
        bucket.collected += collected_cents(charge)
        refund = 0 if charge.patient_id in unsure else refunded_cents(charge)
        if charge.kind == SESSION_KIND and charge.appointment_id is None:
            bucket.loose_refunded += refund
        elif charge.kind == SESSION_KIND:
            # Only the bill's own refund: a charge made after it is the clinician billing again.
            bucket.refunded += refund if owed else 0
        elif charge.kind == "write_off":
            bucket.written_off += amount
        elif charge.kind == "contractual_adjustment":
            bucket.adjusted += amount
        elif charge.kind == "credit":
            bucket.credited += amount
    return per_visit


def pays_on_no_visit(charge: PatientCharge) -> bool:
    """A ``payment`` or ``copay`` on no visit that holds money, or any ``write_off`` or ``credit``.

    Each lowers bills on visits it does not name. A ``session`` on no visit is its own bill.
    """
    if charge.appointment_id is not None or charge.kind in OWED_KINDS:
        return False
    return collected_cents(charge) > 0 or charge.kind in ("write_off", "credit")


def visit_is_paid(payments: PatientPaymentRepository, appointment_id: str) -> bool:
    """A session charge holds money for the visit, part refunded or disputed included."""
    kinds = payments.paid_charge_kinds([appointment_id]).get(appointment_id, set())
    return bool(kinds & SETTLING_CHARGE_KINDS)


def visit_bills(charges: Iterable[PatientCharge]) -> dict[tuple[str, str], PatientCharge]:
    """The ``session`` row that bills each visit, keyed by ``(patient_id, appointment_id)``.

    The newest one: earlier rows on the visit are attempts it replaced.
    """
    bills: dict[tuple[str, str], PatientCharge] = {}
    for charge in charges:
        if charge.kind != SESSION_KIND or charge.appointment_id is None:
            continue
        key = (charge.patient_id, charge.appointment_id)
        held = bills.get(key)
        if held is None or (held.created_at, held.id) < (charge.created_at, charge.id):
            bills[key] = charge
    return bills


def is_owed(charge: PatientCharge, bills: dict[tuple[str, str], PatientCharge]) -> bool:
    """A bill, whether or not it has since been paid.

    Does NOT consult ``status`` or ``settled_by_charge_id``: dropping a paid
    bill while keeping its payment drives the balance below zero.
    """
    if charge.kind == SESSION_KIND and charge.appointment_id is not None:
        return bills[(charge.patient_id, charge.appointment_id)].id == charge.id
    return charge.kind in OWED_KINDS


def collected_cents(charge: PatientCharge) -> int:
    """What this row put in the practice's hands and it still holds."""
    if charge.kind not in COLLECTED_KINDS or charge.status not in MONEY_ARRIVED:
        return 0
    return charge.amount_cents - charge.refunded_cents


def refunded_cents(charge: PatientCharge) -> int:
    """What the processor has handed back on this row; a full refund is all of it."""
    if charge.status == "refunded":
        return charge.amount_cents
    return charge.refunded_cents


def refund_forgiven(charges: Iterable[PatientCharge]) -> dict[str | None, int]:
    """Per visit, how much of its bill the refunds on that bill forgave.

    Never more than the visit would otherwise owe, so a refund that returns a
    duplicate charge or an overpayment leaves the bill whole. ``None`` sums the
    charges on no visit, each forgiven its own refund (:func:`bill_forgiven`).
    """
    return {
        visit: forgiven
        for visit, bucket in _buckets(list(charges)).items()
        if (forgiven := bucket.forgiven) > 0
    }


def bill_forgiven(bill: PatientCharge, forgiven: dict[str | None, int]) -> int:
    """What refunds forgave of one owed ``session`` row, from :func:`refund_forgiven`.

    A charge on no visit is its own bill, so its whole refund, where the map forgave any.
    """
    if bill.appointment_id is None:
        return refunded_cents(bill) if None in forgiven else 0
    return forgiven.get(bill.appointment_id, 0)


def visit_billed_cents(charges: Iterable[PatientCharge]) -> dict[str, int]:
    """What each visit's bill charges the client, less what a refund forgave."""
    rows = list(charges)
    forgiven = refund_forgiven(rows)
    return {
        visit: bill.amount_cents - forgiven.get(visit, 0)
        for (_, visit), bill in visit_bills(rows).items()
    }


def patient_balance(charges: Iterable[PatientCharge]) -> BalanceSummary:
    """Summarise a client's ledger rows.

    Pure: it reads the rows it is handed and touches nothing else, so the
    chart header, the statement PDF and the practice-wide balances list can
    all render from the same arithmetic without a query apiece.
    """
    per_visit = _buckets(list(charges))
    totals = _Bucket()
    for bucket in per_visit.values():
        totals.owed += bucket.owed - bucket.forgiven
        totals.collected += bucket.collected
        totals.written_off += bucket.written_off
        totals.adjusted += bucket.adjusted
        totals.credited += bucket.credited

    # Visits first, in a stable order, then the unattributed line last — a
    # statement reads chronologically and ends with "everything else".
    ordered: list[str | None] = [*sorted(key for key in per_visit if key is not None)]
    by_visit = [
        VisitBalance(
            appointment_id=key,
            owed_cents=per_visit[key].owed - per_visit[key].forgiven,
            collected_cents=per_visit[key].collected,
            written_off_cents=per_visit[key].written_off,
            adjusted_cents=per_visit[key].adjusted,
            credited_cents=per_visit[key].credited,
        )
        for key in ordered + ([None] if None in per_visit else [])
    ]

    return BalanceSummary(
        owed_cents=totals.owed,
        collected_cents=totals.collected,
        written_off_cents=totals.written_off,
        adjusted_cents=totals.adjusted,
        credited_cents=totals.credited,
        by_visit=tuple(by_visit),
    )
