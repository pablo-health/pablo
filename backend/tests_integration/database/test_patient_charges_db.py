# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Real-Postgres proof for the money ledger: constraints, isolation, arithmetic.

``patient_charges`` is the only table in the schema where a wrong row is a
wrong number on somebody's bill, and until this module existed every test of
it ran against in-process fakes. Three separate things were therefore believed
rather than demonstrated, and each is asked here of a real engine, as the real
``pablo`` role — which the integration conftest creates ``NOSUPERUSER
NOBYPASSRLS``, the posture production runs.

**Constraints.** A ``CHECK`` that has only ever been read is a ``CHECK`` you
hope exists. Every one on the table gets a row that violates it and an
assertion that the database refuses it *by name* — asserting on the constraint
name, not merely on "something failed", because a row rejected by the wrong
rule is a rule that is not doing its job. The ``claim_id`` foreign key gets the
same treatment for its *action*: a deleted claim must set the column NULL and
leave the money row standing, and "``SET NULL`` not ``CASCADE``" is a
one-word difference that silently deletes revenue if it is wrong.

**Isolation.** ``GET /api/patients/{id}/charges`` and
``GET /api/patients/{id}/balance`` are asked, over real HTTP, for a client the
caller holds no grant on — in both directions, so nothing passes by being
keyed to one clinician by luck. The answer must be 404 and never 403: a 403
confirms the id exists. Non-vacuous throughout — every "B gets nothing" is
preceded by "A gets it", so an empty ledger cannot pass for isolation.

**Agreement.** The balance the route returns must equal
:func:`app.payments.balance.patient_balance` over the same rows, for a ledger
carrying every kind. Asked twice over: against the rows read back out of band
through the repository, and against the rows the ``/charges`` route itself
serialises — the second catches a field dropped from ``ChargeResponse``, which
would make the ledger the practice reads and the total it is shown disagree
without either one looking wrong. Agreement alone is not enough, though: two
computations sharing one wrong rule agree perfectly, so the absolute cents are
asserted too, and a paid bill has to net to zero rather than to a refund the
practice owes.

Deliberately NOT re-tested here: that ``patient_charges`` is RLS-forced and
fail-closed with no GUC set. ``test_rls_invariants.py`` asserts that
generically for every tenant table, and duplicating it would rot.

Run: ``make test-integration``.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

# Imported at module scope, not inside the app builder, on purpose: this module
# runs under ``from __future__ import annotations``, so FastAPI resolves a
# dependency's annotations against the MODULE globals. A ``Request`` visible
# only inside the builder's local scope leaves ``request: Request`` unresolved,
# and FastAPI falls back to treating it as a required query parameter — every
# call then answers 422 instead of running. Nothing here imports ``app.*``,
# which is the rule this directory's conftest actually cares about.
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.payments.processor import PaymentEventKind
    from sqlalchemy.engine import Connection, Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason=(
        "PostgreSQL not configured. Set DATABASE_URL and "
        "DATABASE_BACKEND=postgres; testcontainers should set both."
    ),
)

# Both must be set before the first ``app.settings`` read, which is
# ``lru_cache``'d — same reason and same placement as the api/ e2e modules.
# Multi-tenancy is what makes ``DatabaseSessionMiddleware`` honour the
# per-request schema resolver; with it off the middleware pins every session
# to the ``practice`` template and the routes below would read an empty
# ledger out of the wrong schema.
os.environ.setdefault("ENVIRONMENT", "development")

_CLINICIAN_A = "3c5f2c0a-8e2d-5b9f-9e8d-8e4f7c3e3c03"
_CLINICIAN_B = "4d6a3d1b-9f3e-5cab-af9e-9f5a8d4f4d04"
_CLINICIAN_A_EMAIL = "clinician-a@example.com"
_CLINICIAN_B_EMAIL = "clinician-b@example.com"

# The email the resolver looks up in ``tenant_schema`` below and the one
# ``client`` stashes on the request must name the same practice, or the
# schema the middleware resolves and the one the routes run against
# diverge. Clinician A's is as good as any — both clinicians share this
# one practice schema, and RLS (not schema separation) is what tells
# them apart.
_TENANT_EMAIL = _CLINICIAN_A_EMAIL

#: Which clinician a request speaks for. Stands in for the bearer token the
#: real auth chain would decode; the seam it replaces is the auth layer, not
#: anything under test.
_PRINCIPAL_HEADER = "X-Test-Clinician"

# A local copy of ``app.db.models.CHARGE_KINDS``, because parametrisation is
# evaluated at import time and this directory's conftest forbids importing
# ``app.*`` at module scope. ``test_the_kind_list_here_matches_the_models``
# fails loudly if the two ever drift, which is what keeps a newly added kind
# from quietly going untested here.
_CHARGE_KINDS = (
    "session",
    "copay",
    "payment",
    "patient_resp",
    "contractual_adjustment",
    "write_off",
    "credit",
)

#: The kinds that collect money, and so must name a payment method. The
#: constraint is a biconditional, exactly like the write-off one below: these
#: require a method and every other kind forbids one.
_COLLECTING_KINDS = ("session", "copay", "payment")

_INSERT_CHARGE = text(
    "INSERT INTO patient_charges "
    "(id, patient_id, appointment_id, kind, claim_id, write_off_reason, note, "
    " method, payment_reference, "
    " settled_by_charge_id, amount_cents, currency, status, created_by_user_id, created_at) "
    "VALUES (:id, CAST(:patient_id AS uuid), NULL, :kind, CAST(:claim_id AS uuid), "
    " :write_off_reason, NULL, :method, :payment_reference, "
    " NULL, :amount_cents, 'usd', :status, :user_id, now())"
)


@pytest.fixture(scope="module")
def tenant_schema(engine: Engine) -> Iterator[str]:
    """A schema built by the real provisioning path, so the DDL is the shipped DDL.

    Also maps ``_TENANT_EMAIL`` to it, so ``client`` below resolves it
    through the real lookup rather than a stand-in.
    """
    from tests_integration.database.test_tenant_resolution_db import (
        _seeded_practice,
    )

    with engine.connect() as conn:
        conn.execute(text("SET search_path = practice, platform, public"))
        conn.commit()

    with _seeded_practice(engine, _TENANT_EMAIL) as schema:
        yield schema
    with engine.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        conn.commit()


def _seed_patient(engine: Engine, schema: str, clinician_id: str, last_name: str) -> str:
    """One client in ``schema``, granted to exactly one clinician."""
    pid = str(uuid.uuid4())
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {schema}, platform, public"))
        conn.execute(
            text("SELECT set_config('app.current_user_id', :u, false)"), {"u": clinician_id}
        )
        conn.execute(
            text(
                "INSERT INTO patients (id, first_name, last_name, first_name_lower, "
                "last_name_lower, status, session_count, created_at, updated_at) "
                "VALUES (CAST(:pid AS uuid), 'Test', :last, 'test', lower(:last), "
                "'active', 0, now(), now())"
            ),
            {"pid": pid, "last": last_name},
        )
        conn.execute(
            text(
                "INSERT INTO patient_clinicians (patient_id, user_id, granted_by) "
                "VALUES (CAST(:pid AS uuid), :u, :u)"
            ),
            {"pid": pid, "u": clinician_id},
        )
    return pid


