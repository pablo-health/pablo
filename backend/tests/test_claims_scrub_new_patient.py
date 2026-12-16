# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The new-patient warning (``scrub.new_patient_seen_before``) over the real lookback window.

The practice's visits are a list here, filtered by ``prior_visits.lookback_window``
the way the database read filters them; the read itself, under the row
policies, is pinned in ``tests_integration/api/test_superbill_new_patient.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import pytest
from app.claims.prior_visits import lookback_window
from app.claims.scrub import blocking, new_patient_findings, new_patient_seen_before, scrub
from app.claims.service_codes import NEW_PATIENT_CODES
from app.claims.transitions import advance

from tests.claims_fixtures import PATIENT_ID, SERVICE_DATE, TODAY, USER_ID, claim, line

if TYPE_CHECKING:
    from collections.abc import Callable

    from app.models.claims import Claim


_NOW = datetime(2026, 9, 6, 15, 0, tzinfo=UTC)
_TZ = ZoneInfo("America/New_York")
_OTHER_CLINICIAN = "66666666-6666-4666-8666-666666666666"


@dataclass(frozen=True)
class _Visit:
    """A completed visit or a signed note, as the read counts them."""

    at: datetime
    clinician: str = USER_ID
    patient_id: str = PATIENT_ID


def _practice(*visits: _Visit) -> tuple[list[tuple[str, date]], Callable[[str, date], date | None]]:
    """A ``last_seen`` over ``visits``, recording every question it was asked."""
    asked: list[tuple[str, date]] = []

    def last_seen(patient_id: str, service_date: date) -> date | None:
        asked.append((patient_id, service_date))
        since, before = lookback_window(service_date, _TZ)
        days = [
            v.at.astimezone(_TZ).date()
            for v in visits
            if v.patient_id == patient_id and since <= v.at < before
        ]
        return max(days, default=None)

    return asked, last_seen


def _local(day: date, hour: int = 10) -> datetime:
    return datetime.combine(day, time(hour), _TZ)


def _new_patient_claim(cpt: str = "99204", **overrides: Any) -> Claim:
    return claim(lines=[line(cpt=cpt)], **overrides)


def test_a_visit_two_years_eleven_months_earlier_warns_once() -> None:
    _, last_seen = _practice(_Visit(_local(date(2023, 10, 1))))
    findings = new_patient_seen_before(_new_patient_claim(), last_seen)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.severity == "warning"
    assert finding.code == "new_patient_seen_before"
    assert finding.field == "lines[0].cpt"
    assert finding.message == (
        "This client was seen in this practice on 10/01/2023. "
        "If that visit was in the same specialty, a payer may not pay new-patient code 99204."
    )


def test_a_visit_three_years_and_one_day_earlier_does_not_warn() -> None:
    _, last_seen = _practice(_Visit(_local(date(2023, 8, 31))))
    assert new_patient_seen_before(_new_patient_claim(), last_seen) == []


def test_a_visit_three_years_earlier_to_the_day_warns() -> None:
    _, last_seen = _practice(_Visit(_local(date(2023, 9, 1), hour=0)))
    findings = new_patient_seen_before(_new_patient_claim(), last_seen)
    assert [f.code for f in findings] == ["new_patient_seen_before"]


def test_a_visit_with_a_different_clinician_in_the_practice_warns() -> None:
    _, last_seen = _practice(_Visit(_local(date(2025, 9, 1)), clinician=_OTHER_CLINICIAN))
    findings = new_patient_seen_before(_new_patient_claim(), last_seen)
    assert [f.severity for f in findings] == ["warning"]


def test_another_clients_visit_does_not_warn() -> None:
    _, last_seen = _practice(_Visit(_local(date(2025, 9, 1)), patient_id="someone-else"))
    assert new_patient_seen_before(_new_patient_claim(), last_seen) == []


def test_the_visit_being_billed_is_not_counted() -> None:
    """The billed visit is on the date of service; late in the day is still that day."""
    _, last_seen = _practice(
        _Visit(_local(SERVICE_DATE, hour=0)), _Visit(_local(SERVICE_DATE, hour=23))
    )
    assert new_patient_seen_before(_new_patient_claim(), last_seen) == []


def test_the_latest_earlier_visit_is_the_one_named() -> None:
    _, last_seen = _practice(
        _Visit(_local(date(2024, 1, 5))),
        _Visit(_local(date(2026, 8, 31), hour=23)),
        _Visit(_local(date(2025, 3, 2))),
    )
    (finding,) = new_patient_seen_before(_new_patient_claim(), last_seen)
    assert "on 08/31/2026." in finding.message


@pytest.mark.parametrize("cpt", ["90791", "90837", "99214"])
def test_a_code_with_no_new_patient_meaning_does_not_warn_or_ask(cpt: str) -> None:
    asked, last_seen = _practice(_Visit(_local(date(2025, 9, 1))))
    assert new_patient_seen_before(_new_patient_claim(cpt), last_seen) == []
    assert asked == []


def test_the_code_is_matched_however_it_was_typed() -> None:
    _, last_seen = _practice(_Visit(_local(date(2025, 9, 1))))
    (finding,) = new_patient_seen_before(_new_patient_claim(" 99203 "), last_seen)
    assert "code 99203." in finding.message


def test_the_question_names_the_claims_client_and_the_lines_date() -> None:
    asked, last_seen = _practice()
    new_patient_seen_before(_new_patient_claim(), last_seen)
    assert asked == [(PATIENT_ID, SERVICE_DATE)]


@pytest.mark.parametrize("state", ["submitted", "paid", "denied"])
def test_a_sent_claim_does_not_warn(state: str) -> None:
    asked, last_seen = _practice(_Visit(_local(date(2025, 9, 1))))
    sent = _new_patient_claim(state=state)
    assert new_patient_seen_before(sent, last_seen) == []
    assert asked == []


def test_the_warning_never_stops_the_claim() -> None:
    """The scrub that gates ``validate`` does not run it, and the claim validates."""
    draft = _new_patient_claim()
    _, last_seen = _practice(_Visit(_local(date(2025, 9, 1))))
    assert new_patient_seen_before(draft, last_seen)
    assert blocking(scrub(draft, today=TODAY)) == []
    validated = advance(draft, "validate", now=_NOW, today=TODAY)
    assert validated.state == "validated"
    assert new_patient_seen_before(validated, last_seen)


def test_the_superbill_uses_its_own_word_for_a_client() -> None:
    _, last_seen = _practice(_Visit(_local(date(2025, 9, 1))))
    (finding,) = new_patient_findings(
        PATIENT_ID,
        [("lines[2].cpt", SERVICE_DATE, "99205")],
        last_seen,
        "patient",
    )
    assert finding.message.startswith("This patient was seen in this practice on 09/01/2025.")
    assert finding.field == "lines[2].cpt"


def test_a_leap_day_looks_back_to_the_28th() -> None:
    since, before = lookback_window(date(2028, 2, 29), _TZ)
    assert since == datetime(2025, 2, 28, tzinfo=_TZ)
    assert before == datetime(2028, 2, 29, tzinfo=_TZ)


def test_every_new_patient_code_has_an_established_pair_that_is_not_new() -> None:
    assert set(NEW_PATIENT_CODES).isdisjoint(NEW_PATIENT_CODES.values())
    assert {"99202", "99203", "99204", "99205"} <= set(NEW_PATIENT_CODES)
