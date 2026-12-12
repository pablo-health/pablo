# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who sees a client's rate, charges and estimates, on the real billing routes under RLS.

Client x of the ``team`` fixture: A primary, B co-treating, C supervising, the
outsider covering. ``VIEW_RATES`` (``app.permissions.clinician_roles``) lets the
first two see amounts. Each per-client route refuses the other two with 403;
the practice-wide lists leave the client out for them. Every role here holds
a grant in force, so a 403 is the role speaking, not row security.

Run: ``make test-integration``.
"""

from __future__ import annotations

import itertools
import os
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from tests_integration.api.test_coverage import _scoped
from tests_integration.api.test_cross_clinician_export_routes import (
    _close_session,
    _open_session,
    _seed_billing,
)
from tests_integration.api.test_patient_clinicians_routes import (  # noqa: F401 — fixtures
    _A,
    _B,
    _C,
    _OUTSIDER,
    acting,
    team,
    tenant_schema,
    x,
)

if TYPE_CHECKING:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_OWED_CENTS = 2500
_SEES = [(_A, True), (_B, True), (_C, False), (_OUTSIDER, False)]
_REFUSED = [_C, _OUTSIDER]
_FAKE = str(uuid.uuid4())
_TODAY = datetime.now(UTC).date()
_WINDOW = {"from": str(_TODAY - timedelta(days=1)), "to": str(_TODAY + timedelta(days=1))}
#: Hours back for each seeded visit: A's visits may not overlap, and the window holds a day.
_VISIT_HOURS = itertools.count()

#: Every per-client route that answers with the client's amounts, and what A and B get.
_PER_CLIENT = [
    ("GET", "/api/patients/{p}/charges", None, 200),
    ("GET", "/api/patients/{p}/balance", None, 200),
    ("GET", "/api/patients/{p}/statement", None, 200),
    # No visit in the period, and no booking to fill a draft from: refused on the merits.
    ("GET", f"/api/patients/{{p}}/superbill?start={_TODAY}&end={_TODAY}", None, 422),
    ("GET", "/api/patients/{p}/good-faith-estimates", None, 200),
    ("POST", "/api/patients/{p}/good-faith-estimates", {}, 422),
    ("GET", f"/api/patients/{{p}}/good-faith-estimates/{_FAKE}", None, 404),
    ("PATCH", f"/api/patients/{{p}}/good-faith-estimates/{_FAKE}", {}, 404),
    ("POST", f"/api/patients/{{p}}/good-faith-estimates/{_FAKE}/issue", None, 404),
    ("POST", f"/api/patients/{{p}}/good-faith-estimates/{_FAKE}/void", None, 404),
    ("GET", f"/api/patients/{{p}}/good-faith-estimates/{_FAKE}/pdf", None, 404),
]


@pytest.fixture
def owing(engine: Engine, tenant_schema: str, team: str) -> str:  # noqa: F811
    """The team's client with one succeeded ``patient_resp`` row they owe."""
    with engine.begin() as conn:
        _scoped(conn, tenant_schema, _A)
        conn.execute(
            text(
                "INSERT INTO patient_charges (id, patient_id, kind, amount_cents, currency, "
                "status, created_by_user_id, created_at) VALUES (:id, CAST(:p AS uuid), "
                "'patient_resp', :amount, 'usd', 'succeeded', :u, now())"
            ),
            {"id": uuid.uuid4().hex, "p": team, "amount": _OWED_CENTS, "u": _A},
        )
    return team


@pytest.fixture
def claimed(engine: Engine, tenant_schema: str, team: str) -> str:  # noqa: F811
    """The team's client with a submitted claim for a visit today, written by A."""
    session, tokens = _open_session(engine, tenant_schema, _A)
    try:
        _seed_billing(
            session,
            clinician=_A,
            patient_id=team,
            first="Team",
            last="Client",
            member="M-TEAM",
            claim_id=str(uuid.uuid4()),
            control=uuid.uuid4().hex[:9],
            now=datetime.now(UTC).replace(microsecond=0) - timedelta(hours=next(_VISIT_HOURS)),
        )
        session.commit()
    finally:
        _close_session(session, tokens)
    return team


