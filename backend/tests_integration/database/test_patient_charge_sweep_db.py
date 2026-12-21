# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The pending-charge sweep against a real tenant schema.

Runs as a role that bypasses row security, as the job does: the listing and
the guarded write are the real SQL. Stripe is faked at the HTTP layer, so the
real adapter maps each PaymentIntent. Every test also checks the
processed-event ledger is untouched: the sweep has no event to record.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from sqlalchemy import create_engine, text

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from sqlalchemy.engine import Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_CLINICIAN = "5e7b4e2c-af4f-5dbc-b0af-af6b9e5f5e05"
_EMAIL = "sweep-clinician@example.com"
_KEY = "key-for-tests"


@pytest.fixture(scope="module")
def superuser() -> Iterator[Engine]:
    url = os.environ.get("INTEGRATION_SUPERUSER_DATABASE_URL")
    if not url:
        pytest.skip("INTEGRATION_SUPERUSER_DATABASE_URL is not set")
    eng = create_engine(url)
    yield eng
    eng.dispose()


@pytest.fixture(scope="module")
def tenant_schema(engine: Engine) -> Iterator[str]:
    from tests_integration.database.test_tenant_resolution_db import _seeded_practice

    with _seeded_practice(engine, _EMAIL) as schema:
        yield schema
    with engine.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        conn.commit()


@pytest.fixture(scope="module")
def patient(engine: Engine, tenant_schema: str) -> str:
    from tests_integration.database.test_patient_charges_db import _seed_patient

    return _seed_patient(engine, tenant_schema, _CLINICIAN, "Sweepwell")


class _Stripe:
    """PaymentIntents by id; records each call. ``on_read`` runs before answering."""

    def __init__(self) -> None:
        self.intents: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str]] = []
        self.on_read: Callable[[], None] | None = None

    def request(self, method: str, url: str, **_: Any) -> httpx.Response:
        self.calls.append((method, url))
        if self.on_read is not None:
            self.on_read()
        intent_id = url.split("/v1/payment_intents/")[1].split("?", maxsplit=1)[0]
        return httpx.Response(
            200,
            content=json.dumps(self.intents[intent_id]).encode(),
            headers={"content-type": "application/json"},
            request=httpx.Request(method, url),
        )


@pytest.fixture
def stripe(monkeypatch: pytest.MonkeyPatch) -> _Stripe:
    from app.payments.stripe import client as stripe_api

    fake = _Stripe()
    monkeypatch.setattr(stripe_api.httpx, "request", fake.request)
    return fake


def _event_count(superuser: Engine) -> int:
    with superuser.connect() as conn:
        return int(
            conn.execute(
                text("SELECT count(*) FROM platform.processed_payment_events")
            ).scalar_one()
        )


@pytest.fixture
def job_engine(
    monkeypatch: pytest.MonkeyPatch, superuser: Engine, tenant_schema: str
) -> Iterator[Engine]:
    """The sweep and its writes on the bypassing role; an empty ledger; no event recorded."""
    from app.payments import reconcile, sweep

    monkeypatch.setattr(sweep, "get_engine", lambda: superuser)
    monkeypatch.setattr(reconcile, "get_engine", lambda: superuser)
    with superuser.begin() as conn:
        conn.execute(text(f"DELETE FROM {tenant_schema}.patient_charges"))  # noqa: S608
    events_before = _event_count(superuser)
    yield superuser
    assert _event_count(superuser) == events_before


def _seed_charge(
    superuser: Engine,
    schema: str,
    patient: str,
    *,
    age: timedelta,
    intent: str | None,
    processor: str = "stripe",
) -> str:
    charge_id = uuid.uuid4().hex
    with superuser.begin() as conn:
        conn.execute(
            text(
                f"INSERT INTO {schema}.patient_charges "  # noqa: S608 — fixture schema
                "(id, patient_id, kind, method, amount_cents, currency, status, processor_kind, "
                " stripe_payment_intent_id, created_by_user_id, created_at) "
                "VALUES (:id, CAST(:pid AS uuid), 'session', 'card', 12000, 'usd', 'pending', "
                " :processor, :pi, :uid, :created)"
            ),
            {
                "id": charge_id,
                "pid": patient,
                "pi": intent,
                "processor": processor,
                "uid": _CLINICIAN,
                "created": datetime.now(UTC) - age,
            },
        )
    return charge_id


def _row(superuser: Engine, schema: str, charge_id: str) -> dict[str, Any] | None:
    """Read back on a fresh connection, so nothing uncommitted can answer."""
    with superuser.connect() as conn:
        row = (
            conn.execute(
                text(
                    f"SELECT status, status_detail, fee_cents, net_cents, updated_at "  # noqa: S608
                    f"FROM {schema}.patient_charges WHERE id = :id"
                ),
                {"id": charge_id},
            )
            .mappings()
            .first()
        )
    return dict(row) if row else None