@pytest.fixture(scope="module")
def patient_a(engine: Engine, tenant_schema: str) -> str:
    """A client only clinician A holds a grant on."""
    return _seed_patient(engine, tenant_schema, _CLINICIAN_A, "Ledgerson")


@pytest.fixture(scope="module")
def patient_b(engine: Engine, tenant_schema: str) -> str:
    """A client only clinician B holds a grant on, in the SAME schema.

    Same schema on purpose: schema separation cannot help here, so the row
    policy is the only thing keeping these two clients apart.
    """
    return _seed_patient(engine, tenant_schema, _CLINICIAN_B, "Balanceford")


def _armed(engine: Engine, schema: str, user_id: str) -> Connection:
    """A connection in ``schema`` with the RLS principal armed. Caller closes it."""
    conn = engine.connect()
    conn.execute(text(f"SET search_path = {schema}, platform, public"))
    conn.execute(text("SELECT set_config('app.current_user_id', :u, false)"), {"u": user_id})
    return conn


@pytest.fixture
def armed_conn(engine: Engine, tenant_schema: str) -> Iterator[Connection]:
    """Clinician A's connection, rolled back at the end so tests stay independent."""
    conn = _armed(engine, tenant_schema, _CLINICIAN_A)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def _charge_params(patient_id: str, **overrides: Any) -> dict[str, Any]:
    params: dict[str, Any] = {
        "id": uuid.uuid4().hex,
        "patient_id": patient_id,
        "kind": "session",
        "claim_id": None,
        "write_off_reason": None,
        "amount_cents": 15000,
        "status": "pending",
        "user_id": _CLINICIAN_A,
        "payment_reference": None,
    }
    params.update(overrides)
    # Derived AFTER the overrides, from whatever kind they settled on, so the
    # dozens of call sites that only care about some other column do not each
    # have to know this rule. A test that wants to violate it deliberately
    # passes ``method=`` explicitly and wins, since that lands in the
    # overrides above.
    params.setdefault("method", "card" if params["kind"] in _COLLECTING_KINDS else None)
    return params


class TestCheckConstraints:
    """Every ``CHECK`` on the table, executed rather than read."""

    def test_the_kind_list_here_matches_the_models(self) -> None:
        """Drift guard for the local copy every parametrised case below reads.

        A kind added to the models and not to this tuple would silently go
        untested by the whole module — the amount rule, the write-off
        biconditional and the every-kind ledger all iterate this list.
        """
        from app.db.models import CHARGE_KINDS

        assert _CHARGE_KINDS == CHARGE_KINDS

    def test_every_kind_is_accepted_by_the_constraint(
        self, armed_conn: Connection, patient_a: str
    ) -> None:
        """The whole allowed set, so the rule is a list and not a shorter one."""
        for kind in _CHARGE_KINDS:
            reason = "hardship" if kind == "write_off" else None
            armed_conn.execute(
                _INSERT_CHARGE,
                _charge_params(patient_a, kind=kind, write_off_reason=reason),
            )

    def test_a_well_formed_row_is_accepted(self, armed_conn: Connection, patient_a: str) -> None:
        """Control. Without it every rejection below could be rejecting everything."""
        params = _charge_params(patient_a)
        armed_conn.execute(_INSERT_CHARGE, params)
        stored = armed_conn.execute(
            text("SELECT kind, amount_cents, status FROM patient_charges WHERE id = :id"),
            {"id": params["id"]},
        ).one()
        assert stored == ("session", 15000, "pending")

    def test_an_unknown_kind_is_rejected(self, armed_conn: Connection, patient_a: str) -> None:
        from sqlalchemy.exc import IntegrityError

        with pytest.raises(IntegrityError) as exc:
            armed_conn.execute(_INSERT_CHARGE, _charge_params(patient_a, kind="refund"))
        assert "ck_patient_charges_kind" in str(exc.value)

    def test_an_unknown_status_is_rejected(self, armed_conn: Connection, patient_a: str) -> None:
        from sqlalchemy.exc import IntegrityError

        with pytest.raises(IntegrityError) as exc:
            armed_conn.execute(_INSERT_CHARGE, _charge_params(patient_a, status="settled"))
        assert "ck_patient_charges_status" in str(exc.value)

    def test_a_write_off_without_a_reason_is_rejected(
        self, armed_conn: Connection, patient_a: str
    ) -> None:
        """An unexplained write-off is the row nobody can account for later."""
        from sqlalchemy.exc import IntegrityError

        with pytest.raises(IntegrityError) as exc:
            armed_conn.execute(
                _INSERT_CHARGE,
                _charge_params(patient_a, kind="write_off", write_off_reason=None),
            )
        assert "ck_patient_charges_write_off_reason_kind" in str(exc.value)

    @pytest.mark.parametrize("kind", [k for k in _CHARGE_KINDS if k != "write_off"])
    def test_a_reason_on_anything_but_a_write_off_is_rejected(
        self, armed_conn: Connection, patient_a: str, kind: str
    ) -> None:
        """The other half of the biconditional: a reason on a copay means the kind is wrong.

        Parametrised over every non-write-off kind because the constraint is
        written as an equality between two booleans, and an equality that held
        for only some kinds would still read correctly.
        """
        from sqlalchemy.exc import IntegrityError

        with pytest.raises(IntegrityError) as exc:
            armed_conn.execute(
                _INSERT_CHARGE,
                _charge_params(patient_a, kind=kind, write_off_reason="hardship"),
            )
        assert "ck_patient_charges_write_off_reason_kind" in str(exc.value)

    def test_a_write_off_with_a_reason_is_accepted(
        self, armed_conn: Connection, patient_a: str
    ) -> None:
        """The accepted corner of the biconditional, so it is not simply deny-all."""
        params = _charge_params(patient_a, kind="write_off", write_off_reason="small_balance")
        armed_conn.execute(_INSERT_CHARGE, params)
        stored = armed_conn.execute(
            text("SELECT kind, write_off_reason FROM patient_charges WHERE id = :id"),
            {"id": params["id"]},
        ).one()
        assert stored == ("write_off", "small_balance")

    def test_an_unknown_write_off_reason_is_rejected(
        self, armed_conn: Connection, patient_a: str
    ) -> None:
        from sqlalchemy.exc import IntegrityError

        with pytest.raises(IntegrityError) as exc:
            armed_conn.execute(
                _INSERT_CHARGE,
                _charge_params(patient_a, kind="write_off", write_off_reason="felt_like_it"),
            )
        assert "ck_patient_charges_write_off_reason" in str(exc.value)

    def test_the_collecting_kind_list_here_matches_the_models(self) -> None:
        """Drift guard for the local copy, like the kind list above.

        A kind moved into or out of the collecting set in the models and not
        here would leave the method cases below asserting the old rule while
        the database enforced the new one.
        """
        from app.db.models import COLLECTING_CHARGE_KINDS

        assert set(_COLLECTING_KINDS) == set(COLLECTING_CHARGE_KINDS)

    @pytest.mark.parametrize("kind", _COLLECTING_KINDS)
    def test_a_collecting_kind_without_a_method_is_rejected(
        self, armed_conn: Connection, patient_a: str, kind: str
    ) -> None:
        """A row that says money arrived must say how it arrived."""
        from sqlalchemy.exc import IntegrityError

        with pytest.raises(IntegrityError) as exc:
            armed_conn.execute(_INSERT_CHARGE, _charge_params(patient_a, kind=kind, method=None))
        assert "ck_patient_charges_method_kind" in str(exc.value)

    @pytest.mark.parametrize("kind", [k for k in _CHARGE_KINDS if k not in _COLLECTING_KINDS])
    def test_a_method_on_a_kind_that_collects_nothing_is_rejected(
        self, armed_conn: Connection, patient_a: str, kind: str
    ) -> None:
        """The other half of the biconditional.

        Asking how a contractual adjustment was paid has no answer — it is an
        amount nobody ever pays — and a method there would be a claim that
        somebody did.
        """
        from sqlalchemy.exc import IntegrityError

        reason = "hardship" if kind == "write_off" else None
        with pytest.raises(IntegrityError) as exc:
            armed_conn.execute(
                _INSERT_CHARGE,
                _charge_params(patient_a, kind=kind, write_off_reason=reason, method="cash"),
            )
        assert "ck_patient_charges_method_kind" in str(exc.value)

    @pytest.mark.parametrize("method", ["card", "cash", "check"])
    def test_every_method_but_other_is_accepted_without_a_reference(
        self, armed_conn: Connection, patient_a: str, method: str
    ) -> None:
        params = _charge_params(patient_a, kind="payment", method=method)
        armed_conn.execute(_INSERT_CHARGE, params)
        stored = armed_conn.execute(
            text("SELECT method, payment_reference FROM patient_charges WHERE id = :id"),
            {"id": params["id"]},
        ).one()
        assert stored == (method, None)

    def test_other_without_a_reference_is_rejected(
        self, armed_conn: Connection, patient_a: str
    ) -> None:
        """An unlabelled 'other' is the row nobody can account for later."""
        from sqlalchemy.exc import IntegrityError

        with pytest.raises(IntegrityError) as exc:
            armed_conn.execute(
                _INSERT_CHARGE, _charge_params(patient_a, kind="payment", method="other")
            )
        assert "ck_patient_charges_other_has_reference" in str(exc.value)

    def test_other_with_a_reference_is_accepted(
        self, armed_conn: Connection, patient_a: str
    ) -> None:
        params = _charge_params(
            patient_a, kind="payment", method="other", payment_reference="Zelle 14 Mar"
        )
        armed_conn.execute(_INSERT_CHARGE, params)
        stored = armed_conn.execute(
            text("SELECT method, payment_reference FROM patient_charges WHERE id = :id"),
            {"id": params["id"]},
        ).one()
        assert stored == ("other", "Zelle 14 Mar")

    def test_an_unknown_method_is_rejected(self, armed_conn: Connection, patient_a: str) -> None:
        from sqlalchemy.exc import IntegrityError

        with pytest.raises(IntegrityError) as exc:
            armed_conn.execute(
                _INSERT_CHARGE, _charge_params(patient_a, kind="payment", method="bitcoin")
            )
        assert "ck_patient_charges_method" in str(exc.value)

    @pytest.mark.parametrize("amount", [0, -1, -15000])
    @pytest.mark.parametrize("kind", _CHARGE_KINDS)
    def test_a_non_positive_amount_is_rejected_for_every_kind(
        self, armed_conn: Connection, patient_a: str, kind: str, amount: int
    ) -> None:
        """Every kind, including the two the balance arithmetic subtracts.

        ``contractual_adjustment`` and ``credit`` reduce a balance, which makes
        "store it as a negative number" the obvious mistake — and the one that
        would double the reduction, because the sign is applied again by kind
        in ``patient_balance``. The table has to refuse them as flatly as it
        refuses a negative session charge.
        """
        from sqlalchemy.exc import IntegrityError

        reason = "hardship" if kind == "write_off" else None
        with pytest.raises(IntegrityError) as exc:
            armed_conn.execute(
                _INSERT_CHARGE,
                _charge_params(patient_a, kind=kind, write_off_reason=reason, amount_cents=amount),
            )
        assert "ck_patient_charges_amount_positive" in str(exc.value)


