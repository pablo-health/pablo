# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""PostgreSQL :class:`PatientPaymentRepository` implementation.

Every query runs on the request's tenant-scoped session, so the practice
boundary is the schema and the per-client boundary is the ``has_patient_access``
row policy on both tables — a clinician with no grant on a client sees no card
and no charges, and cannot write either. There is no additional access
predicate in this file for the same reason there is none in the notes
repository: adding one would put a second, drifting copy of the rule beside the
one the database already enforces.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import select, text, union
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased

from ...db.models import (
    COLLECTING_CHARGE_KINDS,
    DEFAULT_CHARGE_CURRENCY,
    PatientChargeRow,
    PatientPaymentMethodRow,
)
from ...models.payments import CardOnFile, PatientCharge
from ...payments.balance import MONEY_ARRIVED, SESSION_KIND, patient_balance
from ...utcnow import utc_now
from ..patient_payment import (
    PatientPaymentRepository,
    PaymentAlreadyInFlightError,
    VisitChargeInFlightError,
    WriteOffExceedsBalanceError,
)

#: The unique partial indexes that refuse a second pending balance payment for
#: one client and a second pending card charge on one visit. Matched on the
#: driver's message rather than assuming every IntegrityError from this insert
#: is one of them — a future constraint must not be reported as "in flight".
_ONE_PENDING_PAYMENT = "ux_patient_charges_one_pending_payment"
_ONE_PENDING_VISIT_CHARGE = "ux_patient_charges_one_pending_visit_charge"

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime

    from sqlalchemy.orm import Session

#: How many ledger rows the server sends at a time when a period export is
#: draining the table.
STREAM_BATCH = 500


def _to_card(row: PatientPaymentMethodRow) -> CardOnFile:
    return CardOnFile(
        id=row.id,
        patient_id=row.patient_id,
        processor_kind=row.processor_kind,
        stripe_customer_id=row.stripe_customer_id,
        stripe_payment_method_id=row.stripe_payment_method_id,
        card_brand=row.card_brand,
        card_last4=row.card_last4,
        card_exp_month=row.card_exp_month,
        card_exp_year=row.card_exp_year,
    )


