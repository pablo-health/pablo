# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Keeping an issued Good Faith Estimate current: re-issue drafts and what has been billed.

A re-issue is always a draft the clinician reviews, and a client has at most one pending.
It opens when the client's schedule or fee moves away from what an issued estimate was last
checked against (``schedule_basis``), when its period ends within 30 days with visits booked
after it, or when the client asks. Every function runs on the caller's session and commits
nothing.
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, NamedTuple

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from ..db.good_faith_estimate_models import GoodFaithEstimateRow
from ..db.models import AppointmentRow, PatientRow
from ..payments.balance import patient_balance
from ..repositories.postgres.appointment_type import PostgresAppointmentTypeRepository
from ..repositories.postgres.patient_payment import PostgresPatientPaymentRepository
from ..scheduling_engine.services.business_days import add_business_days, local_date
from .good_faith_estimate import Quote, twelve_months_from
from .good_faith_estimate_records import _booked_by_series, quote_booking, readable_here

if TYPE_CHECKING:
    from datetime import tzinfo

    from sqlalchemy.orm import Session

    from ..models.payments import PatientCharge
    from ..scheduling_engine.models.appointment import Appointment

#: An issued estimate whose period ends this close, with visits after it, is renewed.
RENEWAL_WINDOW = timedelta(days=30)

#: A change, or a client's request, is answered within this many business days.
REISSUE_BUSINESS_DAYS = 3


class _Series(NamedTuple):
    key: str  # clinician and type: a series re-booked under them is still the same service
    quote: Quote
    rule: str | None
    until: datetime  # its last booked visit


def _key(user_id: str, type_id: str | None) -> str:
    return f"{user_id}/{type_id or ''}"


def _readable(types: PostgresAppointmentTypeRepository, key: str) -> bool:
    user_id, type_id = key.split("/", 1)
    return not type_id or types.get(type_id, user_id) is not None


def _usual(booked: list[Appointment]) -> list[Appointment]:
    """The series' visits of the type most carry, so one visit changed is not the series."""
    counts = Counter(a.appointment_type_id for a in booked)
    usual = max(reversed(list(counts)), key=counts.__getitem__)  # a tie goes to the later type
    return [a for a in booked if a.appointment_type_id == usual]


def _series(
    session: Session, patient_id: str, now: datetime, tz: tzinfo
) -> tuple[list[_Series], bool]:
    """Each booked series this session can price, and whether it could price them all.

    Another clinician's type reads as missing here (:func:`readable_here`); that clinician's
    own run sees their series.
    """
    patient = session.get(PatientRow, patient_id)
    rate_cents = patient.rate_cents if patient is not None else None
    types = PostgresAppointmentTypeRepository(session)
    found, every = [], True
    for booked in _booked_by_series(session, [patient_id], now).values():
        usual = _usual(booked)
        if not readable_here(types, usual):
            every = False
            continue
        quoted = quote_booking(types, usual, rate_cents, tz)
        if quoted is not None:
            key = _key(usual[0].user_id, usual[0].appointment_type_id)
            found.append(_Series(key, quoted, usual[0].recurrence_rule, usual[-1].start_at))
    return found, every


def _basis(series: list[_Series], through: date) -> dict[str, dict]:
    """Per clinician and type, the code, fee and repeat rule of the series that runs latest.

    The latest one is what the client goes on with; a visit left from a series ended early
    is not.
    """
    latest: dict[str, _Series] = {}
    for s in sorted(series, key=lambda s: (s.rule is not None, s.until)):
        if s.quote.period_start <= through:
            latest[s.key] = s
    return {
        k: {"code": s.quote.line.service_code, "cents": s.quote.line.unit_cents, "rule": s.rule}
        for k, s in latest.items()
    }