@pytest.fixture(scope="module")
def claim_id(engine: Engine, tenant_schema: str, patient_a: str) -> str:
    """A real claim for client A, built through the real claims repository."""
    from app.db import (
        _current_tenant_schema,
        _current_user_id,
        arm_current_user_id,
    )
    from app.models.coverage import PatientCoverage
    from app.repositories.postgres.claims import PostgresClaimRepository
    from app.repositories.postgres.coverage import (
        PostgresPatientCoverageRepository,
        PostgresPayerRepository,
    )
    from app.services.coverage_intake import new_payer
    from sqlalchemy.orm import Session as OrmSession
    from tests.claims_fixtures import claim, line

    schema_token = _current_tenant_schema.set(tenant_schema)
    uid_token = _current_user_id.set(_CLINICIAN_A)
    session = OrmSession(bind=engine)
    try:
        session.execute(text(f"SET search_path = {tenant_schema}, platform, public"))
        arm_current_user_id(session, _CLINICIAN_A)

        payer = PostgresPayerRepository(session).create(
            new_payer(name="Ledger Test Payer", payer_id="LEDGER")
        )
        now = datetime.now(UTC)
        coverage = PostgresPatientCoverageRepository(session).create(
            PatientCoverage(
                id=str(uuid.uuid4()),
                patient_id=patient_a,
                payer_id=payer.id,
                member_id="LEDGER-1",
                created_at=now,
                updated_at=now,
            )
        )
        new_id = str(uuid.uuid4())
        control = uuid.uuid4().hex[:12].upper()
        created = PostgresClaimRepository(session).create(
            claim(
                id=new_id,
                control_number=control,
                patient_id=patient_a,
                coverage_id=coverage.id,
                payer_id=payer.id,
                created_at=now,
                updated_at=now,
                lines=[
                    line(
                        id=str(uuid.uuid4()),
                        claim_id=new_id,
                        patient_id=patient_a,
                        line_control_number=f"{control}L1",
                        created_at=now,
                    )
                ],
            )
        )
        session.commit()
        return created.id
    finally:
        session.close()
        _current_tenant_schema.reset(schema_token)
        _current_user_id.reset(uid_token)


