# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The clearinghouse webhook: its signature contract and what it hands on.

Authentication is the bulk of it: a delivery with a missing, wrong, stale
or differently-bodied signature is 401 before the body is read; a body
that is not an event is 400; the vendor's ping is 200. The fan-out that
applies a transaction event across practices is exercised on fakes, with
the redelivery (same event id) proven a no-op.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import time
from typing import TYPE_CHECKING, Any

import pytest
from app.claims import fanout
from app.claims.clearinghouse import (
    ClearinghouseAccessDeniedError,
    ClearinghouseNotFoundError,
    ClearinghouseReportUnreadableError,
    ClearinghouseUnavailableError,
)
from app.claims.webhooks import WebhookEvent, parse_event, verify_signature
from app.routes import claim_webhooks
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from tests.claims_fixtures import USER_ID
from tests.claims_pipeline_fakes import (
    NOW,
    PipelineHarness,
    fixture,
    make_harness,
    restore_listeners,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator

# Deliberately not shaped like a real signing secret: these are only ever fed
# to hmac.new(), so any bytes do.
_SECRET = "webhook-signing-secret-for-tests"
_OLD_SECRET = "previous-webhook-signing-secret-for-tests"
_TRANSACTION = "7cfce085-f4af-43ce-aa36-5654d52efec0"


def _sign(
    body: bytes,
    secret: str = _SECRET,
    *,
    timestamp: int | None = None,
    message_id: str | None = None,
) -> dict[str, str]:
    stamp = int(time.time()) if timestamp is None else timestamp
    prefix = f"{message_id}.{stamp}." if message_id else f"{stamp}."
    digest = hmac.new(secret.encode(), prefix.encode() + body, hashlib.sha256).digest()
    headers = {
        "webhook-signature": "v1," + base64.b64encode(digest).decode(),
        "webhook-timestamp": str(stamp),
    }
    if message_id:
        headers["webhook-id"] = message_id
    return headers


def _event(**overrides: Any) -> bytes:
    payload = {**fixture("webhook_transaction_processed.json"), **overrides}
    return json.dumps(payload).encode()


# --- verify_signature -----------------------------------------------------------


def test_the_documented_form_verifies() -> None:
    body = _event()
    headers = _sign(body)
    assert verify_signature(
        body,
        signature_header=headers["webhook-signature"],
        timestamp_header=headers["webhook-timestamp"],
        message_id="msg_1",
        secrets=[_SECRET],
    )


def test_the_standard_webhooks_form_with_the_message_id_verifies() -> None:
    body = _event()
    headers = _sign(body, message_id="msg_1")
    assert verify_signature(
        body,
        signature_header=headers["webhook-signature"],
        timestamp_header=headers["webhook-timestamp"],
        message_id="msg_1",
        secrets=[_SECRET],
    )


def test_a_prefixed_base64_secret_is_decoded_before_signing() -> None:
    body = _event()
    raw_key = b"0123456789abcdef0123456789abcdef"
    digest = hmac.new(raw_key, b"1700000000." + body, hashlib.sha256).digest()
    presented = "v1," + base64.b64encode(digest).decode()
    secret = "whsec_" + base64.b64encode(raw_key).decode()
    assert verify_signature(
        body,
        signature_header=presented,
        timestamp_header="1700000000",
        message_id=None,
        secrets=[secret],
        now=1700000010,
    )


def test_several_signatures_in_the_header_are_all_tried() -> None:
    body = _event()
    good = _sign(body)["webhook-signature"]
    assert verify_signature(
        body,
        signature_header=f"v1,AAAA {good}",
        timestamp_header=str(int(time.time())),
        message_id=None,
        secrets=[_SECRET],
    )


@pytest.mark.parametrize(
    ("signature", "timestamp", "secrets", "now"),
    [
        (None, "1700000000", [_SECRET], 1700000000),
        ("v1,AAAA", None, [_SECRET], 1700000000),
        ("garbage", "1700000000", [_SECRET], 1700000000),
        ("v1,AAAA", "not-a-number", [_SECRET], 1700000000),
        ("v1,AAAA", "1700000000", [], 1700000000),
    ],
)
def test_malformed_or_unconfigured_is_refused(
    signature: str | None, timestamp: str | None, secrets: list[str], now: float
) -> None:
    assert not verify_signature(
        _event(),
        signature_header=signature,
        timestamp_header=timestamp,
        message_id=None,
        secrets=secrets,
        now=now,
    )


def test_a_stale_timestamp_is_refused_even_when_the_signature_is_right() -> None:
    body = _event()
    headers = _sign(body, timestamp=1700000000)
    assert not verify_signature(
        body,
        signature_header=headers["webhook-signature"],
        timestamp_header=headers["webhook-timestamp"],
        message_id=None,
        secrets=[_SECRET],
        now=1700000000 + 600,
    )


def test_parse_event_reads_the_transaction_reference() -> None:
    event = parse_event(json.loads(_event()))
    assert event == WebhookEvent(
        id="evt_a81659f1-16a5-9bec-03e1-0ba8ab5e9652",
        type="transaction.processed",
        transaction_id=_TRANSACTION,
    )
    assert parse_event({"type": "transaction.processed"}) is None
    assert parse_event(["not", "an", "object"]) is None
    assert parse_event({"id": "e", "type": "file.processed"}) == WebhookEvent(
        id="e", type="file.processed", transaction_id=None
    )


# --- the route ---------------------------------------------------------------------


class _Settings:
    def __init__(self, current: str = _SECRET, previous: str = "") -> None:
        self.clearinghouse_webhook_secret = SecretStr(current)
        self.clearinghouse_webhook_secret_previous = SecretStr(previous)


@pytest.fixture
def route(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    settings = _Settings()
    ingested: list[WebhookEvent] = []
    outcome: dict[str, Any] = {"value": "moved"}

    def ingest(event: WebhookEvent) -> str:
        ingested.append(event)
        if isinstance(outcome["value"], Exception):
            raise outcome["value"]
        return str(outcome["value"])

    monkeypatch.setattr(claim_webhooks, "get_settings", lambda: settings)
    monkeypatch.setattr(claim_webhooks, "ingest_transaction_event", ingest)
    app = FastAPI()
    app.include_router(claim_webhooks.router)
    return {
        "client": TestClient(app, raise_server_exceptions=False),
        "settings": settings,
        "ingested": ingested,
        "outcome": outcome,
    }


def _post(route: dict[str, Any], body: bytes, headers: dict[str, str]) -> Any:
    return route["client"].post(
        claim_webhooks.CLEARINGHOUSE_WEBHOOK_PATH, content=body, headers=headers
    )


def test_missing_signature_is_401(route: dict[str, Any]) -> None:
    assert _post(route, _event(), {}).status_code == 401
    assert route["ingested"] == []


def test_wrong_secret_is_401(route: dict[str, Any]) -> None:
    body = _event()
    assert _post(route, body, _sign(body, "some-other-secret")).status_code == 401


def test_a_signature_over_a_different_body_is_401(route: dict[str, Any]) -> None:
    headers = _sign(_event())
    assert _post(route, _event(id="evt_other"), headers).status_code == 401


def test_a_stale_timestamp_is_401(route: dict[str, Any]) -> None:
    body = _event()
    assert _post(route, body, _sign(body, timestamp=int(time.time()) - 900)).status_code == 401


def test_the_previous_secret_is_accepted_during_rotation(route: dict[str, Any]) -> None:
    route["settings"].clearinghouse_webhook_secret_previous = SecretStr(_OLD_SECRET)
    body = _event()
    assert _post(route, body, _sign(body, _OLD_SECRET)).status_code == 200


def test_an_unconfigured_secret_rejects_everything(route: dict[str, Any]) -> None:
    route["settings"].clearinghouse_webhook_secret = SecretStr("")
    body = _event()
    assert _post(route, body, _sign(body)).status_code == 401


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]", b'{"type": "transaction.processed"}'])
def test_a_malformed_body_is_400(route: dict[str, Any], body: bytes) -> None:
    assert _post(route, body, _sign(body)).status_code == 400
    assert route["ingested"] == []


def test_a_transaction_event_without_a_resource_is_400(route: dict[str, Any]) -> None:
    body = _event(resource={"type": "file", "id": "f-1"})
    assert _post(route, body, _sign(body)).status_code == 400


def test_the_vendors_ping_is_answered(route: dict[str, Any]) -> None:
    body = _event(type="event.ping", resource=None)
    response = _post(route, body, _sign(body))
    assert response.status_code == 200
    assert response.json()["outcome"] == "ping"
    assert route["ingested"] == []


def test_other_event_types_are_acknowledged_and_ignored(route: dict[str, Any]) -> None:
    body = _event(type="file.processed")
    response = _post(route, body, _sign(body))
    assert response.status_code == 200
    assert response.json()["outcome"] == "ignored"
    assert route["ingested"] == []


def test_a_transaction_event_is_handed_on_with_its_ids(route: dict[str, Any]) -> None:
    body = _event()
    response = _post(route, body, _sign(body, message_id="msg_1"))
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "outcome": "moved"}
    [event] = route["ingested"]
    assert event.id == "evt_a81659f1-16a5-9bec-03e1-0ba8ab5e9652"
    assert event.transaction_id == _TRANSACTION