def _reason(old: dict[str, dict], new: dict[str, dict]) -> str | None:
    """Why the services booked no longer match what an estimate holds; ``None`` if they do.

    Each booked service is matched to the one held for the same clinician and type, else to
    one with the same code; with no match it is a new service. One that ended is no change.
    Nothing held here yet (issued in a session that could price none of it) is a first sight.
    """
    if not old:
        return None
    reasons = set()
    for key, now in new.items():
        was = old.get(key) or next((v for v in old.values() if v["code"] == now["code"]), None)
        if was is None or was["code"] != now["code"]:
            reasons.add("services_changed")
        elif was["rule"] != now["rule"]:
            reasons.add("frequency_changed")
        elif was["cents"] != now["cents"]:
            reasons.add("fee_changed")
    return next((r for r in _PRECEDENCE if r in reasons), None)


#: When several move at once, the re-issue names the first.
_PRECEDENCE = ("services_changed", "frequency_changed", "fee_changed")


def prefill(series: list[_Series], today: date) -> dict[str, object]:
    """A re-issue's period, lines and soonest booking: from today, every series at today's fee."""
    if not series:
        return {"period_start": today, "period_end": today, "line_items": []}
    quotes = sorted((s.quote for s in series), key=lambda q: q.period_start)
    return {
        "period_start": today,
        "period_end": max(min(max(q.period_end for q in quotes), twelve_months_from(today)), today),
        "line_items": [q.line.as_json() for q in quotes],
        "appointment_id": quotes[0].appointment_id,
        "appointment_type_id": quotes[0].appointment_type_id,
    }