class TestOnePendingPaymentPerClient:
    """The index that stops a double-click charging a card twice.

    The route checks the ledger and then inserts, so two requests can both
    pass the check. Only the database can refuse the second, and only a real
    engine can prove it does — a partial unique index is exactly the kind of
    DDL an in-process fake cannot have an opinion about.

    Every rejection asserts the index BY NAME. "Something failed" would pass
    just as happily if a different rule fired, and a row refused by the wrong
    rule is a rule that is not doing its job.
    """

    def test_a_second_pending_payment_for_one_client_is_refused(
        self, armed_conn: Connection, patient_a: str
    ) -> None:
        """The bug: the client is charged twice and the practice owes a refund."""
        from sqlalchemy.exc import IntegrityError

        armed_conn.execute(
            _INSERT_CHARGE, _charge_params(patient_a, kind="payment", status="pending")
        )

        with pytest.raises(IntegrityError) as exc:
            armed_conn.execute(
                _INSERT_CHARGE, _charge_params(patient_a, kind="payment", status="pending")
            )
        assert "ux_patient_charges_one_pending_payment" in str(exc.value)

    def test_one_pending_payment_is_accepted(self, armed_conn: Connection, patient_a: str) -> None:
        """Control. Without it the refusal above could be refusing everything."""
        params = _charge_params(patient_a, kind="payment", status="pending")
        armed_conn.execute(_INSERT_CHARGE, params)
        stored = armed_conn.execute(
            text("SELECT kind, status FROM patient_charges WHERE id = :id"),
            {"id": params["id"]},
        ).one()
        assert stored == ("payment", "pending")

    def test_another_client_may_still_have_one(
        self, engine: Engine, tenant_schema: str, armed_conn: Connection, patient_a: str
    ) -> None:
        """Scoped to the client, not to the practice.

        An index that forgot ``patient_id`` would stop a clinician collecting
        from one client because an unrelated client's payment was in flight —
        a whole practice serialised behind one card.

        The second client is seeded for the SAME clinician on purpose.
        ``patient_b`` belongs to clinician B, and a connection armed as A
        cannot write to it at all: that refusal is the row policy doing its
        job, and it would make this test pass without the index existing.
        """
        also_mine = _seed_patient(engine, tenant_schema, _CLINICIAN_A, "Secondly")

        armed_conn.execute(
            _INSERT_CHARGE, _charge_params(patient_a, kind="payment", status="pending")
        )
        armed_conn.execute(
            _INSERT_CHARGE, _charge_params(also_mine, kind="payment", status="pending")
        )

    @pytest.mark.parametrize("status", ["succeeded", "failed"])
    def test_a_finished_payment_does_not_block_a_new_attempt(
        self, armed_conn: Connection, patient_a: str, status: str
    ) -> None:
        """A decline is terminal and retrying is a fresh charge a clinician asked
        for; a settled payment is history. An index that watched every
        ``payment`` row would let one client be collected from exactly once,
        ever."""
        armed_conn.execute(_INSERT_CHARGE, _charge_params(patient_a, kind="payment", status=status))
        armed_conn.execute(
            _INSERT_CHARGE, _charge_params(patient_a, kind="payment", status="pending")
        )

    @pytest.mark.parametrize("kind", [k for k in _CHARGE_KINDS if k != "payment"])
    def test_other_kinds_are_not_constrained(
        self, armed_conn: Connection, patient_a: str, kind: str
    ) -> None:
        """Every other kind is a BILL rather than a collection.

        A client may legitimately have any number outstanding — two sessions
        in a week, a session and the patient responsibility from a remittance
        — and an index that caught them would refuse the second for no
        reason. Parametrised over the real list so a kind added later is
        covered without anybody remembering to.
        """
        reason = "hardship" if kind == "write_off" else None
        for _ in range(2):
            armed_conn.execute(
                _INSERT_CHARGE,
                _charge_params(patient_a, kind=kind, status="pending", write_off_reason=reason),
            )

    def test_a_pending_payment_frees_the_client_once_it_settles(
        self, armed_conn: Connection, patient_a: str
    ) -> None:
        """The ordinary life of the constraint, not just its refusal.

        A client whose payment succeeded must be collectable again — the index
        is a lock held for the length of one attempt, and a test that only
        ever proved it refuses would be satisfied by one that never lets go.
        """
        first = _charge_params(patient_a, kind="payment", status="pending")
        armed_conn.execute(_INSERT_CHARGE, first)
        armed_conn.execute(
            text("UPDATE patient_charges SET status = 'succeeded' WHERE id = :id"),
            {"id": first["id"]},
        )

        armed_conn.execute(
            _INSERT_CHARGE, _charge_params(patient_a, kind="payment", status="pending")
        )


class TestPaidChargeKinds:
    """The status filter behind Unbilled and the per-visit payment guards."""

    @pytest.mark.parametrize(
        ("status", "paid"),
        [
            ("succeeded", True),
            ("disputed", True),
            ("pending", False),
            ("failed", False),
            ("refunded", False),
            ("dispute_lost", False),
            ("part_refunded", True),
        ],
    )
    def test_a_visit_is_paid_while_a_charge_holds_its_money(
        self, armed_conn: Connection, patient_a: str, status: str, paid: bool
    ) -> None:
        from app.repositories.postgres.patient_payment import PostgresPatientPaymentRepository
        from sqlalchemy.orm import Session as OrmSession

        visit = str(uuid.uuid4())
        params = _charge_params(patient_a, status=status)
        armed_conn.execute(_INSERT_CHARGE, params)
        armed_conn.execute(
            text("UPDATE patient_charges SET appointment_id = CAST(:v AS uuid) WHERE id = :id"),
            {"v": visit, "id": params["id"]},
        )

        kinds = PostgresPatientPaymentRepository(OrmSession(bind=armed_conn)).paid_charge_kinds(
            [visit]
        )

        assert kinds == ({visit: {"session"}} if paid else {})