def _sweep(schema: str, *, dry_run: bool = False) -> Any:
    from app.payments.provider import PaymentCredentials
    from app.payments.sweep import sweep_practice_charges

    return sweep_practice_charges(
        schema_name=schema,
        credentials=PaymentCredentials(secret_key=_KEY, account_id="acct_practice"),
        now=datetime.now(UTC),
        grace=timedelta(seconds=600),
        stuck_after=timedelta(hours=24),
        dry_run=dry_run,
    )


def _succeeded(intent: str) -> dict[str, Any]:
    return {
        "id": intent,
        "status": "succeeded",
        "latest_charge": {"balance_transaction": {"fee": 378, "net": 11622}},
    }


def test_a_missed_success_is_written_to_the_ledger(
    job_engine: Engine, tenant_schema: str, patient: str, stripe: _Stripe
) -> None:
    charge_id = _seed_charge(
        job_engine, tenant_schema, patient, age=timedelta(minutes=11), intent="pi_missed"
    )
    stripe.intents["pi_missed"] = _succeeded("pi_missed")

    summary = _sweep(tenant_schema)

    assert (summary.checked, summary.corrected, summary.errors) == (1, 1, 0)
    row = _row(job_engine, tenant_schema, charge_id)
    assert row is not None
    assert (row["status"], row["status_detail"], row["fee_cents"], row["net_cents"]) == (
        "succeeded",
        None,
        378,
        11622,
    )
    assert row["updated_at"] is not None


def test_a_charge_inside_the_grace_window_is_not_read(
    job_engine: Engine, tenant_schema: str, patient: str, stripe: _Stripe
) -> None:
    charge_id = _seed_charge(
        job_engine, tenant_schema, patient, age=timedelta(minutes=5), intent="pi_young"
    )
    before = _row(job_engine, tenant_schema, charge_id)

    summary = _sweep(tenant_schema)

    assert summary.checked == 0
    assert stripe.calls == []
    assert _row(job_engine, tenant_schema, charge_id) == before


def test_a_second_sweep_reads_and_writes_nothing(
    job_engine: Engine, tenant_schema: str, patient: str, stripe: _Stripe
) -> None:
    charge_id = _seed_charge(
        job_engine, tenant_schema, patient, age=timedelta(minutes=11), intent="pi_twice"
    )
    stripe.intents["pi_twice"] = _succeeded("pi_twice")
    _sweep(tenant_schema)
    after_first = _row(job_engine, tenant_schema, charge_id)

    summary = _sweep(tenant_schema)

    assert summary.checked == 0
    assert len(stripe.calls) == 1
    assert _row(job_engine, tenant_schema, charge_id) == after_first


def test_dry_run_leaves_the_row_pending(
    job_engine: Engine, tenant_schema: str, patient: str, stripe: _Stripe
) -> None:
    charge_id = _seed_charge(
        job_engine, tenant_schema, patient, age=timedelta(minutes=11), intent="pi_dry"
    )
    stripe.intents["pi_dry"] = _succeeded("pi_dry")
    before = _row(job_engine, tenant_schema, charge_id)

    summary = _sweep(tenant_schema, dry_run=True)

    assert summary.corrected == 1
    assert _row(job_engine, tenant_schema, charge_id) == before


def _wait_for_lock_waiter(superuser: Engine, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with superuser.connect() as conn:
            waiting = conn.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE wait_event_type = 'Lock' AND datname = current_database()"
                )
            ).scalar_one()
        if waiting:
            return
        time.sleep(0.05)
    raise AssertionError("the sweep never waited on the row lock")


def test_a_late_event_holding_the_row_wins_and_the_sweep_stands_down(
    job_engine: Engine, tenant_schema: str, patient: str, stripe: _Stripe
) -> None:
    charge_id = _seed_charge(
        job_engine, tenant_schema, patient, age=timedelta(minutes=11), intent="pi_race"
    )
    stripe.intents["pi_race"] = _succeeded("pi_race")
    event_time = datetime(2026, 12, 21, 3, 0, tzinfo=UTC)
    result: dict[str, Any] = {}

    with job_engine.connect() as holder:
        trans = holder.begin()
        holder.execute(
            text(
                f"SELECT status FROM {tenant_schema}.patient_charges "  # noqa: S608
                "WHERE id = :id FOR UPDATE"
            ),
            {"id": charge_id},
        )
        sweeper = threading.Thread(target=lambda: result.update(summary=_sweep(tenant_schema)))
        sweeper.start()
        _wait_for_lock_waiter(job_engine)
        # What the webhook's own write does, inside the transaction holding the row.
        holder.execute(
            text(
                f"UPDATE {tenant_schema}.patient_charges "  # noqa: S608
                "SET status = 'succeeded', fee_cents = 378, net_cents = 11622, updated_at = :at "
                "WHERE id = :id"
            ),
            {"id": charge_id, "at": event_time},
        )
        trans.commit()
        sweeper.join(timeout=30)

    summary = result["summary"]
    assert (summary.stale, summary.corrected, summary.errors) == (1, 0, 0)
    row = _row(job_engine, tenant_schema, charge_id)
    assert row is not None
    assert (row["status"], row["updated_at"]) == ("succeeded", event_time)


