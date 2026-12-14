# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Card-processor webhook receiver — charge outcomes.

The route is processor-neutral: the processor it is mounted for
verifies a delivery and says what it means, and this module applies it to the
ledger. The events below are the built-in Stripe processor's.

The charge route updates its ledger row from the synchronous PaymentIntent
response, so on the happy path this is a confirmation. It exists for what
that response cannot cover:

* ``payment_intent.succeeded`` — completed after our HTTP call gave up. The
  row is still ``pending`` and only Stripe knows.
* ``payment_intent.payment_failed`` — same, with the decline code.
* ``charge.refunded`` — a refund the practice issued in its own dashboard.
  This app never initiates refunds, so this event is the only way the ledger
  learns of one. Partial or full both flip the row to ``refunded``; exact
  amounts live at the processor. A charge that carried an application fee
  gets the matching share of the fee back (``app.payments.stripe.fee_refund``).
* ``charge.dispute.created`` / ``charge.dispute.closed`` — a chargeback. Not
  a refund: nothing has moved, so the row goes ``disputed``, and closing
  resolves to ``succeeded`` (won) or ``dispute_lost``. Evidence and
  deadlines stay Stripe's; this only keeps the status honest.

**Fees.** ``succeeded`` and ``refunded`` carry the balance transaction when
the endpoint is configured to expand it, and ``fee``/``net`` are read off it.
Both stay NULL until then — some payment methods settle the balance
transaction after the charge, so ``succeeded`` with an unknown fee is real
and is never treated as a zero fee.

**Auth.** The processor signs the raw body, and ``PaymentProcessor.verify_event``
checks it in constant time before the body is parsed. Missing or bad
signature is 401, a non-object body is 400. The rest is 200, bar the 503s
below — Stripe retries non-2xx, and a retry loop over an unhandleable event
eventually gets the endpoint disabled, taking the real charges down with it.

**Idempotency.** Handled events are recorded in
``platform.processed_payment_events`` so a redelivery short-circuits before
any practice schema is touched.

Recording an event promises Stripe may stop redelivering, and redelivery is
this endpoint's only retry. So the row is written when the ledger moved
(APPLIED), when the status guard correctly refused a stale delivery (STALE —
a retry could only refuse again), and when the charge was never ours
(FOREIGN — no redelivery changes that).

NOT_FOUND is one of two cases deliberately left unrecorded: the event carried our
metadata, so the charge IS ours, and the ledger write still matched nothing.
Stripe holds a completed payment while the ledger says ``pending`` and the
practice concludes it was not paid. So: no dedupe row, 503 to buy another
redelivery, and ``charge_unreconciled`` at error level to alert on.

EARLY is the other: a refund or dispute arrived before the success it follows,
so the row is still ``pending`` or ``failed``. Applying it would skip the
success, and refusing it for good would lose the event. So: no
dedupe row, 503 for a redelivery, and ``payment_webhook_early`` at warning
level. Stripe's ordering makes this ordinary traffic, not an alert.

**Is the charge ours?** Usually not. A practice takes money outside this app
— manual charges, payment links, invoices — and every one emits
``payment_intent.succeeded`` on the same account. Ordinary traffic, and it
must cost a 200.

The discriminator is our own metadata: the charge route stamps the ledger row
id, clinician and practice onto every PaymentIntent, and Stripe copies that
onto the Charge. That includes ``charge.refunded``, which delivers a Charge
rather than a PaymentIntent — verified against Stripe test mode to carry the
metadata verbatim. No metadata means the practice's own charge: record, 200.

Disputes are the exception. The bank raises them, so a Dispute never carries
our metadata, and events deliver objects unexpanded: the route reads it off the
disputed PaymentIntent with one processor call. A dispute that moved the ledger
is then handed to ``app.services.payment_dispute_hooks``.

Logs carry the event id, our charge id and a status token. Never a client
identifier, an amount, or a name.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status

from ..auth.route_security import truly_public
from ..payments.processor import DEFAULT_PROCESSOR, PaymentEventKind
from ..payments.provider import get_payment_credential_provider
from ..payments.reconcile import (
    METADATA_CHARGE_ID,
    METADATA_PRACTICE_ID,
    METADATA_USER_ID,
    ChargeApply,
    ChargeOutcome,
    apply_charge_outcome,
    event_already_processed,
    log_unreconciled,
    record_processed_event,
    resolve_practice_schema,
)
from ..payments.registry import get_payment_processor
from ..services.payment_dispute_hooks import (
    PaymentDisputeEvent,
    dispatch_payment_dispute_event,
)
from ..settings import get_settings