@pytest.fixture
def card_processing(
    fastapi_app: FastAPI,
    acting: dict[str, str],  # noqa: F811 — overrides set after its own, cleared by it
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Card processing and document storage set up, so neither answers 503 first."""
    from app.payments.provider import PaymentCredentials
    from app.routes import good_faith_estimates, patient_payments
    from tests.test_intake_blank_forms_api import _FakeStorage

    stub = SimpleNamespace(credentials_for_practice=lambda _pid: PaymentCredentials("sk_test"))
    monkeypatch.setattr(patient_payments, "get_payment_credential_provider", lambda: stub)
    fastapi_app.dependency_overrides[good_faith_estimates.get_estimate_storage] = _FakeStorage
    fastapi_app.dependency_overrides[good_faith_estimates.get_estimate_bucket] = lambda: "b"


def _call(api: TestClient, method: str, path: str, body: object, pid: str) -> int:
    response = api.request(method, path.format(p=pid), json=body)
    return response.status_code


class TestPerClientRoutes:
    @pytest.mark.parametrize("who", _REFUSED)
    @pytest.mark.parametrize(("method", "path", "body", "granted"), _PER_CLIENT)
    def test_supervisor_and_covering_are_refused(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811
        owing: str,
        card_processing: None,
        who: str,
        method: str,
        path: str,
        body: object,
        granted: int,
    ) -> None:
        acting["id"] = who
        response = api.request(method, path.format(p=owing), json=body)
        assert response.status_code == 403, response.text
        assert "CLINICIAN_ROLE_FORBIDS" in response.text
        assert str(_OWED_CENTS) not in response.text
        assert "9000" not in response.text

    @pytest.mark.parametrize("who", [_A, _B])
    @pytest.mark.parametrize(("method", "path", "body", "granted"), _PER_CLIENT)
    def test_primary_and_co_treating_are_let_through(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811
        owing: str,
        card_processing: None,
        who: str,
        method: str,
        path: str,
        body: object,
        granted: int,
    ) -> None:
        acting["id"] = who
        assert _call(api, method, path, body, owing) == granted

    @pytest.mark.parametrize("who", [_A, _B])
    def test_primary_and_co_treating_read_the_amounts(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811
        owing: str,
        card_processing: None,
        who: str,
    ) -> None:
        acting["id"] = who
        assert api.get(f"/api/patients/{owing}/charge-amount").json()["amount_cents"] == 9000
        assert api.get(f"/api/patients/{owing}/balance").json()["balance_cents"] == _OWED_CENTS
        charges = api.get(f"/api/patients/{owing}/charges").json()
        assert [c["amount_cents"] for c in charges] == [_OWED_CENTS]

    @pytest.mark.parametrize(("who", "sees"), _SEES)
    def test_charge_amount_leaves_the_amount_to_be_typed_where_the_rate_is_hidden(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811
        owing: str,
        card_processing: None,
        who: str,
        sees: bool,
    ) -> None:
        acting["id"] = who
        response = api.get(f"/api/patients/{owing}/charge-amount")
        assert response.status_code == 200, response.text
        got = response.json()
        hidden = {"amount_cents": None, "application_fee_cents": None, "rate_hidden": True}
        shown = {"amount_cents": 9000, "application_fee_cents": 0, "rate_hidden": False}
        assert {k: got[k] for k in hidden} == (shown if sees else hidden)


class TestPracticeWideLists:
    @pytest.mark.parametrize(("who", "sees"), _SEES)
    def test_balances_list_the_client_only_where_the_role_shows_amounts(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811
        owing: str,
        who: str,
        sees: bool,
    ) -> None:
        acting["id"] = who
        response = api.get("/api/billing/balances")
        assert response.status_code == 200, response.text
        listed = [i["balance_cents"] for i in response.json()["items"] if i["patient_id"] == owing]
        assert listed == ([_OWED_CENTS] if sees else [])

    @pytest.mark.parametrize(("who", "sees"), _SEES)
    def test_payments_export_streams_only_rate_visible_clients(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811
        owing: str,
        who: str,
        sees: bool,
    ) -> None:
        acting["id"] = who
        response = api.get("/api/billing/export", params={**_WINDOW, "kind": "payments"})
        assert response.status_code == 200, response.text
        assert (owing in response.text) is sees

    @pytest.mark.parametrize(("who", "sees"), _SEES)
    def test_claims_export_streams_only_rate_visible_clients(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811
        claimed: str,
        who: str,
        sees: bool,
    ) -> None:
        acting["id"] = who
        response = api.get("/api/billing/export", params={**_WINDOW, "kind": "claims"})
        assert response.status_code == 200, response.text
        assert (claimed in response.text) is sees

    @pytest.mark.parametrize(("who", "sees"), _SEES)
    def test_billing_report_counts_only_rate_visible_clients(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811
        owing: str,
        who: str,
        sees: bool,
    ) -> None:
        acting["id"] = who
        response = api.get("/api/billing/report", params=_WINDOW)
        assert response.status_code == 200, response.text
        aged = sum(b["cents"] for b in response.json()["aging"]["buckets"])
        billed = response.json()["collections_rate"]["billed_cents"]
        # Earlier tests' clients are A's and B's too, so theirs only bound it from below.
        if sees:
            assert min(aged, billed) >= _OWED_CENTS
        else:
            assert (aged, billed) == (0, 0)

    @pytest.mark.parametrize(("who", "sees"), _SEES)
    def test_estimate_drafts_list_only_rate_visible_clients(
        self,
        api: TestClient,
        acting: dict[str, str],  # noqa: F811
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        team: str,  # noqa: F811
        who: str,
        sees: bool,
    ) -> None:
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            conn.execute(
                text(
                    "INSERT INTO good_faith_estimates (id, patient_id, status, trigger, due_by, "
                    "period_start, period_end, line_items, created_by, created_at, updated_at) "
                    "VALUES (CAST(:id AS uuid), CAST(:p AS uuid), 'draft', 'requested', "
                    "CURRENT_DATE, CURRENT_DATE, CURRENT_DATE, CAST('[]' AS jsonb), "
                    "CAST(:u AS uuid), now(), now())"
                ),
                {"id": str(uuid.uuid4()), "p": team, "u": _A},
            )
        acting["id"] = who
        response = api.get("/api/good-faith-estimates/drafts")
        assert response.status_code == 200, response.text
        assert any(e["patient_id"] == team for e in response.json()["data"]) is sees


@pytest.mark.parametrize(("who", "sees"), _SEES)
def test_saving_allergies_answers_with_the_chart_as_the_role_shows_it(
    api: TestClient,
    acting: dict[str, str],  # noqa: F811
    team: str,  # noqa: F811
    who: str,
    sees: bool,
) -> None:
    acting["id"] = who
    body = {"status": "nkda", "allergies": []}
    response = api.put(f"/api/patients/{team}/allergies", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["rate_cents"] == (9000 if sees else None)