def _to_charge(row: PatientChargeRow) -> PatientCharge:
    return PatientCharge(
        id=row.id,
        patient_id=row.patient_id,
        appointment_id=row.appointment_id,
        kind=row.kind,
        claim_id=row.claim_id,
        write_off_reason=row.write_off_reason,
        insured_balance=row.insured_balance,
        approved_by=row.approved_by,
        note=row.note,
        method=row.method,
        payment_reference=row.payment_reference,
        settled_by_charge_id=row.settled_by_charge_id,
        amount_cents=row.amount_cents,
        refunded_cents=row.refunded_cents,
        currency=row.currency,
        status=row.status,
        status_detail=row.status_detail,
        processor_kind=row.processor_kind,
        stripe_payment_intent_id=row.stripe_payment_intent_id,
        created_by_user_id=row.created_by_user_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class PostgresPatientPaymentRepository(PatientPaymentRepository):
    def __init__(self, session: Session) -> None:
        self._session = session

    # --- card on file ---

    def _card_row(self, patient_id: str) -> PatientPaymentMethodRow | None:
        return (
            self._session.execute(
                select(PatientPaymentMethodRow).where(
                    PatientPaymentMethodRow.patient_id == patient_id
                )
            )
            .scalars()
            .first()
        )

    def get_card_on_file(self, patient_id: str) -> CardOnFile | None:
        row = self._card_row(patient_id)
        return _to_card(row) if row is not None else None

    def start_card_setup(
        self, *, patient_id: str, stripe_customer_id: str, user_id: str, processor_kind: str
    ) -> CardOnFile:
        row = PatientPaymentMethodRow(
            id=uuid.uuid4().hex,
            patient_id=patient_id,
            processor_kind=processor_kind,
            stripe_customer_id=stripe_customer_id,
            created_by_user_id=user_id,
            created_at=utc_now(),
        )
        self._session.add(row)
        self._session.commit()
        return _to_card(row)

    def complete_card_setup(  # noqa: PLR0913 — the display triple plus its keys
        self,
        *,
        patient_id: str,
        stripe_payment_method_id: str,
        brand: str | None,
        last4: str | None,
        exp_month: int | None,
        exp_year: int | None,
        user_id: str,
    ) -> CardOnFile | None:
        row = self._card_row(patient_id)
        if row is None:
            return None
        row.stripe_payment_method_id = stripe_payment_method_id
        row.card_brand = brand
        row.card_last4 = last4
        row.card_exp_month = exp_month
        row.card_exp_year = exp_year
        # The clinician who last put a card on file, not the one who first
        # started setup — this row is about the card that is there now.
        row.created_by_user_id = user_id
        row.updated_at = utc_now()
        self._session.commit()
        return _to_card(row)

    # --- charge ledger ---

    def _charge_row(self, charge_id: str) -> PatientChargeRow:
        row = self._session.get(PatientChargeRow, charge_id)
        if row is None:
            # This repository created the row and committed it moments ago, so
            # its absence is a broken invariant, not a caller error.
            msg = f"charge {charge_id!r} vanished between writes"
            raise LookupError(msg)
        return row

    def stage_charge(  # noqa: PLR0913 — the ledger row's own shape
        self,
        *,
        patient_id: str,
        appointment_id: str | None,
        amount_cents: int,
        currency: str,
        user_id: str,
        processor_kind: str,
        kind: str = "session",
        claim_id: str | None = None,
    ) -> PatientCharge:
        row = PatientChargeRow(
            id=uuid.uuid4().hex,
            patient_id=patient_id,
            appointment_id=appointment_id,
            kind=kind,
            claim_id=claim_id,
            amount_cents=amount_cents,
            currency=currency,
            status="pending",
            processor_kind=processor_kind,
            # This path exists to call the processor, so the method is known
            # before the outcome is. It is not conditional on success: a
            # declined card is still how the practice tried to be paid, and a
            # ``failed`` row with no method could not satisfy the kind/method
            # constraint anyway.
            method="card",
            created_by_user_id=user_id,
            created_at=utc_now(),
        )
        try:
            # Inside a savepoint so a refusal leaves the session usable: the
            # caller answers 409 and the request ends, but a poisoned session
            # would take the audit write and anything else on it down with a
            # far less obvious error. The add is inside too, or the refused row
            # outlives the rollback and the request's own commit flushes it again.
            with self._session.begin_nested():
                self._session.add(row)
                self._session.flush()
        except IntegrityError as exc:
            if _ONE_PENDING_PAYMENT in str(exc.orig):
                raise PaymentAlreadyInFlightError(patient_id) from exc
            if _ONE_PENDING_VISIT_CHARGE in str(exc.orig):
                raise VisitChargeInFlightError(patient_id) from exc
            raise
        return _to_charge(row)

    def record_settlement(self, charge_id: str, *, settled_by_charge_id: str) -> None:
        row = self._charge_row(charge_id)
        row.settled_by_charge_id = settled_by_charge_id
        row.updated_at = utc_now()
        self._session.commit()

    def add_ledger_row(  # noqa: PLR0913 — the ledger row's own shape
        self,
        *,
        patient_id: str,
        kind: str,
        amount_cents: int,
        currency: str,
        user_id: str,
        appointment_id: str | None = None,
        claim_id: str | None = None,
        write_off_reason: str | None = None,
        note: str | None = None,
        method: str | None = None,
        payment_reference: str | None = None,
        insured_balance: bool = False,
        approved_by: str | None = None,
    ) -> PatientCharge:
        # The table enforces this, but an IntegrityError names a constraint
        # from inside a flush — a long way from the call that got it wrong,
        # and in a fixture it surfaces as a setup error rather than as a
        # failure that says what happened. Same rule, said at the call site.
        if (kind in COLLECTING_CHARGE_KINDS) != (method is not None):
            raise ValueError(
                f"kind={kind!r} and method={method!r} disagree: the kinds that "
                f"collect money ({', '.join(COLLECTING_CHARGE_KINDS)}) must name "
                "one, and no other kind may."
            )
        row = PatientChargeRow(
            id=uuid.uuid4().hex,
            patient_id=patient_id,
            appointment_id=appointment_id,
            kind=kind,
            claim_id=claim_id,
            write_off_reason=write_off_reason,
            insured_balance=insured_balance,
            approved_by=approved_by,
            note=note,
            method=method,
            payment_reference=payment_reference,
            amount_cents=amount_cents,
            currency=currency,
            # No processor was called, so there is nothing to reconcile: the
            # fact is true as soon as it is written.
            status="succeeded",
            created_by_user_id=user_id,
            created_at=utc_now(),
        )
        self._session.add(row)
        self._session.commit()
        return _to_charge(row)

    def add_write_off(  # noqa: PLR0913 — the write-off row's own shape
        self,
        *,
        patient_id: str,
        amount_cents: int,
        user_id: str,
        reason: str,
        note: str | None,
        insured_balance: bool = False,
        approved_by: str | None = None,
    ) -> PatientCharge:
        # A transaction-scoped advisory lock keyed on the client, not a row
        # lock: the balance is a sum over rows and there is no one row that
        # stands for it. Every write-off for this client queues here, reads
        # the ledger only once the previous one has committed, and the commit
        # inside ``add_ledger_row`` is what releases it.
        self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"ledger:{patient_id}"},
        )
        balance_cents = patient_balance(self.list_charges(patient_id)).balance_cents
        if amount_cents > balance_cents:
            raise WriteOffExceedsBalanceError(
                patient_id, amount_cents=amount_cents, balance_cents=balance_cents
            )
        return self.add_ledger_row(
            patient_id=patient_id,
            kind="write_off",
            amount_cents=amount_cents,
            currency=DEFAULT_CHARGE_CURRENCY,
            user_id=user_id,
            write_off_reason=reason,
            note=note,
            insured_balance=insured_balance,
            approved_by=approved_by,
        )

    def commit(self) -> None:
        self._session.commit()

    def record_payment_intent(self, charge_id: str, payment_intent_id: str) -> None:
        row = self._charge_row(charge_id)
        row.stripe_payment_intent_id = payment_intent_id
        row.updated_at = utc_now()
        self._session.commit()

    def close_charge(
        self, charge_id: str, *, status: str, status_detail: str | None
    ) -> PatientCharge:
        row = self._charge_row(charge_id)
        row.status = status
        row.status_detail = status_detail
        row.updated_at = utc_now()
        self._session.commit()
        return _to_charge(row)

    def list_charges(self, patient_id: str) -> list[PatientCharge]:
        rows = (
            self._session.execute(
                select(PatientChargeRow)
                .where(PatientChargeRow.patient_id == patient_id)
                .order_by(PatientChargeRow.created_at.desc())
            )
            .scalars()
            .all()
        )
        return [_to_charge(row) for row in rows]

    def list_all_charges(self) -> list[PatientCharge]:
        rows = (
            self._session.execute(
                select(PatientChargeRow).order_by(PatientChargeRow.created_at, PatientChargeRow.id)
            )
            .scalars()
            .all()
        )
        return [_to_charge(row) for row in rows]

    def iter_ledger_for_period(self, *, start: datetime, end: datetime) -> Iterator[PatientCharge]:
        rows = self._session.execute(
            select(PatientChargeRow)
            .where(PatientChargeRow.created_at >= start, PatientChargeRow.created_at < end)
            .order_by(PatientChargeRow.created_at, PatientChargeRow.id)
            .execution_options(yield_per=STREAM_BATCH),
        ).scalars()
        for row in rows:
            yield _to_charge(row)

    def paid_charge_kinds(self, appointment_ids: list[str]) -> dict[str, set[str]]:
        if not appointment_ids:
            return {}
        held = select(PatientChargeRow.appointment_id, PatientChargeRow.kind).where(
            PatientChargeRow.appointment_id.in_(appointment_ids),
            PatientChargeRow.status.in_(MONEY_ARRIVED),
        )
        payment = aliased(PatientChargeRow)
        stamped = (
            select(PatientChargeRow.appointment_id, PatientChargeRow.kind)
            .join(payment, payment.id == PatientChargeRow.settled_by_charge_id)
            .where(
                PatientChargeRow.appointment_id.in_(appointment_ids),
                PatientChargeRow.kind == SESSION_KIND,
                payment.status.in_(MONEY_ARRIVED),
            )
        )
        rows = self._session.execute(union(held, stamped)).all()
        kinds: dict[str, set[str]] = {}
        for appointment_id, kind in rows:
            if appointment_id is not None:
                kinds.setdefault(appointment_id, set()).add(kind)
        return kinds
