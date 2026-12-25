# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which of ``practice_clinician_summary``'s tallies count toward each figure.

The database tallies every state and kind; these rules decide what counts. The
end-to-end counts against real rows are in
``tests_integration/api/test_practice_overview_routes.py``.
"""

from __future__ import annotations

import pytest
from app.practice_overview import ClinicianSummary, _add

_COUNTED = [
    ("active_clients", "primary", None, "active_clients"),
    ("active_clients", "co_treating", None, "active_clients"),
    ("sessions", None, "confirmed", "sessions"),
    ("sessions", None, "completed", "sessions"),
    ("unfinalized_notes", "soap", "pending_review", "unfinalized_notes"),
    ("claims", None, "submitted", "open_claims"),
    ("claims", None, "rejected", "open_claims"),
    ("claims", None, "partial", "open_claims"),
    ("claims", None, "denied", "denied_claims"),
    ("insurance_paid_cents", None, None, "insurance_paid_cents"),
    ("charges", "session", "succeeded", "collected_cents"),
    ("charges", "copay", "disputed", "collected_cents"),
    ("charges", "payment", "succeeded", "collected_cents"),
    ("charges", "session", "part_refunded", "collected_cents"),
]
_IGNORED = [
    ("active_clients", "covering", None),
    ("active_clients", "supervisor", None),
    ("sessions", None, "pending"),
    ("sessions", None, "cancelled"),
    ("sessions", None, "no_show"),
    ("unfinalized_notes", "meeting_summary", "pending_review"),
    ("unfinalized_notes", "soap", "imported"),
    ("claims", None, "paid"),
    ("charges", "session", "failed"),
    ("charges", "session", "refunded"),
    ("charges", "write_off", "succeeded"),
    ("charges", "contractual_adjustment", "succeeded"),
]


@pytest.mark.parametrize(("measure", "kind", "status", "figure"), _COUNTED)
def test_a_tally_that_counts_lands_on_its_figure_alone(
    measure: str, kind: str | None, status: str | None, figure: str
) -> None:
    row = ClinicianSummary(clinician_id="c", name=None)
    _add(row, measure, kind, status, 7)
    figures = {k: v for k, v in vars(row).items() if isinstance(v, int)}
    assert figures == {k: (7 if k == figure else 0) for k in figures}


@pytest.mark.parametrize(("measure", "kind", "status"), _IGNORED)
def test_a_tally_that_does_not_count_changes_nothing(
    measure: str, kind: str | None, status: str | None
) -> None:
    row = ClinicianSummary(clinician_id="c", name=None)
    _add(row, measure, kind, status, 7)
    assert row == ClinicianSummary(clinician_id="c", name=None)
