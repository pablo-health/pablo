# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which claims a role without ``VIEW_RATES`` sees: only those for sessions it ran.

``claim_access.claims_shown`` on the claim routes' in-memory harness. Whether
the caller ran a visit is a database read (``_visits_run_by``), set here per
test; on Postgres it is ``tests_integration/api/test_claim_visibility_routes.py``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from app.models.enums import ClinicianRole
from app.permissions import clinician_roles
from app.routes import claim_access

from tests.test_claims_routes import (  # noqa: F401 — the harness fixture
    _APPOINTMENT_ID,
    _PATIENT_ID,
    _build,
    _validated,
    harness,
)

if TYPE_CHECKING:
    from collections.abc import Iterable


@pytest.fixture
def api(harness: dict[str, Any]) -> dict[str, Any]:  # noqa: F811 — imported above
    return harness


@pytest.fixture
def covering(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """The caller covers the client; the returned set is the visits they ran."""
    ran: set[str] = set()
    monkeypatch.setattr(
        clinician_roles,
        "roles_held",
        lambda _u, ids: dict.fromkeys(ids, ClinicianRole.COVERING),
    )

    def run_by(_user_id: str, visit_ids: Iterable[str]) -> set[str]:
        return ran & set(visit_ids)

    monkeypatch.setattr(claim_access, "_visits_run_by", run_by)
    return ran


def _ids(response: Any) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["data"]]


class TestBuild:
    def test_a_covering_clinician_builds_the_claim_for_a_session_they_ran(
        self, api: dict[str, Any], covering: set[str]
    ) -> None:
        covering.add(_APPOINTMENT_ID)
        built = _build(api)
        assert built["total_charge_cents"] > 0

    def test_a_covering_clinician_is_refused_a_session_someone_else_ran(
        self, api: dict[str, Any], covering: set[str]
    ) -> None:
        response = api["client"].post(f"/api/claims/from-session/{_APPOINTMENT_ID}")

        assert response.status_code == 403, response.text
        assert response.json()["error"]["code"] == "CLINICIAN_ROLE_FORBIDS"
        assert api["claims"].list_by_patient(_PATIENT_ID) == []


class TestReads:
    def test_a_claim_for_their_own_session_is_shown_with_its_amounts(
        self, api: dict[str, Any], covering: set[str]
    ) -> None:
        covering.add(_APPOINTMENT_ID)
        validated = _validated(api)
        client = api["client"]

        detail = client.get(f"/api/claims/{validated['id']}")

        assert detail.status_code == 200, detail.text
        assert detail.json()["total_charge_cents"] == validated["total_charge_cents"]
        assert _ids(client.get("/api/claims")) == [validated["id"]]
        assert _ids(client.get(f"/api/patients/{_PATIENT_ID}/claims")) == [validated["id"]]

    def test_anyone_elses_claim_on_the_client_is_404_and_left_off_the_lists(
        self, api: dict[str, Any], covering: set[str]
    ) -> None:
        covering.add(_APPOINTMENT_ID)
        validated = _validated(api)
        covering.clear()
        api["claims"].update(
            api["claims"].get(validated["id"]).model_copy(update={"state": "submitted"})
        )
        client = api["client"]

        for method, path in (
            ("GET", f"/api/claims/{validated['id']}"),
            ("POST", f"/api/claims/{validated['id']}/correct"),
            ("POST", f"/api/claims/{validated['id']}/void"),
        ):
            response = client.request(method, path)
            assert response.status_code == 404, (path, response.text)
            assert str(validated["total_charge_cents"]) not in response.text
        assert _ids(client.get("/api/claims")) == []
        assert _ids(client.get(f"/api/patients/{_PATIENT_ID}/claims")) == []

    def test_whoever_may_bill_sees_it_without_having_run_the_session(
        self, api: dict[str, Any], covering: set[str]
    ) -> None:
        covering.add(_APPOINTMENT_ID)
        validated = _validated(api)
        covering.clear()
        api["billing"]["reader"] = lambda _appointment_id: None

        assert api["client"].get(f"/api/claims/{validated['id']}").status_code == 200
        assert _ids(api["client"].get("/api/claims")) == [validated["id"]]