class TestPartialRefunds:
    """The refund webhook's UPDATE, run against the shipped table: Stripe's amount is cumulative."""

    @pytest.fixture(name="refunded_client", scope="class")
    def refunded_client_fixture(self, engine: Engine, tenant_schema: str) -> str:
        """Its own client: these rows are committed, and other classes count patient A's."""
        return _seed_patient(engine, tenant_schema, _CLINICIAN_A, "Refundson")

    def _refund(
        self, engine: Engine, schema: str, pi: str, refunded_cents: int, *, full: bool
    ) -> str:
        from app.payments.processor import PaymentEventKind

        new_status = "refunded" if full else "part_refunded"
        return self._event(schema, pi, PaymentEventKind.REFUNDED, new_status, None, refunded_cents)

    def _event(
        self,
        schema: str,
        pi: str,
        kind: PaymentEventKind,
        new_status: str,
        detail: str | None,
        refunded_cents: int | None = None,
    ) -> str:
        from app.payments import reconcile

        applied = reconcile.apply_charge_outcome(
            schema_name=schema,
            kind=kind,
            processor_kind="stripe",
            payment_intent_id=pi,
            new_status=new_status,
            status_detail=detail,
            acting_user_id=_CLINICIAN_A,
            refunded_cents=refunded_cents,
        )
        return applied.outcome.value

    def _row(self, engine: Engine, schema: str, pi: str) -> tuple[str, str | None, int]:
        conn = _armed(engine, schema, _CLINICIAN_A)
        try:
            found = conn.execute(
                text(
                    "SELECT status, status_detail, refunded_cents FROM patient_charges"
                    " WHERE stripe_payment_intent_id = :pi"
                ),
                {"pi": pi},
            ).one()
            return found[0], found[1], found[2]
        finally:
            conn.close()

    def _paid_charge(self, engine: Engine, schema: str, patient: str) -> str:
        pi = f"pi_{uuid.uuid4().hex}"
        conn = _armed(engine, schema, _CLINICIAN_A)
        try:
            params = _charge_params(patient, status="succeeded", amount_cents=15000)
            conn.execute(_INSERT_CHARGE, params)
            conn.execute(
                text("UPDATE patient_charges SET stripe_payment_intent_id = :pi WHERE id = :id"),
                {"pi": pi, "id": params["id"]},
            )
            conn.commit()
        finally:
            conn.close()
        return pi

    def test_two_parts_then_a_late_first_part(
        self,
        engine: Engine,
        tenant_schema: str,
        refunded_client: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.payments import reconcile

        monkeypatch.setattr(reconcile, "get_engine", lambda: engine)
        pi = self._paid_charge(engine, tenant_schema, refunded_client)

        assert self._refund(engine, tenant_schema, pi, 3000, full=False) == "applied"
        assert self._row(engine, tenant_schema, pi) == ("part_refunded", None, 3000)

        assert self._refund(engine, tenant_schema, pi, 15000, full=True) == "applied"
        assert self._row(engine, tenant_schema, pi) == ("refunded", None, 15000)

        # The first part, redelivered after the whole: a full refund is never undone.
        assert self._refund(engine, tenant_schema, pi, 3000, full=False) == "stale"
        assert self._row(engine, tenant_schema, pi) == ("refunded", None, 15000)

    def test_a_part_refund_mid_dispute_leaves_the_dispute_open(
        self,
        engine: Engine,
        tenant_schema: str,
        refunded_client: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A refund delivered after the dispute it predates; the lost close still lands."""
        from app.payments import reconcile
        from app.payments.processor import PaymentEventKind

        monkeypatch.setattr(reconcile, "get_engine", lambda: engine)
        pi = self._paid_charge(engine, tenant_schema, refunded_client)

        opened = self._event(
            tenant_schema, pi, PaymentEventKind.DISPUTE_OPENED, "disputed", "fraudulent"
        )
        assert opened == "applied"
        assert self._refund(engine, tenant_schema, pi, 3000, full=False) == "applied"
        assert self._row(engine, tenant_schema, pi) == ("disputed", "fraudulent", 3000)

        closed = self._event(
            tenant_schema, pi, PaymentEventKind.DISPUTE_CLOSED, "dispute_lost", "lost"
        )
        assert closed == "applied"
        assert self._row(engine, tenant_schema, pi) == ("dispute_lost", "lost", 3000)

    def test_a_lost_close_before_the_open_on_a_part_refund_stays_lost(
        self,
        engine: Engine,
        tenant_schema: str,
        refunded_client: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The open delivered after the close must not leave the row ``disputed`` for good."""
        from app.payments import reconcile
        from app.payments.processor import PaymentEventKind

        monkeypatch.setattr(reconcile, "get_engine", lambda: engine)
        pi = self._paid_charge(engine, tenant_schema, refunded_client)

        assert self._refund(engine, tenant_schema, pi, 3000, full=False) == "applied"
        closed = self._event(
            tenant_schema, pi, PaymentEventKind.DISPUTE_CLOSED, "dispute_lost", "lost"
        )
        assert closed == "applied"
        opened = self._event(
            tenant_schema, pi, PaymentEventKind.DISPUTE_OPENED, "disputed", "fraudulent"
        )
        assert opened == "stale"
        assert self._row(engine, tenant_schema, pi) == ("dispute_lost", "lost", 3000)

    def test_a_won_close_then_a_part_refund_refuses_the_late_open(
        self,
        engine: Engine,
        tenant_schema: str,
        refunded_client: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The refund between them must keep the outcome the open is refused on."""
        from app.payments import reconcile
        from app.payments.processor import PaymentEventKind

        monkeypatch.setattr(reconcile, "get_engine", lambda: engine)
        pi = self._paid_charge(engine, tenant_schema, refunded_client)

        closed = self._event(tenant_schema, pi, PaymentEventKind.DISPUTE_CLOSED, "succeeded", "won")
        assert closed == "applied"
        assert self._refund(engine, tenant_schema, pi, 3000, full=False) == "applied"
        opened = self._event(
            tenant_schema, pi, PaymentEventKind.DISPUTE_OPENED, "disputed", "fraudulent"
        )
        assert opened == "stale"
        assert self._row(engine, tenant_schema, pi) == ("part_refunded", "won", 3000)

    def test_every_delivery_order_keeps_the_ledger_invariants(
        self,
        engine: Engine,
        tenant_schema: str,
        refunded_client: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Every order of every history of open, close (won or lost), two parts and a full refund.

        A charge has one dispute, so no history closes it both ways.
        """
        from itertools import combinations, permutations

        from app.payments import reconcile
        from app.payments.balance import MONEY_ARRIVED
        from app.payments.processor import PaymentEventKind

        monkeypatch.setattr(reconcile, "get_engine", lambda: engine)
        events = {
            "open": (PaymentEventKind.DISPUTE_OPENED, "disputed", "fraudulent", None),
            "won": (PaymentEventKind.DISPUTE_CLOSED, "succeeded", "won", None),
            "lost": (PaymentEventKind.DISPUTE_CLOSED, "dispute_lost", "lost", None),
            "part": (PaymentEventKind.REFUNDED, "part_refunded", None, 3000),
            "more": (PaymentEventKind.REFUNDED, "part_refunded", None, 8000),
            "full": (PaymentEventKind.REFUNDED, "refunded", None, 15000),
        }
        histories = [
            names
            for size in range(1, len(events) + 1)
            for names in combinations(events, size)
            if not {"won", "lost"} <= set(names)
        ]
        broken: list[str] = []
        finals: dict[tuple[str, ...], set[tuple[str, int]]] = {}
        orders = 0
        for history in histories:
            for order in permutations(history):
                orders += 1
                pi = self._paid_charge(engine, tenant_schema, refunded_client)
                refunded, closed = 0, False
                for name in order:
                    outcome = self._event(tenant_schema, pi, *events[name])
                    status, _detail, now_refunded = self._row(engine, tenant_schema, pi)
                    closed = closed or name in ("won", "lost")
                    if outcome not in ("applied", "stale"):
                        broken.append(f"{order}: {name} came back {outcome}")
                    if not refunded <= now_refunded <= 15000:
                        broken.append(f"{order}: refunded {refunded} -> {now_refunded}")
                    if closed and status == "disputed":
                        broken.append(f"{order}: disputed after {name}, a close already seen")
                    refunded = now_refunded
                ends_as = ("refunded", "dispute_lost") if "lost" in history else ("refunded",)
                if "full" in history and status not in ends_as:
                    broken.append(f"{order}: full refund ended {status}")
                if "lost" in history and status in MONEY_ARRIVED:
                    broken.append(f"{order}: lost dispute ended {status}, still collected")
                finals.setdefault(history, set()).add((status, refunded))

        for history, ends in finals.items():
            # Refunded and charged back: which the row records is not decided yet.
            # Neither ending holds money, which the loop above checks.
            if "lost" in history and {"part", "more", "full"} & set(history):
                continue
            if len(ends) > 1:
                broken.append(f"{history}: the order decides the end, {sorted(ends)}")
        assert orders == 586
        assert not broken, "\n".join(broken)

    def test_a_late_smaller_part_does_not_shrink_the_refund(
        self,
        engine: Engine,
        tenant_schema: str,
        refunded_client: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.payments import reconcile

        monkeypatch.setattr(reconcile, "get_engine", lambda: engine)
        pi = self._paid_charge(engine, tenant_schema, refunded_client)

        self._refund(engine, tenant_schema, pi, 8000, full=False)
        self._refund(engine, tenant_schema, pi, 3000, full=False)

        assert self._row(engine, tenant_schema, pi) == ("part_refunded", None, 8000)

    def test_a_refund_never_records_more_than_the_charge(
        self,
        engine: Engine,
        tenant_schema: str,
        refunded_client: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Capped rather than refused by the CHECK, which would fail the webhook on every retry."""
        from app.payments import reconcile

        monkeypatch.setattr(reconcile, "get_engine", lambda: engine)
        pi = self._paid_charge(engine, tenant_schema, refunded_client)

        assert self._refund(engine, tenant_schema, pi, 15001, full=True) == "applied"
        assert self._row(engine, tenant_schema, pi) == ("refunded", None, 15000)

    def test_more_refunded_than_charged_is_refused(
        self, armed_conn: Connection, patient_a: str
    ) -> None:
        from sqlalchemy.exc import IntegrityError

        params = _charge_params(patient_a, status="succeeded")
        armed_conn.execute(_INSERT_CHARGE, params)

        with pytest.raises(IntegrityError, match="ck_patient_charges_refunded"):
            armed_conn.execute(
                text("UPDATE patient_charges SET refunded_cents = amount_cents + 1 WHERE id = :id"),
                {"id": params["id"]},
            )


class TestClaimForeignKey:
    """``claim_id`` points at a real claim, and a deleted claim never takes money with it."""

    def test_a_claim_id_that_names_no_claim_is_rejected(
        self, armed_conn: Connection, patient_a: str
    ) -> None:
        """Proves the constraint is a foreign key at all, not a bare uuid column."""
        from sqlalchemy.exc import IntegrityError

        with pytest.raises(IntegrityError) as exc:
            armed_conn.execute(
                _INSERT_CHARGE,
                _charge_params(patient_a, kind="patient_resp", claim_id=str(uuid.uuid4())),
            )
        assert "fk_patient_charges_claim_id_claims" in str(exc.value)

    def test_deleting_the_claim_nulls_the_link_and_keeps_the_money_row(
        self, engine: Engine, tenant_schema: str, patient_a: str, claim_id: str
    ) -> None:
        """``SET NULL``, not ``CASCADE``.

        The one-word difference between "this row no longer belongs to a
        claim" and "this row is gone", on the table that says what a client
        was billed. Asserted against a real ``DELETE`` because the difference
        is invisible in the model definition until something deletes a claim.
        """
        charge_id = uuid.uuid4().hex
        conn = _armed(engine, tenant_schema, _CLINICIAN_A)
        try:
            conn.execute(
                _INSERT_CHARGE,
                _charge_params(
                    patient_a,
                    id=charge_id,
                    kind="patient_resp",
                    claim_id=claim_id,
                    amount_cents=4000,
                ),
            )
            conn.commit()

            linked = conn.execute(
                text("SELECT claim_id FROM patient_charges WHERE id = :id"), {"id": charge_id}
            ).scalar_one()
            assert str(linked) == claim_id, "Control: the row must start out linked to the claim"

            conn.execute(text("DELETE FROM claims WHERE id = CAST(:c AS uuid)"), {"c": claim_id})
            conn.commit()

            survivor = conn.execute(
                text("SELECT claim_id, amount_cents, kind FROM patient_charges WHERE id = :id"),
                {"id": charge_id},
            ).one_or_none()
            assert survivor is not None, (
                "Deleting a claim deleted the money row — the foreign key is CASCADE, not SET NULL"
            )
            assert survivor == (None, 4000, "patient_resp")
        finally:
            conn.execute(text("DELETE FROM patient_charges WHERE id = :id"), {"id": charge_id})
            conn.commit()
            conn.close()


def _user(user_id: str, email: str) -> Any:
    from app.models import User

    accepted = datetime(2026, 1, 1, tzinfo=UTC)
    return User(
        id=user_id,
        email=email,
        name="Integration Clinician",
        created_at=accepted,
        baa_accepted_at=accepted,
        baa_version="2026-01-01",
    )


def _build_app(tenant_schema: str) -> FastAPI:
    """The real payments router, real middleware, two real credentials."""
    from app.auth.service import (
        TenantContext,
        get_tenant_context,
        require_baa_acceptance,
    )
    from app.db import arm_current_user_id, get_db_session
    from app.db.middleware import DatabaseSessionMiddleware
    from app.routes.patient_payments import router

    users = {
        _CLINICIAN_A: _user(_CLINICIAN_A, _CLINICIAN_A_EMAIL),
        _CLINICIAN_B: _user(_CLINICIAN_B, _CLINICIAN_B_EMAIL),
    }

    app = FastAPI()
    app.add_middleware(DatabaseSessionMiddleware)
    app.include_router(router)

    def _principal(request: Request) -> Any:
        """Stand in for the auth chain — including the part that arms RLS.

        The real chain arms ``app.current_user_id`` in ``_resolve_user``, on
        every authenticated request, which is what lets a route reach tenant
        rows at all under a NOBYPASSRLS role. An override that skipped it
        would make every route below read zero rows and every isolation
        assertion pass vacuously.
        """
        user = users.get(request.headers.get(_PRINCIPAL_HEADER, ""))
        if user is None:
            raise HTTPException(status_code=401, detail="No principal.")
        arm_current_user_id(get_db_session(), user.id)
        return user

    def _tenant(request: Request) -> TenantContext:
        user = _principal(request)
        return TenantContext(
            user_id=user.id,
            practice_id="integration-practice",
            practice_schema=tenant_schema,
        )

    app.dependency_overrides[require_baa_acceptance] = _principal
    app.dependency_overrides[get_tenant_context] = _tenant
    return app


@pytest.fixture
def client(tenant_schema: str, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    from app.auth.providers import VerifiedIdentity

    # There's no Firebase token to decode in tests, so stand in for the one
    # thing it would have produced — a verified identity — and let the
    # middleware's own resolver look ``_TENANT_EMAIL`` up against the rows
    # ``tenant_schema`` seeded, rather than handing it a fixed schema.
    identity = VerifiedIdentity(
        provider="test",
        subject_id=_CLINICIAN_A,
        email=_TENANT_EMAIL,
        email_verified=True,
        mfa_satisfied=True,
        claims={},
    )

    def _stash_identity(request: Request) -> None:
        request.state.verified_identity = identity

    monkeypatch.setattr("app.db.middleware._verify_and_stash_clinician_identity", _stash_identity)
    # No payment credential provider is registered: neither route here touches
    # a card processor, so these run as a practice that takes no cards.
    return TestClient(_build_app(tenant_schema))


def _as(clinician_id: str) -> dict[str, str]:
    return {_PRINCIPAL_HEADER: clinician_id}


@pytest.fixture
def seeded_ledger(engine: Engine, tenant_schema: str, patient_a: str) -> Iterator[dict[str, int]]:
    """One row of every kind on client A's ledger, written by the real repository.

    Yields the amounts by kind so the assertions can name figures rather than
    magic numbers, and clears the ledger afterwards so the isolation tests
    still see a table they seeded themselves.
    """
    from app.db import (
        _current_tenant_schema,
        _current_user_id,
        arm_current_user_id,
    )
    from app.repositories.postgres.patient_payment import (
        PostgresPatientPaymentRepository,
    )
    from sqlalchemy.orm import Session as OrmSession

    visit_one = str(uuid.uuid4())
    visit_two = str(uuid.uuid4())
    amounts = {
        "session_unpaid": 15000,
        "session_paid": 12000,
        "copay": 2500,
        "patient_resp": 4000,
        "payment": 4000,
        "contractual_adjustment": 3000,
        "write_off": 5000,
        "credit": 2000,
    }

    schema_token = _current_tenant_schema.set(tenant_schema)
    uid_token = _current_user_id.set(_CLINICIAN_A)
    session = OrmSession(bind=engine)
    try:
        session.execute(text(f"SET search_path = {tenant_schema}, platform, public"))
        arm_current_user_id(session, _CLINICIAN_A)
        repo = PostgresPatientPaymentRepository(session)

        repo.stage_charge(
            patient_id=patient_a,
            appointment_id=visit_one,
            amount_cents=amounts["session_unpaid"],
            currency="usd",
            user_id=_CLINICIAN_A,
            processor_kind="stripe",
        )
        paid = repo.stage_charge(
            patient_id=patient_a,
            appointment_id=visit_two,
            amount_cents=amounts["session_paid"],
            currency="usd",
            user_id=_CLINICIAN_A,
            processor_kind="other",
        )
        repo.commit()
        closed = repo.close_charge(paid.id, status="succeeded", status_detail=None)
        assert closed.processor_kind == "other"

        # A copay is taken at the door, so it names how — and the two
        # collecting rows in this fixture deliberately use different methods,
        # so the arithmetic below is exercised over a mixed ledger rather than
        # an all-card one.
        repo.add_ledger_row(
            patient_id=patient_a,
            kind="copay",
            amount_cents=amounts["copay"],
            currency="usd",
            user_id=_CLINICIAN_A,
            appointment_id=visit_two,
            method="card",
        )
        responsibility = repo.add_ledger_row(
            patient_id=patient_a,
            kind="patient_resp",
            amount_cents=amounts["patient_resp"],
            currency="usd",
            user_id=_CLINICIAN_A,
            appointment_id=visit_two,
        )
        # The kind that exists so money can be collected against a bill some
        # other row raised — and the settlement link that records which bill
        # it paid. Both are in the fixture because both are exactly what the
        # arithmetic has to handle without double-counting.
        settling_payment = repo.add_ledger_row(
            patient_id=patient_a,
            kind="payment",
            amount_cents=amounts["payment"],
            currency="usd",
            user_id=_CLINICIAN_A,
            appointment_id=visit_two,
            method="check",
            payment_reference="1042",
        )
        repo.record_settlement(responsibility.id, settled_by_charge_id=settling_payment.id)
        repo.add_ledger_row(
            patient_id=patient_a,
            kind="contractual_adjustment",
            amount_cents=amounts["contractual_adjustment"],
            currency="usd",
            user_id=_CLINICIAN_A,
            appointment_id=visit_two,
        )
        repo.add_ledger_row(
            patient_id=patient_a,
            kind="write_off",
            amount_cents=amounts["write_off"],
            currency="usd",
            user_id=_CLINICIAN_A,
            appointment_id=visit_one,
            write_off_reason="hardship",
        )
        repo.add_ledger_row(
            patient_id=patient_a,
            kind="credit",
            amount_cents=amounts["credit"],
            currency="usd",
            user_id=_CLINICIAN_A,
        )
        yield amounts
    finally:
        session.rollback()
        session.execute(
            text("DELETE FROM patient_charges WHERE patient_id = CAST(:p AS uuid)"),
            {"p": patient_a},
        )
        session.commit()
        session.close()
        _current_tenant_schema.reset(schema_token)
        _current_user_id.reset(uid_token)


def _charges_from_db(engine: Engine, tenant_schema: str, patient_id: str) -> list[Any]:
    """The ledger read out of band through the repository, as the route reads it."""
    from app.db import (
        _current_tenant_schema,
        _current_user_id,
        arm_current_user_id,
    )
    from app.repositories.postgres.patient_payment import (
        PostgresPatientPaymentRepository,
    )
    from sqlalchemy.orm import Session as OrmSession

    schema_token = _current_tenant_schema.set(tenant_schema)
    uid_token = _current_user_id.set(_CLINICIAN_A)
    session = OrmSession(bind=engine)
    try:
        session.execute(text(f"SET search_path = {tenant_schema}, platform, public"))
        arm_current_user_id(session, _CLINICIAN_A)
        return PostgresPatientPaymentRepository(session).list_charges(patient_id)
    finally:
        session.close()
        _current_tenant_schema.reset(schema_token)
        _current_user_id.reset(uid_token)


def _summary_as_body(summary: Any, *, outcome_known: bool = False) -> dict[str, Any]:
    """A :class:`BalanceSummary` in the shape ``BalanceResponse`` serialises to.

    ``outcome_known`` is not arithmetic and does not come off the summary —
    the route reads it from the client's payer. It defaults to False here
    because these fixtures seed a client WITH coverage, and a payer added to
    a practice is not enrolled to send its remittances to Pablo until
    somebody asks for that. Asserting it rather than excluding it is the
    point: the route agreeing with the arithmetic has to include agreeing
    about what it cannot know.
    """
    return {
        "owed_cents": summary.owed_cents,
        "collected_cents": summary.collected_cents,
        "written_off_cents": summary.written_off_cents,
        "adjusted_cents": summary.adjusted_cents,
        "credited_cents": summary.credited_cents,
        "balance_cents": summary.balance_cents,
        "outcome_known": outcome_known,
        "by_visit": [
            {
                "appointment_id": visit.appointment_id,
                "owed_cents": visit.owed_cents,
                "collected_cents": visit.collected_cents,
                "written_off_cents": visit.written_off_cents,
                "adjusted_cents": visit.adjusted_cents,
                "credited_cents": visit.credited_cents,
                "balance_cents": visit.balance_cents,
            }
            for visit in summary.by_visit
        ],
    }


@pytest.mark.usefixtures("seeded_ledger")
class TestCrossClinicianIsolation:
    """Neither clinician can reach the other's client, in either direction."""

    def test_a_reads_their_own_ledger_and_balance(self, client: TestClient, patient_a: str) -> None:
        """Control. Every 404 below is only meaningful beside these 200s."""
        charges = client.get(f"/api/patients/{patient_a}/charges", headers=_as(_CLINICIAN_A))
        assert charges.status_code == 200, charges.text
        assert len(charges.json()) == len(_CHARGE_KINDS) + 1

        balance = client.get(f"/api/patients/{patient_a}/balance", headers=_as(_CLINICIAN_A))
        assert balance.status_code == 200, balance.text

    def test_b_reads_their_own_client(self, client: TestClient, patient_b: str) -> None:
        """The other control: B is a real principal with a real client of their own."""
        charges = client.get(f"/api/patients/{patient_b}/charges", headers=_as(_CLINICIAN_B))
        assert charges.status_code == 200, charges.text
        assert charges.json() == []

        balance = client.get(f"/api/patients/{patient_b}/balance", headers=_as(_CLINICIAN_B))
        assert balance.status_code == 200, balance.text
        assert balance.json()["balance_cents"] == 0

    @pytest.mark.parametrize("route", ["charges", "balance"])
    def test_b_cannot_reach_as_ledger(self, client: TestClient, patient_a: str, route: str) -> None:
        response = client.get(f"/api/patients/{patient_a}/{route}", headers=_as(_CLINICIAN_B))
        assert response.status_code == 404, (
            f"clinician B read clinician A's client through /{route}: {response.text}"
        )

    @pytest.mark.parametrize("route", ["charges", "balance"])
    def test_a_cannot_reach_bs_ledger(self, client: TestClient, patient_b: str, route: str) -> None:
        """The symmetric case, so nothing above passed by being keyed to A."""
        response = client.get(f"/api/patients/{patient_b}/{route}", headers=_as(_CLINICIAN_A))
        assert response.status_code == 404, (
            f"clinician A read clinician B's client through /{route}: {response.text}"
        )

    @pytest.mark.parametrize("route", ["charges", "balance"])
    def test_refusal_is_404_and_never_403(
        self, client: TestClient, patient_a: str, route: str
    ) -> None:
        """A 403 would confirm the id names a real client in this practice."""
        response = client.get(f"/api/patients/{patient_a}/{route}", headers=_as(_CLINICIAN_B))
        assert response.status_code != 403
        unknown = client.get(f"/api/patients/{uuid.uuid4()}/{route}", headers=_as(_CLINICIAN_B))
        assert unknown.status_code == response.status_code, (
            "a client that exists and one that does not must be indistinguishable"
        )

    def test_the_row_policy_hides_the_rows_themselves(
        self, engine: Engine, tenant_schema: str, patient_a: str
    ) -> None:
        """Below the route: B's own session counts zero of A's ledger rows.

        The routes refuse first, so without this the 404s above would only
        prove the route's ``visible_patient`` check works — not that the
        table would hold if a future route forgot it.
        """
        conn = _armed(engine, tenant_schema, _CLINICIAN_A)
        try:
            control = conn.execute(
                text("SELECT count(*) FROM patient_charges WHERE patient_id = CAST(:p AS uuid)"),
                {"p": patient_a},
            ).scalar_one()
            assert control > 0, "Control: A must count their own client's rows"
        finally:
            conn.close()

        conn = _armed(engine, tenant_schema, _CLINICIAN_B)
        try:
            assert (
                conn.execute(
                    text(
                        "SELECT count(*) FROM patient_charges WHERE patient_id = CAST(:p AS uuid)"
                    ),
                    {"p": patient_a},
                ).scalar_one()
                == 0
            )
        finally:
            conn.close()


class TestRouteAgreesWithTheBalanceFunction:
    """The round trip and the pure function must not disagree."""

    def test_the_route_matches_the_function_over_the_stored_rows(
        self,
        client: TestClient,
        engine: Engine,
        tenant_schema: str,
        patient_a: str,
        seeded_ledger: dict[str, int],
    ) -> None:
        from app.payments.balance import patient_balance

        response = client.get(f"/api/patients/{patient_a}/balance", headers=_as(_CLINICIAN_A))
        assert response.status_code == 200, response.text

        expected = patient_balance(_charges_from_db(engine, tenant_schema, patient_a))
        assert response.json() == _summary_as_body(expected)

        # Non-vacuous: a ledger that summed to nothing would match anything.
        assert expected.written_off_cents == seeded_ledger["write_off"]
        assert expected.adjusted_cents == seeded_ledger["contractual_adjustment"]
        assert expected.credited_cents == seeded_ledger["credit"]

    def test_a_paid_bill_nets_to_zero_over_a_real_round_trip(
        self, client: TestClient, patient_a: str, seeded_ledger: dict[str, int]
    ) -> None:
        """The figures themselves, not merely that two computations agree.

        A bill stays a bill and payment cancels it, so the paid session is on
        both sides and nets to nothing, and the ``payment`` row that settled
        the ``patient_resp`` cancels that bill without erasing it. Asserted
        here as absolute cents because "the route agrees with the function" is
        satisfied by any arithmetic they share — including arithmetic that
        drops a paid bill from the owed side and reads a settled account as a
        refund the practice owes.
        """
        body = client.get(f"/api/patients/{patient_a}/balance", headers=_as(_CLINICIAN_A)).json()

        billed = (
            seeded_ledger["session_unpaid"]
            + seeded_ledger["session_paid"]
            + seeded_ledger["patient_resp"]
        )
        paid = seeded_ledger["session_paid"] + seeded_ledger["copay"] + seeded_ledger["payment"]
        assert body["owed_cents"] == billed
        assert body["collected_cents"] == paid
        assert body["balance_cents"] == (
            billed - paid - seeded_ledger["write_off"] - seeded_ledger["credit"]
        )
        assert body["balance_cents"] > 0, (
            "a client who has paid for what they were billed must not read as owed a refund"
        )

    @pytest.mark.usefixtures("seeded_ledger")
    def test_the_ledger_the_route_serialises_totals_to_the_same_balance(
        self, client: TestClient, patient_a: str
    ) -> None:
        """``/charges`` must carry every field the arithmetic reads.

        The practice sees the ledger through ``/charges`` and the total
        through ``/balance``. If ``ChargeResponse`` dropped ``kind``, or
        ``settled_by_charge_id``, the two would tell different stories and
        neither response would look wrong on its own.
        """
        from app.models.payments import PatientCharge
        from app.payments.balance import patient_balance

        listed = client.get(f"/api/patients/{patient_a}/charges", headers=_as(_CLINICIAN_A))
        assert listed.status_code == 200, listed.text
        rows = [
            PatientCharge(patient_id=patient_a, created_by_user_id=_CLINICIAN_A, **row)
            for row in listed.json()
        ]
        assert {row.kind for row in rows} == set(_CHARGE_KINDS), (
            "the seeded ledger must exercise every kind"
        )

        balance = client.get(f"/api/patients/{patient_a}/balance", headers=_as(_CLINICIAN_A))
        assert balance.json() == _summary_as_body(patient_balance(rows))
