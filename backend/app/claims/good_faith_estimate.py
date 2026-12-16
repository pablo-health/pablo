# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The Good Faith Estimate a self-pay client is owed: what it says, when it is due, the PDF.

Pure. The quote is copied from the client's booked appointment and the practice's own
fee (:func:`~app.scheduling_engine.services.rate_resolver.resolve_rate_cents`); nothing is
inferred and no model is consulted. The PDF follows the CMS sample form's sections and
prints its disclaimers in CMS's words.
"""

from __future__ import annotations

import io
import re
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING

from dateutil.relativedelta import relativedelta
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from ..scheduling_engine.models.appointment import RecurrenceFrequency
from ..scheduling_engine.services.business_days import (
    add_business_days,
    business_days_between,
    local_date,
)
from ..scheduling_engine.services.recurrence import RecurrenceGenerator
from .service_codes import describe_service_code
from .superbill import ProviderBlock, money, pairs_table, patient_rows, provider_rows, us_date

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import tzinfo

    from ..models.claims import PersonSnapshot
    from ..scheduling_engine.models.appointment import Appointment
    from ..scheduling_engine.models.appointment_type import AppointmentType

#: Appointment statuses that are a booking still to happen.
BOOKED_STATUSES: frozenset[str] = frozenset({"pending", "confirmed"})

#: CMS's own disclaimer text (Good Faith Estimate template, cms.gov), kept word for word.
DISCLAIMERS: tuple[str, ...] = (
    "This Good Faith Estimate shows the costs of items and services that are reasonably "
    "expected for your health care needs for an item or service. The estimate is based on "
    "information known at the time the estimate was created.",
    "The Good Faith Estimate does not include any unknown or unexpected costs that may arise "
    "during treatment. You could be charged more if complications or special circumstances "
    "occur. If this happens, and your bill is $400 or more for any provider or facility than "
    "your Good Faith Estimate for that provider or facility, federal law allows you to dispute "
    "the bill.",
    "The Good Faith Estimate is not a contract and does not require the uninsured (or self-pay) "
    "individual to obtain the items or services from any of the providers or facilities "
    "identified in the Good Faith Estimate.",
    "If you are billed for more than this Good Faith Estimate, you may have the right to "
    "dispute the bill.",
    "You may contact the health care provider or facility listed to let them know the billed "
    "charges are higher than the Good Faith Estimate. You can ask them to update the bill to "
    "match the Good Faith Estimate, ask to negotiate the bill, or ask if there is financial "
    "assistance available.",
    "You may also start a dispute resolution process with the U.S. Department of Health and "
    "Human Services (HHS). If you choose to use the dispute resolution process, you must start "
    "the dispute process within 120 calendar days (about 4 months) of the date on the original "
    "bill.",
    "If you dispute your bill, the provider or facility cannot move the bill for the disputed "
    "item or service into collection or threaten to do so, or if the bill has already moved "
    "into collection, the provider or facility has to cease collection efforts. The provider or "
    "facility must also suspend the accrual of any late fees on unpaid bill amounts until after "
    "the dispute resolution process has concluded. The provider or facility cannot take or "
    "threaten to take any retributive action against you for disputing your bill.",
    "There is a $25 fee to use the dispute process. If the Selected Dispute Resolution (SDR) "
    "entity reviewing your dispute agrees with you, you will have to pay the price on this Good "
    "Faith Estimate, reduced by the $25 fee. If the SDR entity disagrees with you and agrees "
    "with the health care provider or facility, you will have to pay the higher amount.",
    "To learn more and get a form to start the process, go to www.cms.gov/nosurprises/consumers "
    "or call 1-800-985-3059.",
    "For questions or more information about your right to a Good Faith Estimate or the dispute "
    "process, visit www.cms.gov/nosurprises/consumers, email FederalPPDRQuestions@cms.hhs.gov, "
    "or call 1-800-985-3059.",
    "Keep a copy of this Good Faith Estimate in a safe place or take pictures of it. You may "
    "need it if you are billed a higher amount.",
)


@dataclass(frozen=True)
class EstimateLine:
    """One service on the estimate. ``unit_cents`` is ``None`` when the practice has no fee."""

    description: str
    service_code: str | None
    unit_cents: int | None
    quantity: int

    @property
    def total_cents(self) -> int | None:
        return None if self.unit_cents is None else self.unit_cents * self.quantity

    def as_json(self) -> dict[str, object]:
        return {
            "description": self.description,
            "service_code": self.service_code,
            "unit_cents": self.unit_cents,
            "quantity": self.quantity,
            "total_cents": self.total_cents,
        }

    @classmethod
    def from_json(cls, data: dict[str, object]) -> EstimateLine:
        unit = data.get("unit_cents")
        code = data.get("service_code")
        quantity = data.get("quantity")
        return cls(
            description=str(data.get("description") or ""),
            service_code=str(code) if code else None,
            unit_cents=int(unit) if isinstance(unit, int) else None,
            quantity=quantity if isinstance(quantity, int) and quantity > 0 else 1,
        )


@dataclass(frozen=True)
class Quote:
    """What the estimate for one booking or series says, before it is stored."""

    appointment_id: str
    series_id: str
    appointment_type_id: str | None
    period_start: date
    period_end: date
    line: EstimateLine

    @property
    def priced(self) -> bool:
        return self.line.unit_cents is not None


def lines_total(lines: Iterable[EstimateLine]) -> int:
    return sum(line.total_cents or 0 for line in lines)


def provider_snapshot(block: ProviderBlock) -> dict[str, object]:
    """The provider as stored on the estimate: everything but the TIN, plus a name and NPI."""
    snapshot: dict[str, object] = {k: v for k, v in asdict(block).items() if k != "tax_id"}
    snapshot["name"] = block.practice_name or block.clinician_name
    snapshot["npi"] = block.practice_npi or block.clinician_npi
    return snapshot


#: The dispute line is $400 over; the warning comes at $300 so there is time to re-issue.
OVER_BY_CENTS = 30_000


def over_by_300(billed_cents: int, total_cents: int | None) -> bool:
    return total_cents is not None and billed_cents >= total_cents + OVER_BY_CENTS


def twelve_months_from(start: date) -> date:
    """The last day of a period of care that starts on ``start`` and runs 12 months."""
    return start + relativedelta(months=12) - timedelta(days=1)


def due_by_at_scheduling(scheduled_on: date, service_on: date) -> date | None:
    """When the estimate is owed for a booking made on ``scheduled_on``; ``None`` if not yet."""
    ahead = business_days_between(scheduled_on, service_on)
    if ahead >= 10:  # noqa: PLR2004 — 45 CFR 149.610(b)(1)(vi)(B)
        return add_business_days(scheduled_on, 3)
    if ahead >= 3:  # noqa: PLR2004 — 45 CFR 149.610(b)(1)(vi)(A)
        return add_business_days(scheduled_on, 1)
    return None


def due_by_on_request(requested_on: date) -> date:
    return add_business_days(requested_on, 3)


def _frequency(rule: str | None) -> RecurrenceFrequency | None:
    parts = dict(p.split("=", 1) for p in (rule or "").upper().split(";") if "=" in p)
    interval = parts.get("INTERVAL", "1")
    if parts.get("FREQ") == "WEEKLY" and interval in ("1", "2"):
        return RecurrenceFrequency.WEEKLY if interval == "1" else RecurrenceFrequency.BIWEEKLY
    if parts.get("FREQ") == "MONTHLY" and interval == "1":
        return RecurrenceFrequency.MONTHLY
    return None


def quote(
    booked: list[Appointment],
    appointment_type: AppointmentType | None,
    rate_cents: int | None,
    tz: tzinfo,
) -> Quote | None:
    """The estimate for one booking or series, from its next occurrence; ``None`` if none is booked.

    ``booked`` is the series' occurrences (or the single appointment) still to happen. A series
    whose rule is weekly, biweekly or monthly is projected over 12 months; any other rule counts
    the occurrences on the calendar inside that period.
    """
    upcoming = sorted((a for a in booked if a.status in BOOKED_STATUSES), key=lambda a: a.start_at)
    if not upcoming:
        return None
    first = upcoming[0]
    start = local_date(first.start_at, tz)
    frequency = _frequency(first.recurrence_rule) if first.recurring_appointment_id else None
    if first.recurring_appointment_id is None:
        end, quantity = start, 1
    else:
        end = twelve_months_from(start)
        if frequency is not None:
            quantity = len(
                RecurrenceGenerator.generate(first.start_at, frequency, str(tz), end_date=end)
            )
        else:
            quantity = sum(1 for a in upcoming if local_date(a.start_at, tz) <= end)
    code = first.service_code or (appointment_type.cpt if appointment_type else None)
    name = appointment_type.name if appointment_type else first.session_type
    description = (describe_service_code(code) if code else None) or name or "Session"
    return Quote(
        appointment_id=first.id,
        series_id=first.recurring_appointment_id or first.id,
        appointment_type_id=first.appointment_type_id,
        period_start=start,
        period_end=end,
        line=EstimateLine(
            description=description, service_code=code, unit_cents=rate_cents, quantity=quantity
        ),
    )


def covers(lines: list[EstimateLine], start: date, end: date, on: date, line: EstimateLine) -> bool:
    """Whether an estimate over ``start``..``end`` already holds ``line`` for a visit on ``on``."""
    return start <= on <= end and any(
        existing.service_code == line.service_code and existing.unit_cents == line.unit_cents
        for existing in lines
    )


_ICD10 = re.compile(r"^[A-Z][0-9][0-9A-Z](\.[0-9A-Z]{1,4})?$")


def valid_diagnosis_code(code: str) -> bool:
    return bool(_ICD10.match(code))


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EstimateDocument:
    """Everything printed, in the order it is printed."""

    provider: ProviderBlock
    patient: PersonSnapshot
    lines: tuple[EstimateLine, ...]
    diagnosis_codes: tuple[str, ...]
    period_start: date
    period_end: date
    issued_on: date

    @property
    def total_cents(self) -> int:
        return lines_total(self.lines)


def render_estimate_pdf(document: EstimateDocument) -> bytes:
    """The estimate as PDF bytes. Same document in, same bytes out."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=0.8 * inch,
        rightMargin=0.8 * inch,
        topMargin=0.8 * inch,
        bottomMargin=0.8 * inch,
        title="Good Faith Estimate",
        author=document.provider.practice_name or "",
        invariant=1,
        pageCompression=0,
    )
    doc.build(_story(document))
    return buffer.getvalue()


