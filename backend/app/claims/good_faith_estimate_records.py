# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Good Faith Estimate rows: drafting, editing, issuing and voiding, and the deadline sweep.

Every function runs on the caller's tenant session and commits nothing. Self-pay means
``patients.pays_without_insurance`` is true; nothing is inferred from coverage on file.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime  # noqa: TC003 — dataclass fields read at runtime
from typing import TYPE_CHECKING

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from ..db.good_faith_estimate_models import GoodFaithEstimateRow
from ..db.models import AppointmentRow, PatientRow
from ..repositories.postgres.appointment import _row_to_appointment
from ..repositories.postgres.appointment_type import PostgresAppointmentTypeRepository
from ..scheduling_engine.services.business_days import local_date
from ..scheduling_engine.services.rate_resolver import resolve_rate_cents
from ..services.token_encryption import encrypt_tokens
from .good_faith_estimate import (
    BOOKED_STATUSES,
    EstimateLine,
    Quote,
    covers,
    due_by_at_scheduling,
    lines_total,
    quote,
    twelve_months_from,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from datetime import tzinfo

    from sqlalchemy.orm import Session

    from ..scheduling_engine.models.appointment import Appointment

#: Estimates that stand: a draft being prepared, or one the client has.
LIVE_STATUSES = ("draft", "issued")


class EstimateNotEditableError(Exception):
    """Only a draft can be edited, issued or (with an issued one) voided."""


class EstimateIncompleteError(Exception):
    """The estimate cannot be issued; ``missing`` names what it lacks."""

    def __init__(self, missing: list[str]) -> None:
        super().__init__("The estimate is missing required information.")
        self.missing = missing


def lines_of(row: GoodFaithEstimateRow) -> list[EstimateLine]:
    return [EstimateLine.from_json(item) for item in row.line_items]


def list_for_patient(session: Session, patient_id: str) -> list[GoodFaithEstimateRow]:
    return list(
        session.execute(
            select(GoodFaithEstimateRow)
            .where(GoodFaithEstimateRow.patient_id == patient_id)
            .order_by(GoodFaithEstimateRow.created_at.desc())
        ).scalars()
    )


def get_for_patient(
    session: Session, patient_id: str, estimate_id: str
) -> GoodFaithEstimateRow | None:
    row = session.get(GoodFaithEstimateRow, estimate_id)
    return row if row is not None and row.patient_id == patient_id else None


def list_drafts(session: Session) -> list[GoodFaithEstimateRow]:
    """Every draft the session can see on a client not deleted, soonest due first."""
    return list(
        session.execute(
            select(GoodFaithEstimateRow)
            .join(PatientRow, PatientRow.id == GoodFaithEstimateRow.patient_id)
            .where(GoodFaithEstimateRow.status == "draft", PatientRow.deleted_at.is_(None))
            .order_by(GoodFaithEstimateRow.due_by.asc().nulls_last())
        ).scalars()
    )


@dataclass(frozen=True)
class DraftFields:
    """What a new draft starts with."""

    patient_id: str
    trigger: str
    period_start: date
    period_end: date
    lines: list[EstimateLine]
    due_by: date | None = None
    scheduled_at: datetime | None = None
    requested_at: datetime | None = None
    appointment_id: str | None = None
    appointment_type_id: str | None = None
    draft_key: str | None = None
    created_by: str | None = None


def create_draft(session: Session, fields: DraftFields, now: datetime) -> str | None:
    """Insert a draft; returns its id, or ``None`` when ``draft_key`` already exists."""
    estimate_id = str(uuid.uuid4())
    stmt = (
        insert(GoodFaithEstimateRow)
        .values(
            id=estimate_id,
            patient_id=fields.patient_id,
            status="draft",
            trigger=fields.trigger,
            appointment_id=fields.appointment_id,
            appointment_type_id=fields.appointment_type_id,
            draft_key=fields.draft_key,
            scheduled_at=fields.scheduled_at,
            requested_at=fields.requested_at,
            due_by=fields.due_by,
            period_start=fields.period_start,
            period_end=fields.period_end,
            line_items=[line.as_json() for line in fields.lines],
            diagnosis_codes=[],
            created_by=fields.created_by,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_nothing(
            index_elements=["draft_key"], index_where=GoodFaithEstimateRow.draft_key.isnot(None)
        )
        .returning(GoodFaithEstimateRow.id)
    )
    return session.execute(stmt).scalar_one_or_none()


def update_draft(  # noqa: PLR0913 — every editable field, keyword-only
    row: GoodFaithEstimateRow,
    *,
    lines: list[EstimateLine] | None,
    diagnosis_codes: list[str] | None,
    period_start: date | None,
    period_end: date | None,
    now: datetime,
) -> None:
    if row.status != "draft":
        raise EstimateNotEditableError(row.id)
    if lines is not None:
        row.line_items = [line.as_json() for line in lines]
    if diagnosis_codes is not None:
        row.diagnosis_codes = list(diagnosis_codes)
    start = period_start or row.period_start
    end = period_end or row.period_end
    if end < start or end > twelve_months_from(start):
        raise ValueError("A period of care runs at most 12 months.")
    row.period_start, row.period_end = start, end
    row.updated_at = row.edited_at = now


def issue(  # noqa: PLR0913 — the row, who issued it and how, what was printed and where it went
    session: Session,
    row: GoodFaithEstimateRow,
    *,
    provider: dict[str, object],
    tax_id: str | None,
    issued_by: str | None,
    delivered_via: str,
    signature_id: str | None,
    store_pdf: Callable[[GoodFaithEstimateRow], tuple[bytes, str]],
    now: datetime,
) -> bytes:
    """Freeze a draft as issued and store its PDF; earlier issued estimates it overlaps step aside.

    ``store_pdf`` renders the frozen row, stores it and returns the bytes and object key.
    Raises :class:`EstimateIncompleteError` for an unpriced line or missing provider details.
    """
    if row.status != "draft":
        raise EstimateNotEditableError(row.id)
    lines = lines_of(row)
    missing = [f"line_items[{i}].unit_cents" for i, ln in enumerate(lines) if ln.unit_cents is None]
    if not lines:
        missing.append("line_items")
    missing += [f"provider.{k}" for k in ("name", "npi") if not provider.get(k)]
    if not tax_id:
        missing.append("provider.tax_id")
    if missing:
        raise EstimateIncompleteError(missing)
    superseded = list(
        session.execute(
            select(GoodFaithEstimateRow).where(
                GoodFaithEstimateRow.patient_id == row.patient_id,
                GoodFaithEstimateRow.status == "issued",
                GoodFaithEstimateRow.period_start <= row.period_end,
                GoodFaithEstimateRow.period_end >= row.period_start,
            )
        ).scalars()
    )
    if superseded:
        newest = max(superseded, key=lambda r: r.issued_at or r.created_at)
        row.supersedes_id = newest.id
        session.execute(
            update(GoodFaithEstimateRow)
            .where(GoodFaithEstimateRow.id.in_([r.id for r in superseded]))
            .values(status="superseded", updated_at=now)
        )
    row.provider = dict(provider)
    row.tax_id_encrypted = encrypt_tokens({"tax_id": tax_id}) if tax_id else None
    row.total_cents = lines_total(lines)
    row.status = "issued"
    row.issued_at = now
    row.issued_by = issued_by
    row.delivered_via = delivered_via
    row.signature_id = signature_id
    row.updated_at = now
    session.flush()
    pdf, key = store_pdf(row)
    row.pdf_key = key
    return pdf


def void(row: GoodFaithEstimateRow, now: datetime) -> None:
    if row.status not in LIVE_STATUSES:
        raise EstimateNotEditableError(row.id)
    row.status = "void"
    row.updated_at = now


# ---------------------------------------------------------------------------
# The deadline sweep
# ---------------------------------------------------------------------------


def self_pay_patient_ids(session: Session) -> list[str]:
    return list(
        session.execute(
            select(PatientRow.id).where(
                PatientRow.pays_without_insurance.is_(True), PatientRow.deleted_at.is_(None)
            )
        ).scalars()
    )


def _booked_by_series(session: Session, patient_ids: Iterable[str], now: datetime) -> dict:
    rows = session.execute(
        select(AppointmentRow)
        .where(
            AppointmentRow.patient_id.in_(list(patient_ids)),
            AppointmentRow.status.in_(sorted(BOOKED_STATUSES)),
            AppointmentRow.start_at >= now,
        )
        .order_by(AppointmentRow.start_at)
    ).scalars()
    series: dict[str, list[Appointment]] = {}
    for row in rows:
        appointment = _row_to_appointment(row)
        series.setdefault(appointment.recurring_appointment_id or appointment.id, []).append(
            appointment
        )
    return series


def _live_estimates(session: Session, patient_id: str) -> list[GoodFaithEstimateRow]:
    return list(
        session.execute(
            select(GoodFaithEstimateRow).where(
                GoodFaithEstimateRow.patient_id == patient_id,
                GoodFaithEstimateRow.status.in_(LIVE_STATUSES),
            )
        ).scalars()
    )


def _held_by(rows: Iterable[GoodFaithEstimateRow], quoted: Quote) -> list[GoodFaithEstimateRow]:
    return [
        row
        for row in rows
        if covers(lines_of(row), row.period_start, row.period_end, quoted.period_start, quoted.line)
    ]


def _carried(live: list[GoodFaithEstimateRow], quoted: Quote, others: list[Quote]) -> list[Quote]:
    """The client's other bookings an issued estimate holds that issuing ``quoted`` supersedes.

    ``issue`` supersedes every issued estimate overlapping the new period, so the new draft
    quotes what they held again, from today's calendar and fees.
    """
    return [
        other
        for other in others
        if any(
            row.status == "issued"
            and row.period_start <= quoted.period_end
            and row.period_end >= quoted.period_start
            for row in _held_by(live, other)
        )
    ]


def quote_booking(
    types: PostgresAppointmentTypeRepository,
    booked: list[Appointment],
    rate_cents: int | None,
    tz: tzinfo,
) -> Quote | None:
    first = booked[0]
    kind = (
        types.get(first.appointment_type_id, first.user_id) if first.appointment_type_id else None
    )
    return quote(booked, kind, resolve_rate_cents(rate_cents, kind), tz)


def upcoming_bookings(session: Session, patient_id: str, now: datetime) -> list[list[Appointment]]:
    """The client's bookings and series still to happen, soonest first, from every calendar."""
    return list(_booked_by_series(session, [patient_id], now).values())


def next_booking(session: Session, patient_id: str, now: datetime) -> list[Appointment] | None:
    """The client's soonest booking or series still to happen, from any clinician's calendar."""
    return next(iter(upcoming_bookings(session, patient_id, now)), None)


def readable_here(types: PostgresAppointmentTypeRepository, booked: list[Appointment]) -> bool:
    """Whether this session can read the series' type, so its code and fee are real.

    Types are each clinician's own under row security; another clinician's reads as missing.
    """
    first = booked[0]
    return first.appointment_type_id is None or (
        types.get(first.appointment_type_id, first.user_id) is not None
    )


def next_booking_quote(
    session: Session, patient_id: str, rate_cents: int | None, now: datetime, tz: tzinfo
) -> Quote | None:
    """The quote for the client's soonest booking or series."""
    booked = next_booking(session, patient_id, now)
    if booked is None:
        return None
    return quote_booking(PostgresAppointmentTypeRepository(session), booked, rate_cents, tz)


def draft_due_estimates(
    session: Session, *, now: datetime, tz_for: Callable[[str], tzinfo]
) -> list[str]:
    """Draft an estimate for each self-pay booking that has none and is due; returns new ids.

    A priced booking is drafted from the start of its due-by day (the packet had until then);
    an unpriced one at once, so the clinician can set the fee. Bookings fewer than 3 business
    days out are not drafted. Running twice drafts nothing new (``draft_key``). A draft also
    quotes the client's other bookings that the estimates it will supersede hold.
    """
    patient_ids = self_pay_patient_ids(session)
    if not patient_ids:
        return []
    types = PostgresAppointmentTypeRepository(session)
    rates: dict[str, int | None] = {
        row.id: row.rate_cents
        for row in session.execute(
            select(PatientRow.id, PatientRow.rate_cents).where(PatientRow.id.in_(patient_ids))
        )
    }
    by_patient: dict[str, list[tuple[Appointment, Quote]]] = {}
    for booked in _booked_by_series(session, patient_ids, now).values():
        first = booked[0]
        if not readable_here(types, booked):
            continue  # the clinician who owns the type drafts it in their own run
        quoted = quote_booking(types, booked, rates[first.patient_id], tz_for(first.user_id))
        if quoted is not None:
            by_patient.setdefault(first.patient_id, []).append((first, quoted))
    created: list[str] = []
    for patient_id, quotes in by_patient.items():
        for first, quoted in quotes:
            tz = tz_for(first.user_id)
            scheduled_at = first.created_at or now
            due_by = due_by_at_scheduling(local_date(scheduled_at, tz), quoted.period_start)
            if due_by is None or (quoted.priced and local_date(now, tz) < due_by):
                continue
            live = _live_estimates(session, patient_id)
            if _held_by(live, quoted):
                continue
            carried = _carried(live, quoted, [q for _, q in quotes if q is not quoted])
            start = min(q.period_start for q in [quoted, *carried])
            end = min(max(q.period_end for q in [quoted, *carried]), twelve_months_from(start))
            estimate_id = create_draft(
                session,
                DraftFields(
                    patient_id=patient_id,
                    trigger="scheduled",
                    period_start=start,
                    period_end=end,
                    lines=[quoted.line, *(q.line for q in carried)],
                    due_by=due_by,
                    scheduled_at=scheduled_at,
                    appointment_id=quoted.appointment_id,
                    appointment_type_id=quoted.appointment_type_id,
                    draft_key=(
                        f"scheduled:{quoted.series_id}:{quoted.line.service_code}:"
                        f"{quoted.line.unit_cents}"
                    ),
                ),
                now,
            )
            if estimate_id is not None:
                created.append(estimate_id)
    return created
