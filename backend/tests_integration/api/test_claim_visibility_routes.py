# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who sees a client's claims, on the real claim routes under RLS.

Client x of the ``team`` fixture: A primary, B co-treating, C supervising, the
outsider covering. A, the outsider and C each ran a visit, and each visit has
a submitted claim with a remittance hold on it. ``claim_access.claims_shown``
shows a claim, amounts and all, to a role that sees the client's rate, to the
clinician who ran its session, and to whoever may bill; everyone else gets
404 and finds it left off every list.

Run: ``make test-integration``.
"""

from __future__ import annotations

import io
import json
import os
import uuid
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import create_engine, text

from tests_integration.api.test_cross_clinician_export_routes import (
    _close_session,
    _open_session,
    _seed_billing,
)
from tests_integration.api.test_patient_clinicians_routes import (  # noqa: F401 — fixtures
    _A,
    _B,
    _C,
    _CLINICIANS,
    _OUTSIDER,
    _OWNER,
    team,
    tenant_schema,
    x,
)

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL") or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_HOURS = iter(range(10_000))


@dataclass(frozen=True)
class _Ran:
    visit: str
    claim: str
    control: str
    hold: str


@dataclass(frozen=True)
class _Seeded:
    client: str
    primary: _Ran
    covering: _Ran
    supervising: _Ran


def _start() -> datetime:
    """Each seeded visit an hour before the last, inside the CSV's window."""
    return datetime.now(UTC).replace(microsecond=0) - timedelta(hours=next(_HOURS))


def _hold(session: Session, claim_id: str, control: str, patient_id: str) -> str:
    from app.models.claims_holds import RemittanceHold
    from app.repositories.postgres.remittance_hold import PostgresRemittanceHoldRepository

    hold_id = str(uuid.uuid4())
    PostgresRemittanceHoldRepository(session).add(
        RemittanceHold(
            id=hold_id,
            claim_id=claim_id,
            patient_id=patient_id,
            control_number=control,
            posting_key=f"{claim_id}:835:{control}",
            reason="patient_responsibility",
            stated_cents=3000,
            computed_cents=0,
            patient_responsibility_cents=3000,
            detected_at=datetime.now(UTC),
        )
    )
    return hold_id


