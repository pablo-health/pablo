# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A biller works every clinician's claims and never their charts, on the real stack.

The practice of ``test_remove_practice_member`` (owner, an admin, colleagues C,
D and E), run as the app's NOBYPASSRLS role, plus a staff member holding the
biller role, a clinician holding it, and a staff member at the front desk.
Each test seeds a client of C with a coded visit, coverage and a submitted
claim; nobody else holds a grant on that client.

What each test would catch: a biller who cannot list, build, correct or void
a colleague's claim (``billing_access.can_bill`` or the claim tables'
``rls_practice_billing`` missing the role); a member without the role who
can; a biller reading the client's chart, notes, documents or diagnoses, or
changing the client's rate or the visit's codes; and a role still honoured
after it is revoked.

Run: ``make test-integration``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from tests_integration.api import test_remove_practice_member as removal
from tests_integration.api.test_coverage import _scoped
from tests_integration.api.test_cross_clinician_export_routes import (
    _close_session,
    _open_session,
)
from tests_integration.api.test_practice_roles_routes import _as

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

pytestmark = removal.pytestmark

practice = removal.practice
acting = removal.acting

_OWNER, _ADMIN, _C, _E = removal._OWNER, removal._ADMIN, removal._C, removal._E
_STAFF_BILLER, _CLINICIAN_BILLER, _FRONT_DESK = (str(uuid.uuid4()) for _ in range(3))
_JOINERS = {
    _STAFF_BILLER: ("staff", "biller"),
    _CLINICIAN_BILLER: ("clinician", "biller"),
    _FRONT_DESK: ("staff", "front_desk"),
}
_MAY_BILL = pytest.mark.parametrize(
    "who",
    [_OWNER, _ADMIN, _STAFF_BILLER, _CLINICIAN_BILLER],
    ids=["owner", "admin", "staff_biller", "clinician_biller"],
)
_MAY_NOT = pytest.mark.parametrize(
    "who", [_E, _FRONT_DESK], ids=["clinician_no_role", "front_desk"]
)
_BILLERS = pytest.mark.parametrize(
    "who", [_STAFF_BILLER, _CLINICIAN_BILLER], ids=["staff_biller", "clinician_biller"]
)
_RATE_CENTS = 12000


@pytest.fixture(scope="module")
def joiners(engine: Engine, practice: tuple[str, str]) -> Iterator[None]:
    """The two billers and the front desk, each a member with their kind and role."""
    from app.db.platform_models import PlatformUserRow
    from sqlalchemy.orm import Session as OrmSession

    practice_id, schema = practice
    now = datetime.now(UTC)
    with OrmSession(engine) as session:
        for user_id in _JOINERS:
            email = f"joiner-{user_id[:8]}@example.com"
            removal._PEOPLE[user_id] = (email, "Jo Iner")
            session.add(PlatformUserRow(id=user_id, email=email, name="Jo Iner", created_at=now))
            session.flush()
            session.add_all(removal._member_rows(practice_id, user_id, email, now))
        session.commit()
    with engine.begin() as conn:
        _scoped(conn, schema, _OWNER)
        for user_id, (kind, role) in _JOINERS.items():
            if kind == "staff":
                conn.execute(
                    text(
                        "INSERT INTO practice_staff (user_id, made_by, made_at)"
                        " VALUES (:u, :o, now())"
                    ),
                    {"u": user_id, "o": _OWNER},
                )
            conn.execute(
                text(
                    "INSERT INTO practice_member_roles (user_id, role, granted_by, granted_at)"
                    " VALUES (:u, :r, :o, now())"
                ),
                {"u": user_id, "r": role, "o": _OWNER},
            )
    yield
    with engine.begin() as conn:
        for table in ("practice_staff", "practice_member_roles"):
            conn.execute(
                text(f"DELETE FROM {schema}.{table} WHERE user_id = ANY(CAST(:u AS uuid[]))"),  # noqa: S608 — fixed names
                {"u": list(_JOINERS)},
            )
    with OrmSession(engine) as session:
        for user_id in _JOINERS:
            removal._delete_member(session, user_id, removal._PEOPLE[user_id][0])
        session.commit()


@dataclass(frozen=True)
class _Billed:
    client: str
    visit: str
    claim: str
    session: str