def _story(document: EstimateDocument) -> list:
    styles = getSampleStyleSheet()
    title = ParagraphStyle("gfe-title", parent=styles["Title"], alignment=0)
    heading = ParagraphStyle("gfe-heading", parent=styles["Heading4"], spaceBefore=10)
    body = ParagraphStyle("gfe-body", parent=styles["BodyText"], fontSize=9, leading=11)
    if document.period_start == document.period_end:
        when = f"Date of service: {us_date(document.period_start)}"
    else:
        when = f"Period of care: {us_date(document.period_start)} to {us_date(document.period_end)}"
    location = ", ".join(
        p
        for p in (
            document.provider.address_line1,
            document.provider.address_line2,
            " ".join(
                q
                for q in (
                    document.provider.city,
                    document.provider.state,
                    document.provider.postal_code,
                )
                if q
            ),
        )
        if p
    )
    return [
        Paragraph("Good Faith Estimate", title),
        Paragraph(f"Issued {us_date(document.issued_on)}. {when}.", body),
        Paragraph("Patient", heading),
        pairs_table(patient_rows(document.patient)),
        Paragraph("Provider", heading),
        pairs_table(provider_rows(document.provider)),
        Paragraph("Services and items", heading),
        _lines_table(document, location, body),
        Spacer(1, 6),
        Paragraph(f"Total estimated cost: {money(document.total_cents)}", body),
        Paragraph("Disclaimer", heading),
        *(Paragraph(text, body) for text in DISCLAIMERS),
    ]


def _lines_table(document: EstimateDocument, location: str, cell: ParagraphStyle) -> Table:
    dx = bool(document.diagnosis_codes)
    header: list[object] = [
        "Service",
        "Location",
        *(["Diagnosis"] if dx else []),
        "Code",
        "Qty",
        "Expected cost",
    ]
    rows: list[list[object]] = [header]
    for line in document.lines:
        rows.append(
            [
                Paragraph(line.description, cell),
                Paragraph(location, cell),
                *([", ".join(document.diagnosis_codes)] if dx else []),
                line.service_code or "",
                str(line.quantity),
                money(line.total_cents or 0),
            ]
        )
    widths = [1.9, 1.9, *([0.9] if dx else []), 0.7, 0.4, 1.0]
    table = Table(rows, colWidths=[w * inch for w in widths], hAlign="LEFT", repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 9),
                ("FONT", (0, 1), (-1, -1), "Helvetica", 9),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ALIGN", (-1, 0), (-1, -1), "RIGHT"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    return table
