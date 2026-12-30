# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which claims a caller who may not bill is shown (``app.permissions.client_amounts``).

The roles and the row policies are tested on Postgres in
``tests_integration/api/test_claim_amounts_by_role.py``; here, the rule's own
edges with the two reads stood in.
"""

from __future__ import annotations

import pytest
from app.permissions import client_amounts

from tests.claims_fixtures import claim, line

_ME = "me"


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> dict[str, set[str]]:
    """Which clients the caller's role shows amounts for, and which visits they ran."""
    state: dict[str, set[str]] = {"rates": set(), "ran": set()}
    monkeypatch.setattr(
        client_amounts, "rate_visible", lambda _user, ids: state["rates"] & set(ids)
    )
    monkeypatch.setattr(client_amounts, "visits_run", lambda _user, ids: state["ran"] & set(ids))
    return state


def _claim(claim_id: str, patient_id: str, *visits: str | None) -> object:
    lines = [
        line(id=f"{claim_id}-{n}", claim_id=claim_id, line_number=n, appointment_id=visit)
        for n, visit in enumerate(visits, 1)
    ]
    return claim(id=claim_id, patient_id=patient_id, lines=lines)


def test_every_claim_on_a_client_whose_amounts_the_role_shows(reads: dict[str, set[str]]) -> None:
    reads["rates"] = {"client"}
    claims = [_claim("a", "client", "visit-1"), _claim("b", "client", None)]

    assert client_amounts.claims_shown(_ME, claims) == claims


def test_elsewhere_only_a_claim_whose_every_visit_the_caller_ran(
    reads: dict[str, set[str]],
) -> None:
    reads["ran"] = {"mine", "mine-too"}
    mine = _claim("a", "client", "mine", "mine-too")
    shared = _claim("b", "client", "mine", "theirs")
    theirs = _claim("c", "client", "theirs")

    assert client_amounts.claims_shown(_ME, [mine, shared, theirs]) == [mine]


def test_a_claim_naming_no_visit_is_shown_by_role_alone(reads: dict[str, set[str]]) -> None:
    reads["ran"] = {"mine"}

    assert client_amounts.claims_shown(_ME, [_claim("a", "client", None)]) == []