def _visit_and_claim(engine: Engine, schema: str, clinician: str, patient_id: str) -> _Ran:
    """A completed visit *clinician* ran, a submitted claim for it, and a hold on that claim."""
    from app.repositories.postgres.appointment import PostgresAppointmentRepository
    from app.repositories.postgres.claims import PostgresClaimRepository
    from app.repositories.postgres.coverage import PostgresPatientCoverageRepository
    from app.scheduling_engine.models.appointment import Appointment
    from tests.claims_fixtures import claim, line

    visit, claim_id, start = str(uuid.uuid4()), str(uuid.uuid4()), _start()
    control = "CV" + claim_id[:8].upper()
    session, tokens = _open_session(engine, schema, clinician)
    try:
        PostgresAppointmentRepository(session).create(
            Appointment(
                id=visit,
                user_id=clinician,
                patient_id=patient_id,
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
        coverage = PostgresPatientCoverageRepository(session).get_active(patient_id)
        assert coverage is not None
        PostgresClaimRepository(session).create(
            claim(
                id=claim_id,
                control_number=control,
                patient_id=patient_id,
                coverage_id=coverage.id,
                payer_id=coverage.payer_id,
                state="submitted",
                submitted_at=start,
                created_at=start,
                updated_at=start,
                lines=[
                    line(
                        id=str(uuid.uuid4()),
                        claim_id=claim_id,
                        patient_id=patient_id,
                        appointment_id=visit,
                        line_control_number=f"{control}L1",
                        service_date=start.date(),
                        created_at=start,
                    )
                ],
            )
        )
        hold = _hold(session, claim_id, control, patient_id)
        session.commit()
    finally:
        _close_session(session, tokens)
    return _Ran(visit, claim_id, control, hold)


@pytest.fixture
def seeded(engine: Engine, tenant_schema: str, team: str) -> _Seeded:  # noqa: F811
    claim_id, control = str(uuid.uuid4()), "PR" + uuid.uuid4().hex[:8].upper()
    session, tokens = _open_session(engine, tenant_schema, _A)
    try:
        _seed_billing(
            session,
            clinician=_A,
            patient_id=team,
            first="Team",
            last="Client",
            member="M-TEAM",
            claim_id=claim_id,
            control=control,
            now=_start(),
        )
        session.commit()
        hold = _hold(session, claim_id, control, team)
        session.commit()
        visit = session.execute(
            text("SELECT appointment_id FROM claim_lines WHERE claim_id = CAST(:c AS uuid)"),
            {"c": claim_id},
        ).scalar_one()
    finally:
        _close_session(session, tokens)
    return _Seeded(
        client=team,
        primary=_Ran(str(visit), claim_id, control, hold),
        covering=_visit_and_claim(engine, tenant_schema, _OUTSIDER, team),
        supervising=_visit_and_claim(engine, tenant_schema, _C, team),
    )


def _as(api: TestClient, acting: dict[str, str], who: str) -> TestClient:
    acting["id"] = who
    return api


def _listed(api: TestClient, path: str) -> set[str]:
    response = api.get(path)
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()["data"]}


def _held(api: TestClient) -> set[str]:
    return _listed(api, "/api/claims/holds")


def _csv(api: TestClient) -> str:
    today = datetime.now(UTC).date()
    window = {"from": str(today - timedelta(days=2)), "to": str(today + timedelta(days=1))}
    response = api.get("/api/claims/export.csv", params=window)
    assert response.status_code == 200, response.text
    return response.text


def _claim_paths(claim_id: str) -> list[tuple[str, str]]:
    return [
        ("GET", f"/api/claims/{claim_id}"),
        ("POST", f"/api/claims/{claim_id}/validate"),
        ("POST", f"/api/claims/{claim_id}/correct"),
        ("POST", f"/api/claims/{claim_id}/void"),
        ("POST", f"/api/claims/{claim_id}/status"),
        ("GET", f"/api/claims/{claim_id}/cms1500.pdf"),
    ]


class TestTheCoveringClinician:
    def test_builds_reads_corrects_and_follows_the_claim_for_a_session_they_ran(
        self, api: TestClient, acting: dict[str, str], seeded: _Seeded
    ) -> None:
        client = _as(api, acting, _OUTSIDER)
        mine = seeded.covering

        built = client.post(f"/api/claims/from-session/{mine.visit}")
        detail = client.get(f"/api/claims/{mine.claim}")
        corrected = client.post(f"/api/claims/{mine.claim}/correct")

        assert built.status_code == 201, built.text
        assert built.json()["lines"][0]["appointment_id"] == mine.visit
        assert detail.status_code == 200, detail.text
        assert detail.json()["total_charge_cents"] == 15000
        assert corrected.status_code == 201, corrected.text
        assert client.get(f"/api/claims/{corrected.json()['id']}").status_code == 200
        for method, path in _claim_paths(mine.claim)[4:]:
            response = client.request(method, path)
            assert response.status_code != 404, (path, response.text)
        acknowledged = client.post(f"/api/claims/holds/{mine.hold}/acknowledge")
        assert acknowledged.status_code == 200, acknowledged.text

    def test_gets_404_on_the_clients_other_claims_and_holds(
        self, api: TestClient, acting: dict[str, str], seeded: _Seeded
    ) -> None:
        client = _as(api, acting, _OUTSIDER)
        for theirs in (seeded.primary, seeded.supervising):
            for method, path in _claim_paths(theirs.claim):
                response = client.request(method, path)
                assert response.status_code == 404, (path, response.text)
            for verb, body in (("acknowledge", None), ("resolve", {"finding": "waived"})):
                response = client.post(f"/api/claims/holds/{theirs.hold}/{verb}", json=body)
                assert response.status_code == 404, (verb, response.text)

    def test_every_list_the_csv_and_the_holds_carry_only_their_own(
        self, api: TestClient, acting: dict[str, str], seeded: _Seeded
    ) -> None:
        client = _as(api, acting, _OUTSIDER)
        others = {seeded.primary.claim, seeded.supervising.claim}

        tracker = _listed(client, "/api/claims")
        chart = _listed(client, f"/api/patients/{seeded.client}/claims")
        csv = _csv(client)
        holds = _held(client)

        assert seeded.covering.claim in tracker
        assert not others & tracker
        assert chart == {seeded.covering.claim}
        assert seeded.covering.control in csv
        assert seeded.primary.control not in csv
        assert seeded.supervising.control not in csv
        assert seeded.covering.hold in holds
        assert not {seeded.primary.hold, seeded.supervising.hold} & holds

    def test_refused_building_a_claim_for_a_session_someone_else_ran(
        self, api: TestClient, acting: dict[str, str], seeded: _Seeded
    ) -> None:
        client = _as(api, acting, _OUTSIDER)
        response = client.post(f"/api/claims/from-session/{seeded.primary.visit}")
        assert response.status_code in (403, 422), response.text
        assert "15000" not in response.text
        assert seeded.primary.claim not in _listed(client, "/api/claims")

    def test_a_session_moved_to_another_clinician_takes_its_claim_with_it(
        self,
        api: TestClient,
        acting: dict[str, str],
        seeded: _Seeded,
        tenant_schema: str,  # noqa: F811
    ) -> None:
        superuser = create_engine(os.environ["INTEGRATION_SUPERUSER_DATABASE_URL"])
        try:
            with superuser.begin() as conn:
                conn.execute(text(f"SET search_path = {tenant_schema}, platform, public"))
                conn.execute(
                    text("UPDATE appointments SET user_id = :a WHERE id = CAST(:v AS uuid)"),
                    {"a": _A, "v": seeded.covering.visit},
                )
        finally:
            superuser.dispose()
        client = _as(api, acting, _OUTSIDER)
        assert client.get(f"/api/claims/{seeded.covering.claim}").status_code == 404
        assert seeded.covering.claim not in _listed(client, "/api/claims")


def test_the_supervising_clinician_sees_only_claims_for_sessions_they_ran(
    api: TestClient, acting: dict[str, str], seeded: _Seeded
) -> None:
    client = _as(api, acting, _C)
    assert _listed(client, f"/api/patients/{seeded.client}/claims") == {seeded.supervising.claim}
    assert client.get(f"/api/claims/{seeded.supervising.claim}").status_code == 200
    assert client.get(f"/api/claims/{seeded.primary.claim}").status_code == 404
    assert client.get(f"/api/claims/{seeded.covering.claim}").status_code == 404
    assert _held(client) & {seeded.primary.hold, seeded.covering.hold} == set()


@pytest.mark.parametrize("who", [_A, _B, _OWNER], ids=["primary", "co_treating", "owner"])
def test_primary_co_treating_and_the_owner_see_every_claim(
    api: TestClient, acting: dict[str, str], seeded: _Seeded, who: str
) -> None:
    client = _as(api, acting, who)
    every = {seeded.primary.claim, seeded.covering.claim, seeded.supervising.claim}
    assert every <= _listed(client, "/api/claims")
    for claim_id in every:
        assert client.get(f"/api/claims/{claim_id}").status_code == 200, claim_id
    csv = _csv(client)
    assert all(ran.control in csv for ran in (seeded.primary, seeded.covering))
    if who != _OWNER:  # the owner holds no grant, and the holds follow the client's grants
        assert {seeded.primary.hold, seeded.covering.hold} <= _held(client)


class TestTheChartExport:
    def test_a_role_without_rates_exports_the_chart_without_amounts_and_says_so(
        self, api: TestClient, acting: dict[str, str], seeded: _Seeded
    ) -> None:
        from app.services.export_billing import LEFT_OUT

        client = _as(api, acting, _OUTSIDER)
        response = client.get(f"/api/patients/{seeded.client}/export", params={"format": "zip"})

        assert response.status_code == 200, response.text
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            names = archive.namelist()
            readme = archive.read("README.txt").decode()
            chart = json.loads(archive.read("patient.json"))
            csvs = archive.read("clients.csv").decode() + archive.read("appointments.csv").decode()
        assert not [name for name in names if name.startswith("billing/")]
        assert LEFT_OUT in readme
        assert (chart["charges"], chart["coverage"], chart["claims"]) == ([], [], [])
        assert "9000" not in json.dumps(chart) + csvs
        as_json = client.get(f"/api/patients/{seeded.client}/export").json()
        assert as_json["patient"]["rate_cents"] is None

    def test_control_the_primary_exports_the_billing_record(
        self, api: TestClient, acting: dict[str, str], seeded: _Seeded
    ) -> None:
        client = _as(api, acting, _A)
        response = client.get(f"/api/patients/{seeded.client}/export", params={"format": "zip"})

        assert response.status_code == 200, response.text
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            assert "billing/statement.pdf" in archive.namelist()
            claims = json.loads(archive.read("patient.json"))["claims"]
        assert len(claims) == 3
        assert (
            client.get(f"/api/patients/{seeded.client}/export").json()["patient"]["rate_cents"]
            == 9000
        )
