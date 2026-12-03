# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The estimate's quote, its timing rule and its PDF."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pymupdf
import pytest
from app.claims.good_faith_estimate import (
    EstimateDocument,
    EstimateLine,
    covers,
    due_by_at_scheduling,
    due_by_on_request,
    quote,
    render_estimate_pdf,
    twelve_months_from,
)
from app.claims.superbill import ProviderBlock
from app.models.claims import PersonSnapshot
from app.scheduling_engine.models.appointment import Appointment
from app.scheduling_engine.models.appointment_type import AppointmentType

_TZ = ZoneInfo("America/New_York")
_TYPE = AppointmentType(
    id="type-1", user_id="u", name="Therapy", default_fee_cents=15000, cpt="90837"
)


def _appointment(start: datetime, **overrides: Any) -> Appointment:
    fields: dict[str, Any] = {
        "id": f"appt-{start.isoformat()}",
        "user_id": "u",
        "patient_id": "p",
        "title": "Session",
        "start_at": start,
        "end_at": start + timedelta(minutes=53),
        "duration_minutes": 53,
        "status": "confirmed",
        "session_type": "Therapy",
        "appointment_type_id": "type-1",
    } | overrides
    return Appointment(**fields)


def _weekly(first: datetime, count: int = 26) -> list[Appointment]:
    return [
        _appointment(
            first + timedelta(weeks=i),
            recurring_appointment_id="series-1",
            recurrence_rule="FREQ=WEEKLY",
            recurrence_index=i,
        )
        for i in range(count)
    ]


@pytest.mark.parametrize(
    ("scheduled", "service", "due"),
    [
        # 5 business days ahead: one business day to deliver.
        (date(2026, 12, 7), date(2026, 12, 14), date(2026, 12, 8)),
        # 12 business days ahead: three.
        (date(2026, 12, 7), date(2026, 12, 23), date(2026, 12, 10)),
        # 2 business days ahead: none owed at scheduling.
        (date(2026, 12, 7), date(2026, 12, 9), None),
        # Exactly 3 and exactly 10 business days are inside the windows.
        (date(2026, 12, 7), date(2026, 12, 10), date(2026, 12, 8)),
        (date(2026, 12, 7), date(2026, 12, 21), date(2026, 12, 10)),
        (date(2026, 12, 7), date(2026, 12, 18), date(2026, 12, 8)),
    ],
)
def test_due_by_at_scheduling(scheduled: date, service: date, due: date | None) -> None:
    assert due_by_at_scheduling(scheduled, service) == due


def test_due_by_on_request_is_three_business_days() -> None:
    assert due_by_on_request(date(2026, 12, 3)) == date(2026, 12, 8)


def test_weekly_series_quotes_twelve_months_at_the_type_fee() -> None:
    first = datetime(2027, 1, 5, 19, 0, tzinfo=UTC)  # 2pm New York
    quoted = quote(_weekly(first), _TYPE, 15000, _TZ)
    assert quoted is not None
    assert quoted.period_start == date(2027, 1, 5)
    assert quoted.period_end == date(2028, 1, 4)
    # Projected from the rule, not the 26 occurrences on the calendar.
    assert quoted.line.quantity == 53
    assert quoted.line.unit_cents == 15000
    assert quoted.line.total_cents == 53 * 15000
    assert quoted.line.service_code == "90837"
    assert quoted.series_id == "series-1"


def test_biweekly_and_single_appointments() -> None:
    first = datetime(2027, 1, 5, 19, 0, tzinfo=UTC)
    biweekly = [
        a.__class__(**{**a.__dict__, "recurrence_rule": "FREQ=WEEKLY;INTERVAL=2"})
        for a in _weekly(first, 3)
    ]
    quoted = quote(biweekly, _TYPE, 15000, _TZ)
    assert quoted is not None
    assert quoted.line.quantity == 27
    single = quote([_appointment(first)], _TYPE, 15000, _TZ)
    assert single is not None
    assert (single.period_start, single.period_end, single.line.quantity) == (
        date(2027, 1, 5),
        date(2027, 1, 5),
        1,
    )


def test_nothing_booked_and_no_fee() -> None:
    first = datetime(2027, 1, 5, 19, 0, tzinfo=UTC)
    assert quote([], _TYPE, 15000, _TZ) is None
    assert quote([_appointment(first, status="cancelled")], _TYPE, 15000, _TZ) is None
    unpriced = quote([_appointment(first)], _TYPE, None, _TZ)
    assert unpriced is not None
    assert not unpriced.priced
    assert unpriced.line.total_cents is None


def test_twelve_months_from_a_leap_day() -> None:
    assert twelve_months_from(date(2028, 2, 29)) == date(2029, 2, 27)
    assert twelve_months_from(date(2027, 3, 1)) == date(2028, 2, 29)


def test_covers_needs_same_code_and_fee_inside_the_period() -> None:
    held = [EstimateLine("Therapy", "90837", 15000, 52)]
    same = EstimateLine("Therapy", "90837", 15000, 1)
    start, end = date(2027, 1, 5), date(2028, 1, 4)
    assert covers(held, start, end, date(2027, 6, 1), same)
    assert not covers(held, start, end, date(2028, 1, 5), same)
    assert not covers(held, start, end, date(2027, 6, 1), EstimateLine("x", "90837", 16000, 1))
    assert not covers(held, start, end, date(2027, 6, 1), EstimateLine("x", "90834", 15000, 1))


_PROVIDER = ProviderBlock(
    practice_name="Riverbend Counseling LLC",
    tax_id="84-4459714",
    tax_id_type="ein",
    practice_npi="1999999984",
    address_line1="1 Test St",
    address_line2=None,
    city="Atlanta",
    state="GA",
    postal_code="30301",
    phone="4045550100",
    clinician_name="Sam Rivera",
    clinician_npi="1999999984",
    taxonomy_code=None,
    license_number=None,
    license_state=None,
)


def _text(diagnosis: tuple[str, ...] = ()) -> str:
    pdf = render_estimate_pdf(
        EstimateDocument(
            provider=_PROVIDER,
            patient=PersonSnapshot(
                first_name="Avery", last_name="Lane", date_of_birth=date(1990, 4, 2)
            ),
            lines=(EstimateLine("Psychotherapy, 60 minutes", "90837", 15000, 52),),
            diagnosis_codes=diagnosis,
            period_start=date(2027, 1, 5),
            period_end=date(2028, 1, 4),
            issued_on=date(2026, 12, 8),
        )
    )
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        return " ".join(" ".join(page.get_text().split()) for page in doc)


def test_pdf_carries_every_cms_element() -> None:
    text = _text()
    for element in (
        "Avery Lane",
        "04/02/1990",
        "Riverbend Counseling LLC",
        "1999999984",
        "84-4459714",
        "1 Test St, Atlanta GA 30301",
        "90837",
        "$7,800.00",  # 52 x $150
        "Total estimated cost: $7,800.00",
        "Issued 12/08/2026",
        "01/05/2027 to 01/04/2028",
        "$400 or more",
        "dispute resolution process",
        "is not a contract",
        "Keep a copy of this Good Faith Estimate",
        "1-800-985-3059",
    ):
        assert element in text, element
    assert "Diagnosis" not in text


def test_pdf_prints_diagnosis_only_when_added() -> None:
    text = _text(("F41.1",))
    assert "Diagnosis" in text
    assert "F41.1" in text
