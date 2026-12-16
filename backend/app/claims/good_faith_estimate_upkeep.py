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
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from ..db.good_faith_estimate_models import GoodFaithEstimateRow
from ..db.models import AppointmentRow, PatientRow
from ..payments.balance import patient_balance
from ..repositories.postgres.appointment_type import PostgresAppointmentTypeRepository
from ..repositories.postgres.patient_payment import PostgresPatientPaymentRepository
from ..scheduling_engine.services.business_days import add_business_days, local_date
from .good_faith_estimate import Quote, twelve_months_from
from .good_faith_estimate_records import _booked_by_series, _quote

if TYPE_CHECKING:
    from datetime import tzinfo

    from sqlalchemy.orm import Session

    from ..models.payments import PatientCharge

#: An issued estimate whose period ends this close, with visits after it, is renewed.
RENEWAL_WINDOW = timedelta(days=30)

#: A change, or a client's request, is answered within this many business days.
REISSUE_BUSINESS_DAYS = 3


def _series(
    session: Session, patient_id: str, now: datetime, tz: tzinfo
) -> list[tuple[Quote, str | None]]:
    """Each booked series' quote (from its next visit, at today's fee) and its recurrence rule."""
    patient = session.get(PatientRow, patient_id)
    rate_cents = patient.rate_cents if patient is not None else None
    types = PostgresAppointmentTypeRepository(session)
    found = []
    for booked in _booked_by_series(session, [patient_id], now).values():
        quoted = _quote(types, booked, rate_cents, tz)
        if quoted is not None:
            found.append((quoted, booked[0].recurrence_rule))
    return found


def _basis(series: list[tuple[Quote, str | None]], through: date) -> dict[str, dict]:
    return {
        quoted.series_id: {
            "type": quoted.appointment_type_id,
            "code": quoted.line.service_code,
            "cents": quoted.line.unit_cents,
            "rule": rule,
        }
        for quoted, rule in series
        if quoted.period_start <= through
    }


def _reason(old: dict[str, dict], new: dict[str, dict]) -> str | None:
    """Why a series an estimate holds no longer matches it; ``None`` when none has moved."""
    moved = [(old[sid], new[sid]) for sid in old.keys() & new.keys() if old[sid] != new[sid]]
    for reason, keys in (
        ("services_changed", ("type", "code")),
        ("frequency_changed", ("rule",)),
        ("fee_changed", ("cents",)),
    ):
        if any(was[k] != now[k] for was, now in moved for k in keys):
            return reason
    return None


def prefill(series: list[tuple[Quote, str | None]], today: date) -> dict[str, object]:
    """A re-issue's period, lines and soonest booking: from today, every series at today's fee."""
    if not series:
        return {"period_start": today, "period_end": today, "line_items": []}
    quotes = sorted((q for q, _ in series), key=lambda q: q.period_start)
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
    series: list[tuple[Quote, str | None]],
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
    series = _series(session, patient_id, now, tz)
    due_by = add_business_days(today, REISSUE_BUSINESS_DAYS)
    return open_reissue(session, patient_id, "client_request", due_by, series, now, today)


def refresh_draft(session: Session, row: GoodFaithEstimateRow, now: datetime, tz: tzinfo) -> None:
    """An unedited re-issue draft follows the client's current schedule and fee."""
    if row.trigger != "reissue" or row.status != "draft" or row.edited_at is not None:
        return
    series = _series(session, row.patient_id, now, tz)
    fields = prefill(series, local_date(now, tz))
    if any(getattr(row, k) != v for k, v in fields.items()):
        for k, v in fields.items():
            setattr(row, k, v)
        row.updated_at = now


def record_basis(session: Session, row: GoodFaithEstimateRow, now: datetime, tz: tzinfo) -> None:
    """Note what an estimate was issued against, so a later change is seen as one."""
    series = _series(session, row.patient_id, now, tz)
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
    series = _series(session, patient_id, now, tz)
    created: list[str | None] = []
    for row in issued:
        basis = _basis(series, row.period_end)
        reason = _reason(row.schedule_basis, basis) if row.schedule_basis is not None else None
        if reason is not None:
            due_by = add_business_days(today, REISSUE_BUSINESS_DAYS)
            created.append(open_reissue(session, patient_id, reason, due_by, series, now, today))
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