def test_an_event_after_the_sweep_is_stale(
    job_engine: Engine, tenant_schema: str, patient: str, stripe: _Stripe
) -> None:
    from app.payments.processor import PaymentEventKind
    from app.payments.reconcile import ChargeOutcome, apply_charge_outcome

    charge_id = _seed_charge(
        job_engine, tenant_schema, patient, age=timedelta(minutes=11), intent="pi_first"
    )
    stripe.intents["pi_first"] = _succeeded("pi_first")
    _sweep(tenant_schema)
    after_sweep = _row(job_engine, tenant_schema, charge_id)

    late = apply_charge_outcome(
        schema_name=tenant_schema,
        kind=PaymentEventKind.SUCCEEDED,
        processor_kind="stripe",
        payment_intent_id="pi_first",
        new_status="succeeded",
        status_detail=None,
        acting_user_id=_CLINICIAN,
    )

    assert late.outcome is ChargeOutcome.STALE
    assert _row(job_engine, tenant_schema, charge_id) == after_sweep


def test_a_row_deleted_before_the_write_is_counted_not_raised(
    job_engine: Engine, tenant_schema: str, patient: str, stripe: _Stripe
) -> None:
    charge_id = _seed_charge(
        job_engine, tenant_schema, patient, age=timedelta(minutes=11), intent="pi_gone"
    )
    stripe.intents["pi_gone"] = _succeeded("pi_gone")

    def _delete() -> None:
        with job_engine.begin() as conn:
            conn.execute(
                text(f"DELETE FROM {tenant_schema}.patient_charges WHERE id = :id"),  # noqa: S608
                {"id": charge_id},
            )

    stripe.on_read = _delete

    summary = _sweep(tenant_schema)

    assert (summary.checked, summary.errors, summary.corrected) == (1, 1, 0)


def test_a_charge_still_processing_after_a_day_raises_the_alert_marker(
    job_engine: Engine,
    tenant_schema: str,
    patient: str,
    stripe: _Stripe,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _seed_charge(job_engine, tenant_schema, patient, age=timedelta(hours=25), intent="pi_stuck")
    stripe.intents["pi_stuck"] = {"id": "pi_stuck", "status": "processing"}

    with caplog.at_level(logging.INFO):
        summary = _sweep(tenant_schema)

    assert (summary.still_pending, summary.stuck) == (1, 1)
    markers = [r.getMessage() for r in caplog.records if "charge_unreconciled" in r.getMessage()]
    assert len(markers) == 1
    assert "payment_intent=pi_stuck" in markers[0]
    every_line = " ".join(r.getMessage() for r in caplog.records)
    assert patient not in every_line
    assert "12000" not in every_line


def test_rows_without_a_payment_id_are_counted_and_left(
    job_engine: Engine, tenant_schema: str, patient: str, stripe: _Stripe
) -> None:
    charge_id = _seed_charge(
        job_engine, tenant_schema, patient, age=timedelta(hours=2), intent=None
    )

    summary = _sweep(tenant_schema)

    assert (summary.skipped_no_intent, summary.checked) == (1, 0)
    assert stripe.calls == []
    row = _row(job_engine, tenant_schema, charge_id)
    assert row is not None
    assert row["status"] == "pending"


def test_under_the_application_role_the_sweep_sees_nothing(
    monkeypatch: pytest.MonkeyPatch,
    engine: Engine,
    job_engine: Engine,
    tenant_schema: str,
    patient: str,
    stripe: _Stripe,
) -> None:
    from app.payments import sweep

    _seed_charge(job_engine, tenant_schema, patient, age=timedelta(minutes=11), intent="pi_hidden")
    monkeypatch.setattr(sweep, "get_engine", lambda: engine)

    summary = _sweep(tenant_schema)

    assert summary.checked == 0
    assert stripe.calls == []


def test_a_charge_on_another_processor_is_not_read_with_these_credentials(
    job_engine: Engine, tenant_schema: str, patient: str, stripe: _Stripe
) -> None:
    _seed_charge(
        job_engine,
        tenant_schema,
        patient,
        age=timedelta(minutes=11),
        intent="other_1",
        processor="other",
    )

    summary = _sweep(tenant_schema)

    assert summary.checked == 0
    assert stripe.calls == []