if TYPE_CHECKING:
    from ..payments.processor import PaymentEvent, PaymentProcessor
    from ..payments.provider import PaymentCredentials

logger = logging.getLogger(__name__)

router = APIRouter(tags=["payment-webhooks"])

#: One path per processor kind. Every public route is listed by its path in
#: the route audits, so a processor's endpoint is added there by name.
PAYMENT_WEBHOOK_PATH = "/api/webhooks/payments/stripe"
#: Each practice has its own gateway account and Signature Key, so the path
#: names the practice whose key verifies the delivery.
AUTHORIZENET_WEBHOOK_PATH = "/api/webhooks/payments/authorizenet/{practice_id}"
_AUTHORIZENET = "authorizenet"

_DISPUTE_KINDS = frozenset({PaymentEventKind.DISPUTE_OPENED, PaymentEventKind.DISPUTE_CLOSED})


@router.post(PAYMENT_WEBHOOK_PATH, dependencies=[Depends(truly_public)])
async def payment_webhook(request: Request, background_tasks: BackgroundTasks) -> dict[str, str]:
    """Receive card-payment events and reconcile the charge ledger.

    Public by necessity — the processor cannot hold a session — and
    authenticated by the signature over the request body instead.
    """
    processor = get_payment_processor(DEFAULT_PROCESSOR)
    if processor is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return await receive_payment_event(processor, request, background_tasks)


@router.post(AUTHORIZENET_WEBHOOK_PATH, dependencies=[Depends(truly_public)])
async def authorizenet_payment_webhook(
    practice_id: str, request: Request, background_tasks: BackgroundTasks
) -> dict[str, str]:
    """Receive one practice's Authorize.Net events.

    An unknown practice, or one not on Authorize.Net, gets the same 401 as a
    bad signature, so the path cannot be used to find out which practices exist.
    """
    processor = get_payment_processor(_AUTHORIZENET)
    credentials = None
    if processor is not None and resolve_practice_schema(practice_id) is not None:
        credentials = get_payment_credential_provider().credentials_for_practice(practice_id)
    if processor is None or credentials is None or credentials.processor != _AUTHORIZENET:
        logger.warning("payment_webhook_signature_invalid processor=%s", _AUTHORIZENET)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid webhook signature")
    return await receive_payment_event(
        processor, request, background_tasks, credentials=credentials, practice_id=practice_id
    )