def open_reissue(  # noqa: PLR0913 — who, why, by when, and what to pre-fill from
    session: Session,
    patient_id: str,
    reason: str,
    due_by: date,
    series: list[_Series],
    now: datetime,
    today: date,
) -> str | None:
    """Open the client's pending re-issue, or point the one already pending at ``reason``.

    A second trigger keeps the sooner due-by date. Returns the new draft's id, else ``None``.
    """
    pending = session.execute(
        select(GoodFaithEstimateRow)
        .where(
            GoodFaithEstimateRow.patient_id == patient_id,
            GoodFaithEstimateRow.trigger == "reissue",
            GoodFaithEstimateRow.status == "draft",
        )
        .with_for_update()
    ).scalar_one_or_none()
    if pending is not None:
        pending.reissue_reason = reason
        pending.due_by = min(pending.due_by, due_by) if pending.due_by else due_by
        pending.updated_at = now
        return None
    return session.execute(
        insert(GoodFaithEstimateRow)
        .values(
            id=str(uuid.uuid4()),
            patient_id=patient_id,
            status="draft",
            trigger="reissue",
            reissue_reason=reason,
            requested_at=now if reason == "client_request" else None,
            due_by=due_by,
            diagnosis_codes=[],
            **prefill(series, today),
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_nothing()
        .returning(GoodFaithEstimateRow.id)
    ).scalar_one_or_none()


def request_reissue(session: Session, patient_id: str, now: datetime, tz: tzinfo) -> str | None:
    """The client asked for a new estimate: due within 3 business days."""
    today = local_date(now, tz)
    series, _ = _series(session, patient_id, now, tz)
    due_by = add_business_days(today, REISSUE_BUSINESS_DAYS)
    return open_reissue(session, patient_id, "client_request", due_by, series, now, today)


def refresh_draft(session: Session, row: GoodFaithEstimateRow, now: datetime, tz: tzinfo) -> None:
    """An unedited re-issue draft follows the client's current schedule and fee.

    Only a session that can price every series refreshes it; another would drop lines.
    """
    if row.trigger != "reissue" or row.status != "draft" or row.edited_at is not None:
        return
    series, every = _series(session, row.patient_id, now, tz)
    if not every:
        return
    fields = prefill(series, local_date(now, tz))
    if any(getattr(row, k) != v for k, v in fields.items()):
        for k, v in fields.items():
            setattr(row, k, v)
        row.updated_at = now


def record_basis(session: Session, row: GoodFaithEstimateRow, now: datetime, tz: tzinfo) -> None:
    """Note what an estimate was issued against, so a later change is seen as one."""
    series, _ = _series(session, row.patient_id, now, tz)
    row.schedule_basis = _basis(series, row.period_end)


def reconcile_patient(session: Session, patient_id: str, now: datetime, tz: tzinfo) -> list[str]:
    """Open the re-issues the client's issued estimates now need; returns new draft ids."""
    issued = list(
        session.execute(
            select(GoodFaithEstimateRow).where(
                GoodFaithEstimateRow.patient_id == patient_id,
                GoodFaithEstimateRow.status == "issued",
                GoodFaithEstimateRow.period_end >= local_date(now, tz),
            )
        ).scalars()
    )
    if not issued:
        return []
    today = local_date(now, tz)
    series, _ = _series(session, patient_id, now, tz)
    types = PostgresAppointmentTypeRepository(session)
    created: list[str | None] = []
    for row in issued:
        basis = _basis(series, row.period_end)
        if row.schedule_basis is not None:
            # Compare only what this session can price; keep the rest for its own clinician.
            mine = {k: v for k, v in row.schedule_basis.items() if _readable(types, k)}
            reason = _reason(mine, basis)
            if reason is not None:
                due_by = add_business_days(today, REISSUE_BUSINESS_DAYS)
                created.append(
                    open_reissue(session, patient_id, reason, due_by, series, now, today)
                )
            basis = {**{k: v for k, v in row.schedule_basis.items() if k not in mine}, **basis}
        row.schedule_basis = basis
        if (
            row.renewal_opened_at is None
            and row.period_end - today <= RENEWAL_WINDOW
            and _booked_after(session, patient_id, row.period_end, now, tz)
        ):
            created.append(
                open_reissue(
                    session, patient_id, "period_ending", row.period_end, series, now, today
                )
            )
            row.renewal_opened_at = now
    return [c for c in created if c is not None]


def reconcile_all(session: Session, *, now: datetime, tz: tzinfo) -> list[str]:
    """:func:`reconcile_patient` for every client with an issued estimate still running."""
    patient_ids = session.execute(
        select(GoodFaithEstimateRow.patient_id)
        .where(
            GoodFaithEstimateRow.status == "issued",
            GoodFaithEstimateRow.period_end >= local_date(now, tz),
        )
        .distinct()
    ).scalars()
    return [new for pid in list(patient_ids) for new in reconcile_patient(session, pid, now, tz)]


def _booked_after(
    session: Session, patient_id: str, after: date, now: datetime, tz: tzinfo
) -> bool:
    return any(
        local_date(a.start_at, tz) > after
        for booked in _booked_by_series(session, [patient_id], now).values()
        for a in booked
    )


# ---------------------------------------------------------------------------
# Billed so far
# ---------------------------------------------------------------------------


def billed_cents(session: Session, row: GoodFaithEstimateRow, tz: tzinfo) -> int:
    """What the client has been billed for services inside the estimate's period.

    A charge is dated by its visit, else by when it was posted. Billed is the ledger's owed
    side (:func:`app.payments.balance.patient_balance`): a payment does not reduce it.
    """
    charges = PostgresPatientPaymentRepository(session).list_charges(row.patient_id)
    visit_ids = {c.appointment_id for c in charges if c.appointment_id}
    starts = dict(
        session.execute(
            select(AppointmentRow.id, AppointmentRow.start_at).where(
                AppointmentRow.id.in_(visit_ids)
            )
        )
        .tuples()
        .all()
    )
    inside = [c for c in charges if row.period_start <= _dated(c, starts, tz) <= row.period_end]
    return patient_balance(inside).owed_cents


def _dated(charge: PatientCharge, visit_starts: dict[str, datetime], tz: tzinfo) -> date:
    visit = visit_starts.get(charge.appointment_id) if charge.appointment_id else None
    return local_date(visit or charge.created_at, tz)