def test_a_vendor_outage_asks_for_a_redelivery(route: dict[str, Any]) -> None:
    route["outcome"]["value"] = ClearinghouseUnavailableError("down")
    body = _event()
    assert _post(route, body, _sign(body)).status_code == 503


def _unreadable(cause: Exception) -> ClearinghouseReportUnreadableError:
    try:
        raise ClearinghouseReportUnreadableError("no report") from cause
    except ClearinghouseReportUnreadableError as exc:
        return exc


def test_a_refused_report_asks_for_a_redelivery_quietly(
    route: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    route["outcome"]["value"] = _unreadable(ClearinghouseAccessDeniedError("Forbidden"))
    body = _event()

    assert _post(route, body, _sign(body)).status_code == 503
    [record] = [r for r in caplog.records if "report_unreadable" in r.getMessage()]
    assert record.levelname == "WARNING"


def test_a_missing_report_asks_for_a_redelivery_loudly(
    route: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    route["outcome"]["value"] = _unreadable(ClearinghouseNotFoundError("not found"))
    body = _event()

    assert _post(route, body, _sign(body)).status_code == 503
    [record] = [r for r in caplog.records if "report_unreadable" in r.getMessage()]
    assert record.levelname == "ERROR"


# --- the fan-out over practices ------------------------------------------------------


#: Which tenant schemas a delivery opened. The receiver's whole job is to open
#: one; before the index it opened every practice until something matched.
OPENED: list[str] = []


@pytest.fixture
def practices(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[PipelineHarness]]:
    """Two practices on fakes, sharing one clearinghouse account as deployments do.

    The routing index is modelled rather than hardcoded: the practice that
    filed a control number is the practice whose repository holds the claim,
    which is exactly what ``platform.claim_routes`` records at filing time. So
    these tests assert the receiver opens the RIGHT practice, not that a stub
    was primed with the right answer.
    """
    harnesses = [make_harness(now=NOW, principal=USER_ID), make_harness(now=NOW, principal="b-1")]
    # One account serves every practice — the single webhook endpoint with its
    # single signing secret cannot describe anything else.
    harnesses[1].client = harnesses[0].client
    contexts = [
        fanout.PracticeContext(
            schema=f"practice_{i}",
            practice_id=f"p{i}",
            client=harness.client,
            user_ids=[harness.pipeline.principal_user_id],
        )
        for i, harness in enumerate(harnesses)
    ]
    by_schema = dict(zip([c.schema for c in contexts], harnesses, strict=True))
    current: dict[str, PipelineHarness] = {}
    OPENED.clear()

    @contextlib.contextmanager
    def tenant_db_session(schema: str, user_id: str) -> Iterator[object]:
        OPENED.append(schema)
        harness = by_schema[schema]
        assert user_id == harness.pipeline.principal_user_id
        current["harness"] = harness
        yield object()

    def route_for_control_numbers(numbers: Collection[str]) -> Any | None:
        from app.claims.routing import ClaimRoute

        for context, harness in zip(contexts, harnesses, strict=True):
            if any(harness.claims.get_by_control_number(n) is not None for n in numbers):
                return ClaimRoute(
                    practice_id=context.practice_id or "",
                    user_id=harness.pipeline.principal_user_id,
                    schema=context.schema,
                )
        return None

    monkeypatch.setattr(fanout, "_routing_client", lambda: harnesses[0].client)
    monkeypatch.setattr(fanout, "route_for_control_numbers", route_for_control_numbers)
    monkeypatch.setattr(fanout, "tenant_db_session", tenant_db_session)
    monkeypatch.setattr(fanout, "PostgresClaimRepository", lambda _s: current["harness"].claims)
    monkeypatch.setattr(
        fanout, "PostgresClaimReceiptRepository", lambda _s: current["harness"].receipts
    )
    monkeypatch.setattr(
        fanout, "PostgresPatientPaymentRepository", lambda _s: current["harness"].ledger
    )
    # Every harness registered its own recording listener; the last one wins,
    # so hand every practice the same one to assert against.
    for harness in harnesses:
        harness.listener = harnesses[-1].listener
    yield harnesses
    restore_listeners()


def test_the_practice_that_owns_the_transaction_applies_it(
    practices: list[PipelineHarness],
) -> None:
    first, second = practices
    created = second.add(state="submitted", submitted_at=NOW)
    transaction = second.client.acknowledge("payer_accepted", created.control_number)

    outcome = fanout.ingest_transaction_event(
        WebhookEvent(id="evt-1", type="transaction.processed", transaction_id=transaction)
    )

    assert outcome == "moved"
    assert second.get(created.id).state == "payer_accepted"
    assert first.receipts.list_for_claim(created.id) == []


def test_only_the_practice_that_filed_the_claim_is_opened(
    practices: list[PipelineHarness],
) -> None:
    """One lookup, one tenant — the practice that did not file it is never opened.

    This was a fan-out: open each practice in turn and ask whether any of its
    clinicians could see the claim. It had to be bounded to answer inside the
    vendor's timeout, so a practice past the bound was never asked at all and
    its claims silently stopped moving (PABLO-ffw8). Asserting that exactly one
    tenant is opened is asserting that bound cannot come back.
    """
    _first, second = practices
    created = second.add(state="submitted", submitted_at=NOW)
    transaction = second.client.acknowledge("payer_accepted", created.control_number)

    outcome = fanout.ingest_transaction_event(
        WebhookEvent(id="evt-1", type="transaction.processed", transaction_id=transaction)
    )

    assert outcome == "moved"
    assert OPENED == ["practice_1"]


def test_a_transaction_we_have_no_record_of_filing_opens_nothing(
    practices: list[PipelineHarness],
) -> None:
    """No index row, no tenant opened — deliberately, with nothing behind it.

    The old scan would have opened every practice to find out. Nothing bills
    through this yet, so there is no population of unindexed claims worth
    keeping that scan alive for.
    """
    first, _second = practices
    transaction = first.client.acknowledge("payer_accepted", "SOMEBODYELSE")

    outcome = fanout.ingest_transaction_event(
        WebhookEvent(id="evt-1", type="transaction.processed", transaction_id=transaction)
    )

    assert outcome == "unmatched"
    assert OPENED == []


def test_a_redelivery_is_a_no_op_with_no_second_transition(
    practices: list[PipelineHarness],
) -> None:
    first, _ = practices
    created = first.add(state="submitted", submitted_at=NOW)
    transaction = first.client.acknowledge("payer_rejected", created.control_number)
    event = WebhookEvent(id="evt-1", type="transaction.processed", transaction_id=transaction)

    assert fanout.ingest_transaction_event(event) == "moved"
    assert fanout.ingest_transaction_event(event) == "duplicate"

    assert first.get(created.id).state == "rejected"
    assert len(first.receipts.list_for_claim(created.id)) == 1
    assert first.listener.kinds() == ["rejected"]


def test_a_transaction_naming_no_claim_of_ours_is_unmatched(
    practices: list[PipelineHarness],
) -> None:
    first, _ = practices
    transaction = first.client.acknowledge("payer_accepted", "SOMEBODYELSE")

    outcome = fanout.ingest_transaction_event(
        WebhookEvent(id="evt-1", type="transaction.processed", transaction_id=transaction)
    )

    assert outcome == "unmatched"


def test_a_document_that_is_not_a_277_is_ignored(practices: list[PipelineHarness]) -> None:
    first, _ = practices
    transaction = first.client.filed("ANY")

    outcome = fanout.ingest_transaction_event(
        WebhookEvent(id="evt-1", type="transaction.processed", transaction_id=transaction)
    )

    assert outcome == "ignored"


def test_an_835_posts_the_remittance_immediately(practices: list[PipelineHarness]) -> None:
    """A claim reads paid off the webhook alone — no pipeline pass involved."""
    first, _ = practices
    created = first.add(state="payer_accepted")
    transaction = first.client.remit(created.control_number, paid_cents=created.total_charge_cents)

    outcome = fanout.ingest_transaction_event(
        WebhookEvent(id="evt-1", type="transaction.processed", transaction_id=transaction)
    )

    assert outcome == "moved"
    posted = first.get(created.id)
    assert posted.state == "paid"
    assert posted.total_paid_cents == created.total_charge_cents


def test_an_835_whose_report_is_refused_is_left_for_the_redelivery(
    practices: list[PipelineHarness],
) -> None:
    """A 403 on the report surfaces as unreadable (the route's 503), not as
    access-denied escaping the route as a 500; the redelivery then posts it."""
    first, _ = practices
    created = first.add(state="payer_accepted")
    transaction = first.client.remit(created.control_number, paid_cents=created.total_charge_cents)
    first.client.report_errors[transaction] = ClearinghouseAccessDeniedError("Forbidden")
    event = WebhookEvent(id="evt-1", type="transaction.processed", transaction_id=transaction)

    with pytest.raises(ClearinghouseReportUnreadableError):
        fanout.ingest_transaction_event(event)
    assert first.get(created.id).state == "payer_accepted"

    del first.client.report_errors[transaction]
    assert fanout.ingest_transaction_event(event) == "moved"
    assert first.get(created.id).state == "paid"


def test_an_835_redelivery_posts_nothing_twice(practices: list[PipelineHarness]) -> None:
    first, _ = practices
    created = first.add(state="payer_accepted")
    transaction = first.client.remit(created.control_number, paid_cents=created.total_charge_cents)
    event = WebhookEvent(id="evt-1", type="transaction.processed", transaction_id=transaction)

    assert fanout.ingest_transaction_event(event) == "moved"
    assert fanout.ingest_transaction_event(event) == "duplicate"

    assert first.get(created.id).total_paid_cents == created.total_charge_cents
    assert len(first.receipts.list_for_claim(created.id)) == 1


def test_an_835_bills_the_clients_share_to_their_ledger(
    practices: list[PipelineHarness],
) -> None:
    """The pass after the webhook no longer reads the claim, so this is the only billing."""
    first, second = practices
    created = first.add(state="payer_accepted", total_charge_cents=15000)
    transaction = first.client.remit(created.control_number, paid_cents=9000)
    report = fixture("835_report_partially_paid.json")
    paid = report["transactions"][0]["detailInfo"][0]["paymentInfo"][0]["claimPaymentInfo"]
    paid["patientControlNumber"] = created.control_number
    first.client.reports[transaction] = report

    outcome = fanout.ingest_transaction_event(
        WebhookEvent(id="evt-1", type="transaction.processed", transaction_id=transaction)
    )

    assert outcome == "moved"
    assert [(row["claim_id"], row["amount_cents"]) for row in first.ledger.rows] == [
        (created.id, 3000)
    ]
    assert second.ledger.rows == []
