# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which claims each role sees, and what a chart export carries, on the real routes under RLS.

Client x of the ``team`` fixture: A primary, B co-treating, C supervising, the
outsider covering, and the owner holding no grant. A, C and the outsider each
ran one visit, and each visit has a submitted claim with its own charge.

A and B see every claim on the client (``VIEW_RATES``), and so does whoever
may bill for the practice. C and the outsider see only the claim for the
visit they ran: every other claim answers 404 on each claim route, and is
left out of both lists, the CSV and the remittance holds. Their chart export
succeeds, carries no billing, and says so.

Every clinician here holds a grant in force, so the row policy shows them
every claim on the client: what is refused is refused by
``app.permissions.client_amounts``.

Run: ``make test-integration``.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import create_engine, text

from tests_integration.api.test_coverage import _scoped
from tests_integration.api.test_cross_clinician_export_routes import (
    _close_session,
    _open_session,
    _unzip,
)

# ``acting`` signs requests in from this module's ``_CLINICIANS`` and ``_OWNER``.
from tests_integration.api.test_patient_clinicians_routes import (  # noqa: F401 — fixtures
    _A,
    _B,
    _C,
    _CLINICIANS,
    _OUTSIDER,
    _OWNER,
    _audit,
    team,
    tenant_schema,
    x,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

#: Who ran a visit on the client, and the charge on the claim for it.
_CHARGES = {_A: 15100, _C: 15200, _OUTSIDER: 15300}
_RAN = list(_CHARGES)
#: C supervises and the outsider covers: neither role shows the client's amounts.
_OWN_ONLY = pytest.mark.parametrize("who", [_C, _OUTSIDER], ids=["supervising", "covering"])
_TODAY = datetime.now(UTC).date()
_WINDOW = {"from": str(_TODAY - timedelta(days=90)), "to": str(_TODAY + timedelta(days=1))}
#: Hours back for each seeded visit: one clinician's visits may not overlap.
_VISIT_HOURS = itertools.count(1)
_PAYER_OWES = 41300
#: The ``team`` fixture's rate on the client, and a payment on its ledger.
_RATE = 9000
_OWED = 27300
#: The list fee of the type A's visit is booked as: what a claim built for it would charge.
_VISIT_FEE = 17700

#: Each route that answers for one claim, and what its own clinician gets for a
#: submitted claim. No clearinghouse is configured, so a status check that was
#: let through answers 503.
_PER_CLAIM = [
    ("GET", "/api/claims/{c}", 200),
    ("POST", "/api/claims/{c}/validate", 409),
    ("POST", "/api/claims/{c}/correct", 201),
    ("POST", "/api/claims/{c}/void", 201),
    ("POST", "/api/claims/{c}/status", 503),
    ("GET", "/api/claims/{c}/cms1500.pdf", 200),
]
_PER_CLAIM_IDS = [path.rsplit("/", 1)[-1].replace("{c}", "detail") for _m, path, _s in _PER_CLAIM]


def _dollars(body: bytes) -> set[str]:
    """Every amount written in dollars and cents in *body*, as ``151.00``: how a text writer
    that formats money would put it, which :func:`_numbers` does not read."""
    return set(re.findall(r"(?<![\d.])\d+\.\d{2}(?!\d)", body.decode("latin-1")))


@dataclass(frozen=True)
class _Billed:
    client: str
    #: By the clinician who ran the visit.
    visits: dict[str, str]
    claims: dict[str, str]
    controls: dict[str, str]
    holds: dict[str, str]


@pytest.fixture
def billed(engine: Engine, tenant_schema: str, team: str) -> _Billed:  # noqa: F811
    """The team's client with coverage and, for each of A, C and the outsider, a visit they ran,
    its submitted claim and an open remittance hold on that claim.

    Each clinician's rows are written as that clinician, so every row passes
    the policy a request would have to.
    """
    from app.models.claims_holds import RemittanceHold
    from app.models.coverage import PatientCoverage
    from app.repositories.postgres.appointment import PostgresAppointmentRepository
    from app.repositories.postgres.appointment_type import PostgresAppointmentTypeRepository
    from app.repositories.postgres.claims import PostgresClaimRepository
    from app.repositories.postgres.coverage import (
        PostgresPatientCoverageRepository,
        PostgresPayerRepository,
    )
    from app.repositories.postgres.remittance_hold import PostgresRemittanceHoldRepository
    from app.scheduling_engine.models.appointment import Appointment
    from app.scheduling_engine.models.appointment_type import AppointmentType
    from app.services.coverage_intake import new_payer
    from tests.claims_fixtures import claim, line

    now = datetime.now(UTC).replace(microsecond=0)
    priced = str(uuid.uuid4())
    coverage_id = str(uuid.uuid4())
    session, tokens = _open_session(engine, tenant_schema, _A)
    try:
        payer = PostgresPayerRepository(session).create(
            new_payer(name="Stedi Test Payer", payer_id=f"P{coverage_id[:8].upper()}")
        )
        PostgresPatientCoverageRepository(session).create(
            PatientCoverage(
                id=coverage_id,
                patient_id=team,
                payer_id=payer.id,
                member_id="M-TEAM",
                created_at=now,
                updated_at=now,
            )
        )
        PostgresAppointmentTypeRepository(session).create(
            AppointmentType(
                id=priced,
                user_id=_A,
                name=f"Individual {priced[:8]}",
                default_fee_cents=_VISIT_FEE,
                cpt="90834",
            )
        )
        session.commit()
    finally:
        _close_session(session, tokens)

    visits, claims, controls, holds = {}, {}, {}, {}
    for runner, charge in _CHARGES.items():
        visit, claim_id, hold_id = (str(uuid.uuid4()) for _ in range(3))
        control = "CA" + claim_id[:10].upper()
        start = now - timedelta(hours=next(_VISIT_HOURS))
        session, tokens = _open_session(engine, tenant_schema, runner)
        try:
            PostgresAppointmentRepository(session).create(
                Appointment(
                    id=visit,
                    user_id=runner,
                    patient_id=team,
                    appointment_type_id=priced if runner == _A else None,
                    title="Session",
                    start_at=start,
                    end_at=start + timedelta(minutes=50),
                    duration_minutes=50,
                    status="completed",
                    session_type="Individual therapy",
                    place_of_service="11",
                    service_code="90834",
                    diagnosis_codes=["F41.1"],
                    created_at=start,
                    updated_at=start,
                )
            )
            PostgresClaimRepository(session).create(
                claim(
                    id=claim_id,
                    control_number=control,
                    patient_id=team,
                    coverage_id=coverage_id,
                    payer_id=payer.id,
                    state="submitted",
                    total_charge_cents=charge,
                    submitted_at=start,
                    created_at=start,
                    updated_at=start,
                    lines=[
                        line(
                            id=str(uuid.uuid4()),
                            claim_id=claim_id,
                            patient_id=team,
                            appointment_id=visit,
                            line_control_number=f"CA{claim_id[:6].upper()}L1",
                            service_date=start.date(),
                            charge_cents=charge,
                            created_at=start,
                        )
                    ],
                )
            )
            PostgresRemittanceHoldRepository(session).add(
                RemittanceHold(
                    id=hold_id,
                    claim_id=claim_id,
                    patient_id=team,
                    control_number=control,
                    posting_key=f"hold-{hold_id}",
                    reason="patient_responsibility",
                    stated_cents=_PAYER_OWES,
                    computed_cents=_PAYER_OWES - 100,
                    patient_responsibility_cents=_PAYER_OWES,
                    detected_at=now,
                )
            )
            session.commit()
        finally:
            _close_session(session, tokens)
        visits[runner], claims[runner], controls[runner], holds[runner] = (
            visit,
            claim_id,
            control,
            hold_id,
        )
    return _Billed(team, visits, claims, controls, holds)


def _seen(billed: _Billed, who: str) -> set[str]:
    """The claims *who* should see: their own visit's alone for C and the outsider."""
    runners = [who] if who in (_C, _OUTSIDER) else _RAN
    return {billed.claims[runner] for runner in runners}


def _hidden_amounts(billed: _Billed, who: str) -> set[int]:
    return {_CHARGES[r] for r in _RAN if billed.claims[r] not in _seen(billed, who)}


def _numbers(body: str | bytes) -> set[int]:
    """Every whole number written in *body*.

    A run of digits inside an id, a checksum or a date is not one: searching
    the raw text for "15100" would now and then find it in a random id.
    """
    written = body.decode("latin-1") if isinstance(body, bytes) else body
    return {int(n) for n in re.findall(r"(?<![\w.-])\d+(?![\w.-])", written)}


def _tracker(api: TestClient, billed: _Billed) -> tuple[set[str], str]:
    response = api.get("/api/claims")
    assert response.status_code == 200, response.text
    ours = set(billed.claims.values())
    return {item["id"] for item in response.json()["data"]} & ours, response.text


class TestLists:
    @pytest.mark.parametrize("who", [_A, _B, _C, _OUTSIDER, _OWNER])
    def test_the_tracker_lists_only_the_claims_the_caller_sees(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, who: str
    ) -> None:
        acting["id"] = who
        listed, body = _tracker(api, billed)
        assert listed == _seen(billed, who)
        assert not _hidden_amounts(billed, who) & _numbers(body)

    @pytest.mark.parametrize("who", [_A, _B, _C, _OUTSIDER])
    def test_the_clients_claims_list_only_the_claims_the_caller_sees(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, who: str
    ) -> None:
        acting["id"] = who
        response = api.get(f"/api/patients/{billed.client}/claims")
        assert response.status_code == 200, response.text
        assert {item["id"] for item in response.json()["data"]} == _seen(billed, who)
        assert not _hidden_amounts(billed, who) & _numbers(response.text)

    @pytest.mark.parametrize("who", [_A, _B, _C, _OUTSIDER, _OWNER])
    def test_the_claims_csv_carries_only_the_claims_the_caller_sees(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, who: str
    ) -> None:
        acting["id"] = who
        response = api.get("/api/claims/export.csv", params=_WINDOW)
        assert response.status_code == 200, response.text
        carried = {r for r in _RAN if billed.controls[r] in response.text}
        assert {billed.claims[r] for r in carried} == _seen(billed, who)

    @pytest.mark.parametrize("who", [_A, _B, _C, _OUTSIDER])
    def test_the_remittance_holds_list_only_holds_on_claims_the_caller_sees(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, who: str
    ) -> None:
        acting["id"] = who
        response = api.get("/api/claims/holds")
        assert response.status_code == 200, response.text
        ours = set(billed.claims.values())
        assert {h["claim_id"] for h in response.json()["data"]} & ours == _seen(billed, who)


class TestOneClaim:
    @_OWN_ONLY
    @pytest.mark.parametrize(("method", "path", "allowed"), _PER_CLAIM, ids=_PER_CLAIM_IDS)
    def test_a_colleagues_claim_answers_404_as_an_unknown_one_does(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: _Billed,
        who: str,
        method: str,
        path: str,
        allowed: int,
    ) -> None:
        acting["id"] = who
        response = api.request(method, path.format(c=billed.claims[_A]))
        unknown = api.request(method, path.format(c=str(uuid.uuid4())))
        assert response.status_code == 404, response.text
        assert response.json() == unknown.json()
        assert _CHARGES[_A] not in _numbers(response.text)

    @_OWN_ONLY
    @pytest.mark.parametrize(("method", "path", "allowed"), _PER_CLAIM, ids=_PER_CLAIM_IDS)
    def test_the_claim_for_a_visit_they_ran_is_theirs_to_follow(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: _Billed,
        who: str,
        method: str,
        path: str,
        allowed: int,
    ) -> None:
        acting["id"] = who
        response = api.request(method, path.format(c=billed.claims[who]))
        assert response.status_code == allowed, response.text

    @pytest.mark.parametrize("who", [_A, _B], ids=["primary", "co_treating"])
    @pytest.mark.parametrize("runner", _RAN, ids=["primarys", "supervisors", "coverings"])
    @pytest.mark.parametrize(("method", "path", "allowed"), _PER_CLAIM[:1] + _PER_CLAIM[4:])
    def test_primary_and_co_treating_reach_every_claim_on_the_client(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: _Billed,
        who: str,
        runner: str,
        method: str,
        path: str,
        allowed: int,
    ) -> None:
        acting["id"] = who
        response = api.request(method, path.format(c=billed.claims[runner]))
        assert response.status_code == allowed, response.text

    @pytest.mark.parametrize("runner", _RAN, ids=["primarys", "supervisors", "coverings"])
    def test_the_owner_reaches_every_claim_and_voids_it_with_no_grant_on_the_client(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, runner: str
    ) -> None:
        acting["id"] = _OWNER
        read = api.get(f"/api/claims/{billed.claims[runner]}")
        voided = api.post(f"/api/claims/{billed.claims[runner]}/void")
        assert (read.status_code, voided.status_code) == (200, 201), (read.text, voided.text)
        assert read.json()["total_charge_cents"] == _CHARGES[runner]

    @pytest.mark.parametrize(
        ("method", "path"),
        [("GET", "/api/claims/{c}/cms1500.pdf"), ("POST", "/api/claims/{c}/status")],
        ids=["cms1500", "status"],
    )
    def test_a_cms1500_and_a_status_check_need_a_grant_on_the_client_of_the_owner_too(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, method: str, path: str
    ) -> None:
        """The form carries the practice's full tax id: billing for the practice is not enough."""
        acting["id"] = _OWNER
        claim_id = billed.claims[_A]
        assert api.get(f"/api/claims/{claim_id}").status_code == 200
        response = api.request(method, path.format(c=claim_id))
        unknown = api.request(method, path.format(c=str(uuid.uuid4())))
        assert response.status_code == 404, response.text
        assert response.json() == unknown.json()

    @_OWN_ONLY
    def test_they_read_their_own_claims_amounts(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, who: str
    ) -> None:
        acting["id"] = who
        response = api.get(f"/api/claims/{billed.claims[who]}")
        assert response.json()["total_charge_cents"] == _CHARGES[who]

    @_OWN_ONLY
    def test_a_replacement_for_a_claim_they_filed_is_theirs_and_nobody_elses(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, who: str
    ) -> None:
        acting["id"] = who
        corrected = api.post(f"/api/claims/{billed.claims[who]}/correct")
        assert corrected.status_code == 201, corrected.text
        replacement = corrected.json()["id"]
        assert api.get(f"/api/claims/{replacement}").status_code == 200
        acting["id"] = _C if who == _OUTSIDER else _OUTSIDER
        assert api.get(f"/api/claims/{replacement}").status_code == 404

    def test_being_named_rendering_provider_on_a_colleagues_visit_shows_them_nothing(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: _Billed,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
    ) -> None:
        """Who ran a visit is read from the visit, never from the claim's copy of a name."""
        from app.repositories.postgres.claims import PostgresClaimRepository
        from tests.claims_fixtures import billing_snapshot, claim, line

        misnamed = str(uuid.uuid4())
        now = datetime.now(UTC).replace(microsecond=0)
        session, tokens = _open_session(engine, tenant_schema, _A)
        try:
            original = PostgresClaimRepository(session).get(billed.claims[_A])
            assert original is not None
            PostgresClaimRepository(session).create(
                claim(
                    id=misnamed,
                    control_number="CA" + misnamed[:10].upper(),
                    patient_id=billed.client,
                    coverage_id=original.coverage_id,
                    payer_id=original.payer_id,
                    state="submitted",
                    billing_snapshot=billing_snapshot(user_id=_OUTSIDER),
                    created_at=now,
                    updated_at=now,
                    lines=[
                        line(
                            id=str(uuid.uuid4()),
                            claim_id=misnamed,
                            patient_id=billed.client,
                            appointment_id=billed.visits[_A],
                            line_control_number=f"CA{misnamed[:6].upper()}L1",
                            created_at=now,
                        )
                    ],
                )
            )
            session.commit()
        finally:
            _close_session(session, tokens)

        acting["id"] = _OUTSIDER
        assert api.get(f"/api/claims/{misnamed}").status_code == 404
        listed = api.get("/api/claims").json()["data"]
        assert misnamed not in {item["id"] for item in listed}
        acting["id"] = _A
        assert api.get(f"/api/claims/{misnamed}").status_code == 200


def test_a_visit_moved_to_a_colleague_takes_its_claim_with_it(
    api: TestClient,
    acting: dict[str, str],
    billed: _Billed,
    tenant_schema: str,  # noqa: F811
) -> None:
    """The visit's clinician is read as it stands. No clinician may rewrite it: a superuser does."""
    acting["id"] = _OUTSIDER
    moved = billed.claims[_OUTSIDER]
    assert api.get(f"/api/claims/{moved}").status_code == 200
    superuser = create_engine(os.environ["INTEGRATION_SUPERUSER_DATABASE_URL"])
    try:
        with superuser.begin() as conn:
            conn.execute(text(f"SET search_path = {tenant_schema}, platform, public"))
            conn.execute(
                text(
                    "UPDATE appointments SET user_id = CAST(:c AS uuid) WHERE id = CAST(:v AS uuid)"
                ),
                {"c": _C, "v": billed.visits[_OUTSIDER]},
            )
    finally:
        superuser.dispose()

    assert api.get(f"/api/claims/{moved}").status_code == 404
    assert moved not in _tracker(api, billed)[0]
    acting["id"] = _C
    assert api.get(f"/api/claims/{moved}").status_code == 200


class TestBuild:
    @_OWN_ONLY
    def test_they_build_and_read_a_claim_for_a_visit_they_ran(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, who: str
    ) -> None:
        acting["id"] = who
        built = api.post(f"/api/claims/from-session/{billed.visits[who]}")
        assert built.status_code == 201, built.text
        assert built.json()["patient_id"] == billed.client
        read = api.get(f"/api/claims/{built.json()['id']}")
        assert read.status_code == 200, read.text
        assert read.json()["state"] == "draft"

    @_OWN_ONLY
    def test_they_build_no_claim_for_a_colleagues_visit(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, who: str
    ) -> None:
        acting["id"] = who
        refused = api.post(f"/api/claims/from-session/{billed.visits[_A]}")
        assert refused.status_code in (403, 422), refused.text
        assert not {_VISIT_FEE, _CHARGES[_A], _RATE} & _numbers(refused.text)
        acting["id"] = _A
        listed = api.get(f"/api/patients/{billed.client}/claims").json()["data"]
        assert len(listed) == len(_RAN)


class TestHolds:
    @_OWN_ONLY
    def test_a_hold_on_a_colleagues_claim_answers_404_and_stays_open(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, who: str
    ) -> None:
        acting["id"] = who
        hold = billed.holds[_A]
        seen = api.post(f"/api/claims/holds/{hold}/acknowledge")
        settled = api.post(f"/api/claims/holds/{hold}/resolve", json={"finding": "waived"})
        assert (seen.status_code, settled.status_code) == (404, 404), (seen.text, settled.text)
        assert _PAYER_OWES not in _numbers(seen.text + settled.text)
        acting["id"] = _A
        (still,) = [h for h in api.get("/api/claims/holds").json()["data"] if h["id"] == hold]
        assert (still["state"], still["acknowledged_at"]) == ("open", None)

    @pytest.mark.parametrize("who", [_A, _B], ids=["primary", "co_treating"])
    def test_primary_and_co_treating_acknowledge_and_resolve_a_hold(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, who: str
    ) -> None:
        acting["id"] = who
        hold = billed.holds[_OUTSIDER]
        (listed,) = [h for h in api.get("/api/claims/holds").json()["data"] if h["id"] == hold]
        seen = api.post(f"/api/claims/holds/{hold}/acknowledge")
        settled = api.post(f"/api/claims/holds/{hold}/resolve", json={"finding": "waived"})
        assert (seen.status_code, settled.status_code) == (200, 200), (seen.text, settled.text)
        assert (listed["can_resolve"], settled.json()["state"]) == (True, "resolved")

    @_OWN_ONLY
    @pytest.mark.parametrize("finding", ["bill_as_stated", "waived"])
    def test_on_their_own_claim_they_say_they_have_seen_a_hold_and_decide_nothing(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: _Billed,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        who: str,
        finding: str,
    ) -> None:
        """Resolving bills or waives what the client owes: for those who see those amounts."""
        acting["id"] = who
        hold = billed.holds[who]
        (listed,) = [h for h in api.get("/api/claims/holds").json()["data"] if h["id"] == hold]
        seen = api.post(f"/api/claims/holds/{hold}/acknowledge")
        settled = api.post(f"/api/claims/holds/{hold}/resolve", json={"finding": finding})

        assert listed["can_resolve"] is False
        assert seen.status_code == 200, seen.text
        assert (seen.json()["state"], seen.json()["can_resolve"]) == ("acknowledged", False)
        assert settled.status_code == 403, settled.text
        assert settled.json()["error"]["code"] == "CLINICIAN_ROLE_FORBIDS"
        acting["id"] = _A
        (still,) = [h for h in api.get("/api/claims/holds").json()["data"] if h["id"] == hold]
        assert (still["state"], still["finding"]) == ("acknowledged", None)
        with engine.begin() as conn:
            _scoped(conn, tenant_schema, _A)
            billed_rows = conn.execute(
                text("SELECT count(*) FROM patient_charges WHERE patient_id = CAST(:p AS uuid)"),
                {"p": billed.client},
            ).scalar_one()
        assert billed_rows == 0


@pytest.fixture
def supervisor_bills(engine: Engine, tenant_schema: str) -> Iterator[None]:  # noqa: F811
    """C holds the practice's biller role for the test."""
    with engine.begin() as conn:
        _scoped(conn, tenant_schema, _OWNER)
        conn.execute(
            text(
                "INSERT INTO practice_member_roles (user_id, role, granted_by, granted_at)"
                " VALUES (CAST(:u AS uuid), 'biller', CAST(:o AS uuid), now())"
            ),
            {"u": _C, "o": _OWNER},
        )
    yield
    with engine.begin() as conn:
        _scoped(conn, tenant_schema, _OWNER)
        conn.execute(
            text("DELETE FROM practice_member_roles WHERE user_id = CAST(:u AS uuid)"), {"u": _C}
        )


@pytest.fixture
def covering_administers(engine: Engine, tenant_schema: str) -> Iterator[None]:  # noqa: F811
    """The outsider is a practice admin for the test."""
    with engine.begin() as conn:
        _scoped(conn, tenant_schema, _OWNER)
        conn.execute(
            text(
                "INSERT INTO practice_admins (user_id, granted_by, granted_at)"
                " VALUES (CAST(:u AS uuid), CAST(:o AS uuid), now())"
            ),
            {"u": _OUTSIDER, "o": _OWNER},
        )
    yield
    with engine.begin() as conn:
        _scoped(conn, tenant_schema, _OWNER)
        conn.execute(
            text("DELETE FROM practice_admins WHERE user_id = CAST(:u AS uuid)"),
            {"u": _OUTSIDER},
        )


class TestWhoeverMayBill:
    """The billing check outranks the role on the client, as it did before."""

    def test_a_supervising_clinician_holding_the_biller_role_sees_every_claim(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, supervisor_bills: None
    ) -> None:
        acting["id"] = _C
        assert _tracker(api, billed)[0] == set(billed.claims.values())
        read = api.get(f"/api/claims/{billed.claims[_A]}")
        assert read.status_code == 200, read.text
        assert read.json()["total_charge_cents"] == _CHARGES[_A]
        assert _zip_export(api, billed.client)["billing_included"] is True
        settled = api.post(
            f"/api/claims/holds/{billed.holds[_A]}/resolve", json={"finding": "waived"}
        )
        assert settled.status_code == 200, settled.text
        assert (settled.json()["state"], settled.json()["can_resolve"]) == ("resolved", True)

    def test_a_covering_clinician_who_is_a_practice_admin_sees_every_claim(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, covering_administers: None
    ) -> None:
        acting["id"] = _OUTSIDER
        assert _tracker(api, billed)[0] == set(billed.claims.values())
        csv = api.get("/api/claims/export.csv", params=_WINDOW)
        assert all(control in csv.text for control in billed.controls.values()), csv.text
        assert api.get(f"/api/claims/{billed.claims[_A]}/cms1500.pdf").status_code == 200
        assert _zip_export(api, billed.client)["billing_included"] is True


@pytest.fixture
def owing(engine: Engine, tenant_schema: str, billed: _Billed) -> _Billed:  # noqa: F811
    """The billed client with a payment on the ledger, so a full export has charges to carry."""
    with engine.begin() as conn:
        _scoped(conn, tenant_schema, _A)
        conn.execute(
            text(
                "INSERT INTO patient_charges (id, patient_id, kind, amount_cents, currency, "
                "status, created_by_user_id, created_at) VALUES (:id, CAST(:p AS uuid), "
                "'patient_resp', :owed, 'usd', 'succeeded', :u, now())"
            ),
            {"id": uuid.uuid4().hex, "p": billed.client, "u": _A, "owed": _OWED},
        )
    return billed


def _zip_export(api: TestClient, client: str) -> dict:
    response = api.get(f"/api/patients/{client}/export", params={"format": "zip"})
    assert response.status_code == 200, response.text
    return json.loads(_unzip(response.content)["patient.json"])


class TestChartExport:
    @pytest.mark.parametrize("who", [_A, _B], ids=["primary", "co_treating"])
    def test_primary_and_co_treating_get_the_billing_record(
        self, api: TestClient, acting: dict[str, str], owing: _Billed, who: str
    ) -> None:
        acting["id"] = who
        response = api.get(f"/api/patients/{owing.client}/export", params={"format": "zip"})
        assert response.status_code == 200, response.text
        files = _unzip(response.content)
        document = json.loads(files["patient.json"])
        assert document["billing_included"] is True
        assert [c["amount_cents"] for c in document["charges"]] == [_OWED]
        assert {c["id"] for c in document["claims"]} == set(owing.claims.values())
        assert "billing/statement.pdf" in files
        assert "not in this copy" not in files["README.txt"].decode()

    @_OWN_ONLY
    def test_the_archive_succeeds_without_billing_and_says_so(
        self, api: TestClient, acting: dict[str, str], owing: _Billed, who: str
    ) -> None:
        acting["id"] = who
        response = api.get(f"/api/patients/{owing.client}/export", params={"format": "zip"})
        assert response.status_code == 200, response.text
        files = _unzip(response.content)
        document = json.loads(files["patient.json"])
        assert document["billing_included"] is False
        assert (document["charges"], document["coverage"], document["claims"]) == ([], [], [])
        assert not [name for name in files if name.startswith("billing/")]
        assert "Billing records are not in this copy." in files["README.txt"].decode()
        every_text = b"".join(data for name, data in files.items() if not name.endswith(".pdf"))
        hidden = {_OWED, _RATE, *_CHARGES.values()}
        assert not hidden & _numbers(every_text)
        assert not {f"{cents / 100:.2f}" for cents in hidden} & _dollars(every_text)

    @pytest.mark.parametrize(
        ("who", "sees"), [(_A, True), (_B, True), (_C, False), (_OUTSIDER, False)]
    )
    def test_the_json_copy_carries_the_rate_only_where_the_role_shows_it(
        self, api: TestClient, acting: dict[str, str], owing: _Billed, who: str, sees: bool
    ) -> None:
        acting["id"] = who
        response = api.get(f"/api/patients/{owing.client}/export", params={"format": "json"})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["billing_included"] is sees
        assert body["patient"].get("rate_cents") == (_RATE if sees else None)
        assert ("rate_cents" in body["patient"]) is sees

    @_OWN_ONLY
    def test_the_pdf_copy_succeeds_and_the_audit_trail_records_no_billing_read(
        self,
        api: TestClient,
        acting: dict[str, str],
        owing: _Billed,
        engine: Engine,
        tenant_schema: str,  # noqa: F811
        who: str,
    ) -> None:
        acting["id"] = who
        response = api.get(f"/api/patients/{owing.client}/export", params={"format": "pdf"})
        assert response.status_code == 200, response.text
        assert response.content.startswith(b"%PDF")
        from app.models.audit import AuditAction

        def recorded(action: AuditAction) -> list[dict]:
            return _audit(engine, tenant_schema, who, action.value, owing.client)

        (exported,) = recorded(AuditAction.PATIENT_EXPORTED)
        assert exported["changes"]["billing_included"] is False
        assert recorded(AuditAction.PATIENT_CHARGES_VIEWED) == []
        assert recorded(AuditAction.PATIENT_CLAIMS_VIEWED) == []
        assert recorded(AuditAction.STATEMENT_GENERATED) == []
