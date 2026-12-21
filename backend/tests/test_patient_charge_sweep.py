# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The pending-charge sweep: what it reads, what it writes, and what it leaves.

Stripe is faked at the HTTP layer, so the real adapter maps each PaymentIntent.
The listing and the ledger write are faked here; the Postgres half is in
``tests_integration/database/test_patient_charge_sweep_db.py``.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from app.jobs import patient_charge_reconcile
from app.payments import sweep
from app.payments.processor import PaymentEventKind
from app.payments.provider import PaymentCredentials
from app.payments.reconcile import ChargeApply, ChargeOutcome
from app.payments.stripe import StripeProcessor
from app.payments.stripe import client as stripe_api
from sqlalchemy.exc import OperationalError

_NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
_KEY = "key-for-tests"
_CREDS = PaymentCredentials(secret_key=_KEY, account_id="acct_practice")
_SCHEMA = "practice_sweep"

_EXPANDED_CHARGE = {"latest_charge": {"balance_transaction": {"fee": 380, "net": 11620}}}


def _intent(status: str, **extra: Any) -> dict[str, Any]:
    return {"id": "pi_x", "object": "payment_intent", "status": status, **extra}


def _install_stripe(
    monkeypatch: pytest.MonkeyPatch, intents: dict[str, tuple[int, dict[str, Any]]]
) -> list[tuple[str, str]]:
    """Answer each PaymentIntent id from ``intents``; record every call's method and URL."""
    seen: list[tuple[str, str]] = []

    def _fake_request(method: str, url: str, **_: Any) -> httpx.Response:
        seen.append((method, url))
        intent_id = url.split("/v1/payment_intents/")[1].split("?", maxsplit=1)[0]
        status_code, body = intents[intent_id]
        return httpx.Response(
            status_code,
            content=json.dumps(body).encode(),
            headers={"content-type": "application/json"},
            request=httpx.Request(method, url),
        )

    monkeypatch.setattr(stripe_api.httpx, "request", _fake_request)
    return seen


# --- The adapter's read ------------------------------------------------------


@pytest.mark.parametrize(
    ("intent", "expected"),
    [
        (_intent("succeeded"), ("succeeded", None)),
        (
            _intent(
                "requires_payment_method",
                last_payment_error={"code": "card_declined", "decline_code": "insufficient_funds"},
            ),
            ("failed", "insufficient_funds"),
        ),
        (_intent("canceled"), ("failed", "canceled")),
        (_intent("requires_confirmation"), ("failed", "requires_confirmation")),
        (_intent("requires_action"), ("failed", "requires_action")),
    ],
)
def test_read_charge_maps_a_settled_intent(
    monkeypatch: pytest.MonkeyPatch, intent: dict[str, Any], expected: tuple[str, str | None]
) -> None:
    _install_stripe(monkeypatch, {"pi_x": (200, intent)})

    update = StripeProcessor().read_charge(_CREDS, "pi_x")

    assert update is not None
    assert (update.new_status, update.status_detail) == expected
    assert update.payment_id == "pi_x"


def test_read_charge_leaves_a_processing_intent_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_stripe(monkeypatch, {"pi_x": (200, _intent("processing"))})

    assert StripeProcessor().read_charge(_CREDS, "pi_x") is None


def test_read_charge_takes_the_fee_from_the_expanded_balance_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _install_stripe(monkeypatch, {"pi_x": (200, _intent("succeeded", **_EXPANDED_CHARGE))})

    update = StripeProcessor().read_charge(_CREDS, "pi_x")

    assert update is not None
    assert (update.fee_cents, update.net_cents) == (380, 11620)
    assert seen == [
        (
            "GET",
            "https://api.stripe.com/v1/payment_intents/pi_x"
            "?expand[]=latest_charge.balance_transaction",
        )
    ]


def test_read_charge_without_a_balance_transaction_leaves_the_fee_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_stripe(
        monkeypatch, {"pi_x": (200, _intent("succeeded", latest_charge="ch_unexpanded"))}
    )

    update = StripeProcessor().read_charge(_CREDS, "pi_x")

    assert update is not None
    assert (update.fee_cents, update.net_cents) == (None, None)