@pytest.fixture
def billed(engine: Engine, practice: tuple[str, str], joiners: None) -> _Billed:
    """C's client: a coded, completed visit with its session, coverage and a submitted claim."""
    from app.models.coverage import PatientCoverage
    from app.repositories.postgres.appointment import PostgresAppointmentRepository
    from app.repositories.postgres.claims import PostgresClaimRepository
    from app.repositories.postgres.coverage import (
        PostgresPatientCoverageRepository,
        PostgresPayerRepository,
    )
    from app.scheduling_engine.models.appointment import Appointment
    from app.services.coverage_intake import new_payer
    from tests.claims_fixtures import claim, line

    schema = practice[1]
    client = removal._chart(engine, schema, _C, "Billy")
    therapy_session = str(uuid.uuid4())
    with engine.begin() as conn:
        _scoped(conn, schema, _C)
        conn.execute(
            text("UPDATE patients SET rate_cents = :r WHERE id = CAST(:p AS uuid)"),
            {"r": _RATE_CENTS, "p": client},
        )
        conn.execute(
            text(
                "INSERT INTO therapy_sessions (id, user_id, patient_id, session_date,"
                " session_number, status, transcript, created_at) VALUES (CAST(:s AS uuid),"
                " CAST(:u AS uuid), CAST(:p AS uuid), now(), 1, 'scheduled',"
                " CAST(:t AS jsonb), now())"
            ),
            {"s": therapy_session, "u": _C, "p": client, "t": '{"format": "txt", "content": ""}'},
        )
    visit, coverage_id, claim_id = (str(uuid.uuid4()) for _ in range(3))
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(days=2, hours=_next_hour())
    session, tokens = _open_session(engine, schema, _C)
    try:
        PostgresAppointmentRepository(session).create(
            Appointment(
                id=visit,
                user_id=_C,
                patient_id=client,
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
        payer = PostgresPayerRepository(session).create(
            new_payer(name="Stedi Test Payer", payer_id=f"P{claim_id[:8].upper()}")
        )
        PostgresPatientCoverageRepository(session).create(
            PatientCoverage(
                id=coverage_id,
                patient_id=client,
                payer_id=payer.id,
                member_id="M-BILLY",
                created_at=start,
                updated_at=start,
            )
        )
        PostgresClaimRepository(session).create(
            claim(
                id=claim_id,
                control_number="BC" + claim_id[:10].upper(),
                patient_id=client,
                coverage_id=coverage_id,
                payer_id=payer.id,
                state="submitted",
                submitted_at=start,
                created_at=start,
                updated_at=start,
                lines=[
                    line(
                        id=str(uuid.uuid4()),
                        claim_id=claim_id,
                        patient_id=client,
                        appointment_id=visit,
                        line_control_number=f"BC{claim_id[:6].upper()}L1",
                        service_date=start.date(),
                        created_at=start,
                    )
                ],
            )
        )
        session.commit()
    finally:
        _close_session(session, tokens)
    return _Billed(client, visit, claim_id, therapy_session)


_HOURS = iter(range(10_000))


def _next_hour() -> int:
    """Each seeded visit an hour before the last: C's calendar refuses an overlap."""
    return next(_HOURS)


def _listed(api: TestClient) -> set[str]:
    response = api.get("/api/claims")
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()["data"]}


class TestClaims:
    @_MAY_BILL
    def test_whoever_may_bill_lists_builds_corrects_and_voids_a_colleagues_claim(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, who: str
    ) -> None:
        client = _as(api, acting, who)
        assert billed.claim in _listed(client)
        assert client.get(f"/api/claims/{billed.claim}").status_code == 200

        built = client.post(f"/api/claims/from-session/{billed.visit}")
        assert built.status_code == 201, built.text
        assert built.json()["patient_id"] == billed.client

        corrected = client.post(f"/api/claims/{billed.claim}/correct")
        assert corrected.status_code == 201, corrected.text
        assert corrected.json()["frequency_code"] == "7"

        voided = client.post(f"/api/claims/{billed.claim}/void")
        assert voided.status_code == 201, voided.text
        assert voided.json()["frequency_code"] == "8"

    @_MAY_NOT
    def test_a_member_who_may_not_bill_reaches_none_of_it(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, who: str
    ) -> None:
        client = _as(api, acting, who)
        assert billed.claim not in _listed(client)
        for method, path in (
            ("GET", f"/api/claims/{billed.claim}"),
            ("POST", f"/api/claims/from-session/{billed.visit}"),
            ("POST", f"/api/claims/{billed.claim}/correct"),
            ("POST", f"/api/claims/{billed.claim}/void"),
        ):
            response = client.request(method, path)
            assert response.status_code == 404, (path, response.text)

    @pytest.mark.parametrize("who", [_C, _STAFF_BILLER], ids=["clinician", "staff_biller"])
    def test_a_declined_visit_the_balance_paid_is_not_claimed_until_refunded(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: _Billed,
        engine: Engine,
        practice: tuple[str, str],
        who: str,
    ) -> None:
        """The balance payment carries no visit; the stamp on the declined bill is the link."""
        payment = uuid.uuid4().hex
        insert = (
            "INSERT INTO patient_charges (id, patient_id, appointment_id, kind, amount_cents,"
            " currency, status, method, created_by_user_id, created_at, settled_by_charge_id)"
            " VALUES (:id, CAST(:p AS uuid), CAST(:v AS uuid), :k, :a, 'usd', :s, 'card', :u,"
            " now(), :by)"
        )
        with engine.begin() as conn:
            _scoped(conn, practice[1], _C)
            row = {"p": billed.client, "a": _RATE_CENTS, "u": _C}
            conn.execute(
                text(insert),
                {**row, "id": payment, "v": None, "k": "payment", "s": "succeeded", "by": None},
            )
            conn.execute(
                text(insert),
                {
                    **row,
                    "id": uuid.uuid4().hex,
                    "v": billed.visit,
                    "k": "session",
                    "s": "failed",
                    "by": payment,
                },
            )
        client = _as(api, acting, who)

        refused = client.post(f"/api/claims/from-session/{billed.visit}")
        with engine.begin() as conn:
            _scoped(conn, practice[1], _C)
            conn.execute(
                text("UPDATE patient_charges SET status = 'refunded' WHERE id = :id"),
                {"id": payment},
            )
        built = client.post(f"/api/claims/from-session/{billed.visit}")

        assert refused.status_code == 409, refused.text
        assert "already paid this visit" in refused.json()["detail"]
        assert built.status_code == 201, built.text

    def test_a_revoked_biller_is_refused_on_the_next_request(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: _Billed,
        engine: Engine,
        practice: tuple[str, str],
    ) -> None:
        schema = practice[1]
        client = _as(api, acting, _CLINICIAN_BILLER)
        assert client.get(f"/api/claims/{billed.claim}").status_code == 200
        with engine.begin() as conn:
            _scoped(conn, schema, _OWNER)
            conn.execute(
                text("DELETE FROM practice_member_roles WHERE user_id = CAST(:u AS uuid)"),
                {"u": _CLINICIAN_BILLER},
            )
        try:
            assert client.get(f"/api/claims/{billed.claim}").status_code == 404
            assert billed.claim not in _listed(client)
        finally:
            with engine.begin() as conn:
                _scoped(conn, schema, _OWNER)
                conn.execute(
                    text(
                        "INSERT INTO practice_member_roles (user_id, role, granted_by, granted_at)"
                        " VALUES (:u, 'biller', :o, now())"
                    ),
                    {"u": _CLINICIAN_BILLER, "o": _OWNER},
                )


class TestTheChartStaysClosed:
    def test_control_the_treating_clinician_reads_each_of_them(
        self, api: TestClient, acting: dict[str, str], billed: _Billed
    ) -> None:
        client = _as(api, acting, _C)
        for path in _chart_paths(billed):
            assert client.get(path).status_code == 200, path
        assert billed.session in _session_ids(client)

    @_BILLERS
    def test_a_biller_reads_nothing_of_the_clients_chart(
        self, api: TestClient, acting: dict[str, str], billed: _Billed, who: str
    ) -> None:
        client = _as(api, acting, who)
        for path in _chart_paths(billed):
            response = client.get(path)
            assert response.status_code in _REFUSED[who], (path, response.text)
        if who == _CLINICIAN_BILLER:
            assert billed.session not in _session_ids(client)

    @_BILLERS
    def test_a_biller_changes_neither_the_rate_nor_the_visit_codes(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: _Billed,
        engine: Engine,
        practice: tuple[str, str],
        who: str,
    ) -> None:
        client = _as(api, acting, who)
        rate = client.patch(f"/api/patients/{billed.client}", json={"rate_cents": 1})
        codes = client.put(
            f"/api/appointments/{billed.visit}/billing-codes", json={"service_code": "90837"}
        )
        assert (rate.status_code, codes.status_code) == (404, 404), (rate.text, codes.text)
        with engine.begin() as conn:
            _scoped(conn, practice[1], _C)
            held = conn.execute(
                text(
                    "SELECT p.rate_cents, a.service_code FROM patients p, appointments a"
                    " WHERE p.id = CAST(:p AS uuid) AND a.id = CAST(:a AS uuid)"
                ),
                {"p": billed.client, "a": billed.visit},
            ).one()
        assert tuple(held) == (_RATE_CENTS, "90834")


def _chart_paths(billed: _Billed) -> tuple[str, ...]:
    """The client's chart, notes, session, documents and diagnoses, and the visit's codes."""
    return (
        f"/api/patients/{billed.client}",
        f"/api/patients/{billed.client}/notes",
        f"/api/sessions/{billed.session}",
        f"/api/patients/{billed.client}/documents",
        f"/api/patients/{billed.client}/problems",
        f"/api/appointments/{billed.visit}/billing-codes",
    )


def _session_ids(client: TestClient) -> set[str]:
    response = client.get("/api/sessions")
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()["data"]}


#: A staff member is refused as one before any chart read (403 NOT_A_CLINICIAN)
#: where a route takes only clinicians; elsewhere, and for a clinician biller,
#: the chart is out of sight (404).
_REFUSED = {_STAFF_BILLER: {403, 404}, _CLINICIAN_BILLER: {404}}