async def receive_payment_event(
    processor: PaymentProcessor,
    request: Request,
    background_tasks: BackgroundTasks,
    *,
    credentials: PaymentCredentials | None = None,
    practice_id: str | None = None,
) -> dict[str, str]:
    """Verify, dedupe and apply one delivery from ``processor``.

    ``credentials`` and ``practice_id`` are given when the endpoint is one
    practice's: an event naming another practice is then not ours.
    """
    settings = get_settings()
    body = await request.body()

    if not processor.verify_event(body, request.headers, settings, credentials=credentials):
        logger.warning(
            "payment_webhook_signature_invalid processor=%s body_len=%d",
            processor.kind,
            len(body),
        )
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid webhook signature")

    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        logger.warning("payment_webhook_bad_json err=%s", exc)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid JSON") from None
    if not isinstance(payload, dict):
        logger.warning("payment_webhook_payload_not_object")
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "expected JSON object")

    event = processor.read_event(payload)
    event_id, event_type, kind = event.event_id, event.event_type, event.kind
    if not event_id:
        logger.info("payment_webhook_unusable event_type=%s", event_type)
        return {"status": "ok"}

    if kind is None:
        logger.info("payment_webhook_unhandled event=%s type=%s", event_id, event_type)
        return {"status": "ok"}

    # Dedupe BEFORE any practice write: a redelivery of an event already
    # applied is a no-op.
    if event_already_processed(event_id):
        logger.info("payment_webhook_duplicate event=%s type=%s", event_id, event_type)
        return {"status": "ok", "deduped": "true"}

    if event.body is None:
        logger.warning("payment_webhook_no_object event=%s type=%s", event_id, event_type)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "missing data.object")

    # Before anything is recorded: a 503 here gets the delivery retried.
    event = processor.load_event(event, credentials)
    update = processor.ledger_update(event)
    payment_intent_id = update.payment_id
    metadata = processor.event_metadata(event, settings)
    acting_user_id = str(metadata.get(METADATA_USER_ID) or "")
    charge_id = str(metadata.get(METADATA_CHARGE_ID) or "")
    event_practice_id = str(metadata.get(METADATA_PRACTICE_ID) or "") or None
    foreign = not payment_intent_id or not acting_user_id or not charge_id
    if practice_id is not None and event_practice_id not in (None, practice_id):
        logger.warning("payment_webhook_practice_mismatch event=%s", event_id)
        foreign = True

    # Is it ours? Absence of our metadata is the discriminator: the practice
    # took this money some other way through its own processor account, which
    # is ordinary traffic rather than an error.
    if foreign:
        logger.info("payment_webhook_foreign_charge event=%s type=%s", event_id, event_type)
        return _record_unplaced(event)

    # The fee is the platform's and needs no practice, so it is returned even
    # when the practice is no longer active. Before recording: a 503 retries.
    processor.return_platform_fee(event, settings)

    resolved = resolve_practice_schema(event_practice_id)
    if resolved is None:
        # A signed event naming a practice this deployment does not have (or
        # has deactivated). Nothing a redelivery could fix, so acknowledge and
        # record rather than retry forever.
        logger.info("payment_webhook_unknown_practice event=%s", event_id)
        return _record_unplaced(event)
    resolved_practice_id, schema_name = resolved

    applied: ChargeApply = apply_charge_outcome(
        schema_name=schema_name,
        kind=kind,
        processor_kind=processor.kind,
        payment_intent_id=payment_intent_id,
        new_status=update.new_status,
        status_detail=update.status_detail,
        acting_user_id=acting_user_id,
        fee_cents=update.fee_cents,
        net_cents=update.net_cents,
    )

    _check_outcome(applied, event_id, event_type, payment_intent_id)

    # APPLIED or STALE — both handled. A stale delivery found the row at the
    # same or a later state, so a retry could only reach the same answer;
    # recording is what stops the loop.
    record_processed_event(
        event_id=event_id,
        event_type=event_type,
        practice_id=resolved_practice_id,
        created=event.created,
    )
    logger.info(
        "payment_webhook_processed event=%s type=%s status=%s outcome=%s",
        event_id,
        event_type,
        update.new_status,
        applied.outcome.value,
    )
    if kind in _DISPUTE_KINDS and applied.outcome is ChargeOutcome.APPLIED:
        dispute = processor.dispute_details(event)
        background_tasks.add_task(
            dispatch_payment_dispute_event,
            PaymentDisputeEvent(
                kind="closed" if kind is PaymentEventKind.DISPUTE_CLOSED else "opened",
                practice_id=resolved_practice_id,
                practice_schema=schema_name,
                charge_id=charge_id,
                dispute_id=dispute.dispute_id,
                payment_intent_id=payment_intent_id,
                amount_cents=dispute.amount_cents,
                currency=dispute.currency,
                reason=dispute.reason,
                evidence_due_by=dispute.evidence_due_by,
                outcome=dispute.outcome,
            ),
        )
    return {"status": "ok"}


def _check_outcome(
    applied: ChargeApply, event_id: str, event_type: str, payment_intent_id: str
) -> None:
    """Raise 503 for an outcome that must be redelivered; alert on a mismatch."""
    if applied.outcome is ChargeOutcome.NOT_FOUND:
        # The event carried our metadata and still matched no ledger row. Do
        # NOT record it: the processor's redelivery is the only retry this
        # endpoint has, and spending it on a failure is how a completed payment
        # ends up sitting at ``pending`` indefinitely.
        log_unreconciled(
            event_id=event_id,
            event_type=event_type,
            payment_intent_id=payment_intent_id,
            reason="event carries our metadata but no ledger row matched",
        )
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "could not reconcile charge; please retry"
        )

    if applied.outcome is ChargeOutcome.EARLY:
        # A refund or dispute for a charge whose success has not landed yet.
        # Unrecorded, so the redelivery applies it once the row has caught up.
        logger.warning(
            "payment_webhook_early event=%s type=%s payment_intent=%s",
            event_id,
            event_type,
            payment_intent_id,
        )
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "charge not yet succeeded; please retry"
        )

    if applied.attributed_to is not None:
        # The row updated was created by a different clinician than the event
        # claimed. The write still stands and the event is still recorded — the
        # row was pinned by the signed PaymentIntent id inside a schema
        # resolved from the signed practice id, so the ledger outcome is
        # correct and a retry would change nothing — but the event's claim
        # about WHO disagreed with our own record, and that is worth waking
        # someone for.
        log_unreconciled(
            event_id=event_id,
            event_type=event_type,
            payment_intent_id=payment_intent_id,
            reason="event user id does not match the ledger row's creator",
        )


def _record_unplaced(event: PaymentEvent) -> dict[str, str]:
    """Record an event that belongs to no practice here, and acknowledge it."""
    record_processed_event(
        event_id=event.event_id,
        event_type=event.event_type,
        practice_id=None,
        created=event.created,
    )
    return {"status": "ok"}