# --- The sweep ---------------------------------------------------------------


def _charge(n: int, *, age: timedelta = timedelta(minutes=30)) -> sweep.StaleCharge:
    return sweep.StaleCharge(f"charge-{n}", f"pi_{n}", f"user-{n}", _NOW - age)


class _Ledger:
    """Stands in for the listing and the guarded write; records every write."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        charges: list[sweep.StaleCharge],
        *,
        no_intent: int = 0,
        outcome: ChargeOutcome = ChargeOutcome.APPLIED,
        fail_on: str | None = None,
    ) -> None:
        self.writes: list[dict[str, Any]] = []
        self.listed: list[dict[str, Any]] = []
        self.outcome = outcome

        def _list(schema_name: str, **kwargs: Any) -> tuple[list[sweep.StaleCharge], int]:
            self.listed.append({"schema_name": schema_name, **kwargs})
            return charges, no_intent

        def _apply(**kwargs: Any) -> ChargeApply:
            if kwargs["payment_intent_id"] == fail_on:
                raise OperationalError("UPDATE patient_charges", None, Exception("lock timeout"))
            self.writes.append(kwargs)
            return ChargeApply(self.outcome)

        monkeypatch.setattr(sweep, "_list_pending", _list)
        monkeypatch.setattr(sweep, "apply_charge_outcome", _apply)


def _sweep(*, dry_run: bool = False) -> sweep.ChargeSweepSummary:
    return sweep.sweep_practice_charges(
        schema_name=_SCHEMA,
        credentials=_CREDS,
        now=_NOW,
        grace=timedelta(seconds=600),
        stuck_after=timedelta(hours=24),
        dry_run=dry_run,
    )


def test_a_succeeded_intent_is_written_as_its_creator_with_the_fee(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledger = _Ledger(monkeypatch, [_charge(1)])
    _install_stripe(monkeypatch, {"pi_1": (200, _intent("succeeded", **_EXPANDED_CHARGE))})

    summary = _sweep()

    assert ledger.listed == [
        {"schema_name": _SCHEMA, "processor_kind": "stripe", "cutoff": _NOW - timedelta(minutes=10)}
    ]
    assert ledger.writes == [
        {
            "schema_name": _SCHEMA,
            "kind": PaymentEventKind.SUCCEEDED,
            "processor_kind": "stripe",
            "payment_intent_id": "pi_1",
            "new_status": "succeeded",
            "status_detail": None,
            "acting_user_id": "user-1",
            "fee_cents": 380,
            "net_cents": 11620,
        }
    ]
    assert (summary.checked, summary.corrected) == (1, 1)


def test_a_failed_intent_is_written_as_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = _Ledger(monkeypatch, [_charge(1)])
    _install_stripe(monkeypatch, {"pi_1": (200, _intent("requires_confirmation"))})

    _sweep()

    assert [(w["kind"], w["new_status"], w["status_detail"]) for w in ledger.writes] == [
        (PaymentEventKind.FAILED, "failed", "requires_confirmation")
    ]


def test_a_processor_failure_on_one_row_does_not_stop_the_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledger = _Ledger(monkeypatch, [_charge(1), _charge(2)])
    _install_stripe(
        monkeypatch,
        {
            "pi_1": (400, {"error": {"type": "invalid_request_error"}}),
            "pi_2": (200, _intent("succeeded")),
        },
    )

    summary = _sweep()

    assert [w["payment_intent_id"] for w in ledger.writes] == ["pi_2"]
    assert (summary.checked, summary.errors, summary.corrected) == (2, 1, 1)


def test_a_database_failure_on_one_row_does_not_stop_the_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledger = _Ledger(monkeypatch, [_charge(1), _charge(2)], fail_on="pi_1")
    _install_stripe(
        monkeypatch,
        {"pi_1": (200, _intent("succeeded")), "pi_2": (200, _intent("succeeded"))},
    )

    summary = _sweep()

    assert [w["payment_intent_id"] for w in ledger.writes] == ["pi_2"]
    assert (summary.checked, summary.errors, summary.corrected) == (2, 1, 1)


def test_dry_run_writes_nothing_and_logs_the_transition(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    ledger = _Ledger(monkeypatch, [_charge(1)])
    _install_stripe(monkeypatch, {"pi_1": (200, _intent("succeeded"))})

    with caplog.at_level(logging.INFO, logger=sweep.logger.name):
        summary = _sweep(dry_run=True)

    assert ledger.writes == []
    assert summary.corrected == 1
    assert [r.getMessage() for r in caplog.records if r.name == sweep.logger.name] == [
        f"charge_sweep_would_apply schema={_SCHEMA} charge_id=charge-1 payment_intent=pi_1 "
        "pending->succeeded"
    ]


def test_rows_without_a_payment_id_are_counted_and_never_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _Ledger(monkeypatch, [], no_intent=2)
    seen = _install_stripe(monkeypatch, {})

    summary = _sweep()

    assert summary.skipped_no_intent == 2
    assert summary.checked == 0
    assert seen == []


def test_the_sweep_only_ever_reads_from_the_processor(monkeypatch: pytest.MonkeyPatch) -> None:
    _Ledger(monkeypatch, [_charge(1), _charge(2), _charge(3)])
    seen = _install_stripe(
        monkeypatch,
        {
            "pi_1": (200, _intent("succeeded")),
            "pi_2": (200, _intent("canceled")),
            "pi_3": (200, _intent("processing")),
        },
    )

    _sweep()

    assert len(seen) == 3
    assert {method for method, _ in seen} == {"GET"}


def test_a_row_a_late_event_settled_first_is_stale_not_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _Ledger(monkeypatch, [_charge(1)], outcome=ChargeOutcome.STALE)
    _install_stripe(monkeypatch, {"pi_1": (200, _intent("succeeded"))})

    summary = _sweep()

    assert (summary.stale, summary.corrected, summary.errors) == (1, 0, 0)


def test_a_row_gone_before_the_write_is_an_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _Ledger(monkeypatch, [_charge(1)], outcome=ChargeOutcome.NOT_FOUND)
    _install_stripe(monkeypatch, {"pi_1": (200, _intent("succeeded"))})

    with caplog.at_level(logging.ERROR):
        summary = _sweep()

    assert summary.errors == 1
    assert any("charge_sweep_row_vanished" in r.getMessage() for r in caplog.records)
    assert not any("charge_unreconciled" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(
    ("answer", "age", "stuck"),
    [
        ((200, _intent("processing")), timedelta(hours=25), 1),
        ((500, {"error": {}}), timedelta(hours=25), 1),
        ((200, _intent("processing")), timedelta(hours=23), 0),
        ((200, _intent("succeeded")), timedelta(hours=25), 0),
    ],
)
def test_a_row_still_pending_past_the_stuck_window_raises_the_alert_marker(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    answer: tuple[int, dict[str, Any]],
    age: timedelta,
    stuck: int,
) -> None:
    _Ledger(monkeypatch, [_charge(1, age=age)])
    _install_stripe(monkeypatch, {"pi_1": answer})

    with caplog.at_level(logging.ERROR):
        summary = _sweep()

    markers = [r.getMessage() for r in caplog.records if "charge_unreconciled" in r.getMessage()]
    assert summary.stuck == stuck
    assert len(markers) == stuck
    for marker in markers:
        assert "payment_intent=pi_1" in marker
        assert "type=sweep" in marker


def test_a_dry_run_over_an_old_backlog_raises_no_alert_for_a_row_it_would_settle(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _Ledger(monkeypatch, [_charge(1, age=timedelta(hours=25))])
    _install_stripe(monkeypatch, {"pi_1": (200, _intent("succeeded"))})

    with caplog.at_level(logging.ERROR):
        summary = _sweep(dry_run=True)

    assert (summary.corrected, summary.stuck) == (1, 0)
    assert not any("charge_unreconciled" in r.getMessage() for r in caplog.records)


def test_a_practice_on_an_unregistered_processor_is_an_error_not_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledger = _Ledger(monkeypatch, [_charge(1)])

    summary = sweep.sweep_practice_charges(
        schema_name=_SCHEMA,
        credentials=PaymentCredentials(secret_key=_KEY, processor="nobody"),
        now=_NOW,
        grace=timedelta(seconds=600),
        stuck_after=timedelta(hours=24),
        dry_run=False,
    )

    assert summary.errors == 1
    assert ledger.listed == []


# --- The job -----------------------------------------------------------------


def test_grace_below_the_request_ceiling_is_refused() -> None:
    parser = patient_charge_reconcile.build_parser()

    with pytest.raises(SystemExit):
        parser.parse_args(["--grace-seconds", "299"])
    assert parser.parse_args(["--grace-seconds", "300"]).grace_seconds == 300


class _Provider:
    def __init__(self, credentials: dict[str, PaymentCredentials | None]) -> None:
        self.credentials = credentials

    def credentials_for_practice(self, practice_id: str | None) -> PaymentCredentials | None:
        assert practice_id is not None
        return self.credentials[practice_id]


def test_the_job_sweeps_each_practice_with_its_own_credentials(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    other = PaymentCredentials(secret_key=_KEY, account_id="acct_other")
    calls: list[tuple[str, PaymentCredentials, bool]] = []
    clocks: set[tuple[datetime, timedelta, timedelta]] = set()

    def _sweep_one(**kwargs: Any) -> sweep.ChargeSweepSummary:
        calls.append((kwargs["schema_name"], kwargs["credentials"], kwargs["dry_run"]))
        clocks.add((kwargs["now"], kwargs["grace"], kwargs["stuck_after"]))
        if kwargs["schema_name"] == "practice_broken":
            raise RuntimeError("database went away")
        return sweep.ChargeSweepSummary(checked=1, corrected=1)

    monkeypatch.setattr(
        patient_charge_reconcile,
        "list_active_practice_registry",
        lambda _engine: [
            ("practice_a", "a"),
            ("practice_none", "none"),
            ("practice_broken", "broken"),
            ("practice_b", "b"),
        ],
    )
    monkeypatch.setattr(patient_charge_reconcile, "get_engine", lambda: None)
    monkeypatch.setattr(patient_charge_reconcile, "sweep_practice_charges", _sweep_one)

    with caplog.at_level(logging.INFO, logger=patient_charge_reconcile.logger.name):
        code = patient_charge_reconcile.run(
            [
                "--dry-run",
                "--as-of",
                "2026-12-20T09:30:00Z",
                "--grace-seconds",
                "900",
                "--stuck-after-seconds",
                "7200",
            ],
            provider=_Provider({"a": _CREDS, "none": None, "broken": _CREDS, "b": other}),
        )

    assert code == 0
    assert calls == [
        ("practice_a", _CREDS, True),
        ("practice_broken", _CREDS, True),
        ("practice_b", other, True),
    ]
    assert clocks == {
        (datetime(2026, 12, 20, 9, 30, tzinfo=UTC), timedelta(seconds=900), timedelta(hours=2))
    }
    done = [
        r.getMessage() for r in caplog.records if "patient_charge_reconcile_done" in r.getMessage()
    ]
    assert done == [
        "patient_charge_reconcile_done tenants=4 skipped_no_credentials=1 dry_run=True "
        "checked=2 corrected=2 still_pending=0 stale=0 skipped_no_intent=0 stuck=0 errors=1"
    ]


def test_the_job_fails_when_the_registry_cannot_be_read(monkeypatch: pytest.MonkeyPatch) -> None:
    def _broken(_engine: object) -> list[tuple[str, str]]:
        raise RuntimeError("no database")

    monkeypatch.setattr(patient_charge_reconcile, "get_engine", lambda: None)
    monkeypatch.setattr(patient_charge_reconcile, "list_active_practice_registry", _broken)

    assert patient_charge_reconcile.run([]) == 1
