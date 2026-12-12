# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Reconciling processor events against the charge ledger.

The machinery behind ``app.routes.payment_webhooks``: signature verification,
working out which practice schema an event belongs to, the guarded ledger
update, and the processed-event ledger that stops a redelivery re-applying
something already applied.

It lives beside the route rather than inside it for two reasons — the tenant
update is raw SQL, which route handlers do not do, and the outcome vocabulary
below is what the route's one interesting decision turns on.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, NamedTuple

from fastapi import HTTPException, status
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert

from ..db import (
    PLATFORM_SCHEMA,
    _validate_schema_name,
    create_standalone_session,
    get_engine,
)
from ..db.platform_models import PracticeRow, ProcessedPaymentEventRow
from .stripe_api import stripe_request

if TYPE_CHECKING:
    from ..settings import Settings

logger = logging.getLogger(__name__)

#: How far out of date a signature timestamp may be. Stripe's own libraries
#: default to five minutes; beyond that a delivery is a replay, not a retry.
SIGNATURE_TOLERANCE_SECONDS = 300

#: Metadata keys stamped on every PaymentIntent this application creates.
#: All three are opaque ids — nothing here names a client or carries clinical
#: content, and nothing outside this deployment can resolve them to anything.
METADATA_CHARGE_ID = "pablo_charge_id"
METADATA_USER_ID = "pablo_user_id"
METADATA_PRACTICE_ID = "pablo_practice_id"


class _Transition(NamedTuple):
    """Which row statuses an event may move, and which it must wait behind."""

    #: The row moves only from one of these.
    apply_from: tuple[str, ...]
    #: The row has not yet reached the state this event follows: the event
    #: proves the charge succeeded, but that event has not landed. Redeliver.
    early_from: tuple[str, ...] = ()


#: Keyed by event, not by the status it writes, because Stripe does not deliver
#: in order: a dispute can close before it opens, and a refund can land mid-
#: dispute. A status in neither tuple is the same or a later state than the
#: event's, so refusing it is the right answer and a redelivery would change
#: nothing. ``refunded`` and ``dispute_lost`` are never left, and a late part
#: refund does not move a row a full one already reached.
_TRANSITIONS: dict[str, _Transition] = {
    "payment_intent.succeeded": _Transition(("pending", "failed")),
    "payment_intent.payment_failed": _Transition(("pending",)),
    # From ``failed``: money came back either way, and the success that
    # follows is refused from ``refunded``, so the row ends where the money is.
    "charge.refunded": _Transition(
        ("succeeded", "failed", "refunded", "part_refunded", "disputed"), ("pending",)
    ),
    "charge.dispute.created": _Transition(("succeeded", "part_refunded"), ("pending", "failed")),
    # From ``succeeded`` too: the close can arrive before the open.
    "charge.dispute.closed": _Transition(("succeeded", "disputed"), ("pending", "failed")),
}

#: A dispute's terminal outcomes, which ``charge.dispute.closed`` writes to
#: ``status_detail``. A charge has one dispute, so a row carrying one has
#: already seen its dispute close and a late ``created`` must not reopen it.
_CLOSED_OUTCOMES = frozenset({"won", "warning_closed", "lost"})

#: The two dispute lifecycle events this receiver acts on. A Dispute is raised
#: by the cardholder's bank, never by a call this application makes, so Stripe
#: never copies our metadata onto it the way it does for a Charge — see
#: :func:`event_metadata`.
DISPUTE_EVENTS = frozenset({"charge.dispute.created", "charge.dispute.closed"})


# ---------------------------------------------------------------------------
# Signature verification
# ---------------------------------------------------------------------------


def _parse_signature_header(header: str) -> tuple[int | None, list[str]]:
    """Split ``t=…,v1=…,v1=…`` into ``(timestamp, [signatures])``.

    Returns ``(None, [])`` for anything unparseable, which the caller treats as
    an unverified request.
    """
    timestamp: int | None = None
    signatures: list[str] = []
    for part in header.split(","):
        key, _, value = part.strip().partition("=")
        if key == "t":
            try:
                timestamp = int(value)
            except ValueError:
                return None, []
        elif key == "v1":
            signatures.append(value)
    return timestamp, signatures


def _candidate_secrets(settings: Settings) -> list[str]:
    """The current and previous signing secrets, whichever are configured.

    Empty when neither is set, which rejects every request — the right failure
    mode for a deployment that has not configured the endpoint.
    """
    secrets = [
        settings.stripe_patient_billing_webhook_secret.get_secret_value(),
        settings.stripe_patient_billing_webhook_secret_previous.get_secret_value(),
    ]
    return [secret for secret in secrets if secret]


def verify_signature(
    payload: bytes,
    header: str,
    settings: Settings,
    *,
    now: float | None = None,
) -> bool:
    """Constant-time check of Stripe's ``Stripe-Signature`` over the raw body.

    The signed payload is ``"{t}.{raw_body}"`` under HMAC-SHA256. A plain
    ``==`` here would be a timing side-channel, so the comparison goes through
    :func:`hmac.compare_digest`.

    Every ``v1`` scheme in the header is checked against every configured
    secret, so a rotation window never drops a delivery. Returns ``False`` on a
    missing or malformed header, an out-of-tolerance timestamp, no configured
    secret, or no match.
    """
    if not header:
        return False

    timestamp, signatures = _parse_signature_header(header)
    if timestamp is None or not signatures:
        return False

    current = time.time() if now is None else now
    if abs(current - timestamp) > SIGNATURE_TOLERANCE_SECONDS:
        return False

    secrets = _candidate_secrets(settings)
    if not secrets:
        return False

    signed_payload = str(timestamp).encode() + b"." + payload
    for secret in secrets:
        expected = hmac.new(secret.encode(), signed_payload, hashlib.sha256).hexdigest()
        for candidate in signatures:
            if hmac.compare_digest(expected, candidate):
                return True
    return False


# ---------------------------------------------------------------------------
# Reading the event
# ---------------------------------------------------------------------------


def _dispute_payment_intent_id(obj: dict[str, Any]) -> str:
    """The PaymentIntent a Dispute event points at, or ``""`` if it has none.

    Events always deliver the Dispute unexpanded, and ``payment_intent`` is set
    on it whenever the disputed charge went through one, as every charge this
    application creates does.
    """
    payment_intent = obj.get("payment_intent")
    return payment_intent if isinstance(payment_intent, str) else ""


def extract_charge_fields(event_type: str, obj: dict[str, Any]) -> tuple[str, str | None, str]:
    """Return ``(new_status, status_detail, payment_intent_id)`` for an event.

    ``payment_intent.*`` events carry the PaymentIntent itself; a
    ``charge.refunded`` event carries a Charge, whose ``payment_intent`` field
    points back at the object the ledger row is keyed on. ``charge.dispute.*``
    events carry a Dispute, whose own ``payment_intent`` field does the same.
    """
    if event_type == "charge.dispute.created":
        # Contested, not returned — see the ``disputed`` status's docstring in
        # ``app.db.models``. ``reason`` is the cardholder's bank's own
        # classification (``fraudulent``, ``duplicate``, ...).
        reason = obj.get("reason")
        return "disputed", (str(reason) if reason else None), _dispute_payment_intent_id(obj)

    if event_type == "charge.dispute.closed":
        # ``status`` is the dispute's terminal state: ``lost`` is the only one
        # that moves money. Everything else — ``won``, or an inquiry
        # (``warning_closed``) that never became a real chargeback — leaves the
        # original payment standing.
        outcome = str(obj.get("status") or "")
        new_status = "dispute_lost" if outcome == "lost" else "succeeded"
        return new_status, (outcome or None), _dispute_payment_intent_id(obj)

    if event_type == "charge.refunded":
        # Partial and full refunds both land here; ``refunded`` is Stripe's own "all of it".
        # With no amount on the event there is nothing to keep, so it reads as all of it.
        part = extract_refunded_cents(event_type, obj) is not None and obj.get("refunded") is False
        new_status = "part_refunded" if part else "refunded"
        return new_status, None, str(obj.get("payment_intent") or "")

    if event_type == "payment_intent.succeeded":
        return "succeeded", None, str(obj.get("id") or "")

    error = obj.get("last_payment_error") or {}
    detail = error.get("decline_code") or error.get("code")
    return "failed", (str(detail) if detail else None), str(obj.get("id") or "")


def extract_refunded_cents(event_type: str, obj: dict[str, Any]) -> int | None:
    """The Charge's cumulative ``amount_refunded`` on a refund event, else ``None``."""
    refunded = obj.get("amount_refunded")
    if event_type != "charge.refunded" or not isinstance(refunded, int):
        return None
    return refunded


def event_metadata(event_type: str, obj: dict[str, Any]) -> dict[str, Any]:
    """Our metadata as the event carries it, or ``{}``.

    ``payment_intent.*`` and ``charge.refunded`` carry it on ``data.object``:
    Stripe copies a PaymentIntent's metadata onto every Charge it creates. A
    Dispute never has ours, and events deliver objects unexpanded, so its
    ``charge`` is a bare id; see :func:`fetch_payment_intent_metadata`.
    """
    if event_type in DISPUTE_EVENTS:
        return {}
    metadata = obj.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def fetch_payment_intent_metadata(
    payment_intent_id: str, account_id: str | None, settings: Settings
) -> dict[str, Any]:
    """Read our metadata off the PaymentIntent itself, for a dispute event.

    ``account_id`` is the event's ``account``, present when the charge was made
    on a connected account. Raises ``HTTPException(503)`` when the processor
    cannot answer, so the event stays unrecorded and is redelivered.
    """
    try:
        intent = stripe_request(
            "GET",
            f"/v1/payment_intents/{payment_intent_id}",
            secret_key=settings.stripe_secret_key.get_secret_value(),
            account_id=account_id,
        )
    except HTTPException:
        logger.warning("payment_intent_lookup_failed payment_intent=%s", payment_intent_id)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "could not look up the charge; please retry"
        ) from None
    metadata = intent.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def extract_balance_transaction(
    event_type: str, obj: dict[str, Any]
) -> tuple[int | None, int | None]:
    """Return ``(fee_cents, net_cents)`` from the charge's balance transaction.

    Stripe only inlines a balance transaction when the webhook endpoint is
    configured to expand it: ``data.object.latest_charge.balance_transaction``
    for a ``payment_intent.succeeded`` event, ``data.object.balance_transaction``
    for a ``charge.refunded`` one (its ``data.object`` already is the Charge).
    Absent that configuration — or when the payment method settles its balance
    transaction after the charge succeeds, as some legitimately do — both come
    back ``None``, which the caller must leave the existing column alone for
    rather than treat as zero.
    """
    charge: Any = obj
    if event_type == "payment_intent.succeeded":
        charge = obj.get("latest_charge")
    if not isinstance(charge, dict):
        return None, None

    balance_transaction = charge.get("balance_transaction")
    if not isinstance(balance_transaction, dict):
        return None, None

    fee = balance_transaction.get("fee")
    net = balance_transaction.get("net")
    fee_cents = fee if isinstance(fee, int) else None
    net_cents = net if isinstance(net, int) else None
    return fee_cents, net_cents


# ---------------------------------------------------------------------------
# Tenant resolution
# ---------------------------------------------------------------------------


def resolve_practice_schema(practice_id: str | None) -> tuple[str | None, str] | None:
    """Map the event's practice id to ``(practice_id, schema_name)``.

    The charge route stamps its own practice id onto every PaymentIntent it
    creates, and Stripe hands it back on the event. That is the only usable
    answer here: the endpoint is reachable by anyone, the event body is the
    only thing that says which practice a payment belongs to, and a signature
    over the whole body is what makes it trustworthy. The id itself is an
    internal uuid — it names no person and resolves to nothing outside this
    deployment — so putting it in processor metadata discloses nothing.

    A deployment running a single practice has no practice registry to key on
    and stamps no id; those events resolve to the default schema.

    ``None`` means the event cannot be placed: it named a practice this
    deployment does not have (or has deactivated). The caller acknowledges it
    rather than making the processor retry something no retry can fix.
    """
    if practice_id is None:
        # No practice on the event, and nothing to fall back to: every
        # deployment runs a real practice schema, so there is no "the one
        # schema" to guess at. The caller acknowledges rather than retrying.
        return None

    with create_standalone_session() as db:
        practice = db.get(PracticeRow, practice_id)
        if practice is None or not practice.is_active or practice.deleted_at is not None:
            return None
        return practice.id, practice.schema_name


# ---------------------------------------------------------------------------
# Applying the outcome
# ---------------------------------------------------------------------------


class ChargeOutcome(StrEnum):
    """Why the ledger write ended where it did — the input to the dedupe call.

    A bare row count cannot carry this distinction, and the distinction is the
    whole point: three of these mean "handled, stop retrying" and one means "we
    failed, please redeliver".
    """

    #: The ledger row moved. Handled.
    APPLIED = "applied"
    #: A row exists, but it is already at the same or a later state than the
    #: event's: a late duplicate, or an event overtaken by a later one.
    #: Correct behaviour, not a failure: handled.
    STALE = "stale"
    #: A row exists, but it has not yet reached the state the event follows
    #: (a refund or dispute ahead of the success). Not handled: redeliver.
    EARLY = "early"
    #: Not one of this application's charges at all. The practice took this
    #: money some other way through its own Stripe account — a dashboard
    #: charge, a payment link, an invoice — so there is no ledger row and never
    #: was one. Ordinary traffic, and handled.
    FOREIGN = "foreign"
    #: The event carried our metadata and no ledger row matched. A genuine
    #: anomaly, not routine traffic: alert and ask for a redelivery.
    NOT_FOUND = "not_found"


class ChargeApply(NamedTuple):
    """The ledger write's result: what happened, and whether the row we touched
    was created by the clinician the event named."""

    outcome: ChargeOutcome
    #: The row's real ``created_by_user_id`` when it differs from the id we
    #: armed with; ``None`` when they agree or nothing was written. Never a
    #: reason to withhold the write — see :func:`apply_charge_outcome`.
    attributed_to: str | None = None


def apply_charge_outcome(  # noqa: PLR0913 — keyword-only outcome fields, not a call-site burden
    *,
    schema_name: str,
    event_type: str,
    payment_intent_id: str,
    new_status: str,
    status_detail: str | None,
    acting_user_id: str,
    fee_cents: int | None = None,
    net_cents: int | None = None,
    refunded_cents: int | None = None,
) -> ChargeApply:
    """Update the practice's ledger row for ``payment_intent_id``.

    The schema is bound explicitly (no request, so no middleware) and
    ``app.current_user_id`` is armed from the event metadata so the row policy
    admits the write.

    **The event-supplied user id is a lookup key, never an authority.** It
    cannot choose the row: that is pinned by the PaymentIntent id and the
    practice id the processor signed. It can only fail the row policy, giving
    ``NOT_FOUND``. The UPDATE returns ``created_by_user_id`` and the caller
    compares it: a mismatch still writes and still records — the ledger is
    correct either way — but is logged to alert on.

    That comparison costs nothing today (this path writes no audit rows). It
    exists so a future audit write here cannot silently attribute the action
    to whatever the event claimed.

    Status is read ``FOR UPDATE`` before writing, because zero rows updated
    has two meanings a row count cannot separate: no such row (an anomaly —
    the event carried our metadata) and the status guard refusing a stale
    transition (correct, must not retry). ``FOR UPDATE`` also stops a
    concurrent redelivery slipping between the check and the act.

    ``fee_cents``/``net_cents`` are written through ``COALESCE`` against the
    row's current value rather than overwritten outright: most events that
    reach this function carry neither (a dispute closing has nothing to say
    about the fee), and a bare overwrite would blow away a fee already
    recorded from an earlier event. ``refunded_cents`` is cumulative, so it only
    grows: a part refund delivered after a later one changes nothing.
    """
    _validate_schema_name(schema_name)
    engine = get_engine()
    transition = _TRANSITIONS[event_type]
    allowed = transition.apply_from

    with engine.begin() as conn:
        # Signature-verified callback: schema validated by
        # _validate_schema_name(), never taken from the request path.
        # nosemgrep
        conn.execute(text(f"SET search_path = {schema_name}, {PLATFORM_SCHEMA}, public"))
        conn.execute(
            text("SELECT set_config('app.current_user_id', :uid, true)"),
            {"uid": acting_user_id},
        )
        current = conn.execute(
            text(
                """
                SELECT status, status_detail FROM patient_charges
                 WHERE stripe_payment_intent_id = :pi
                   FOR UPDATE
                """
            ),
            {"pi": payment_intent_id},
        ).first()

        if current is None:
            return ChargeApply(ChargeOutcome.NOT_FOUND)
        prior_status, prior_detail = current
        if prior_status in transition.early_from:
            return ChargeApply(ChargeOutcome.EARLY)
        reopens = event_type == "charge.dispute.created" and prior_detail in _CLOSED_OUTCOMES
        unrefunds = prior_status == "refunded" and new_status == "part_refunded"
        if prior_status not in allowed or reopens or unrefunds:
            return ChargeApply(ChargeOutcome.STALE)

        updated = conn.execute(
            text(
                """
                UPDATE patient_charges
                   SET status = :new_status,
                       status_detail = :status_detail,
                       fee_cents = COALESCE(:fee_cents, fee_cents),
                       net_cents = COALESCE(:net_cents, net_cents),
                       refunded_cents = LEAST(amount_cents, GREATEST(
                           refunded_cents, COALESCE(:refunded_cents, refunded_cents))),
                       updated_at = :now
                 WHERE stripe_payment_intent_id = :pi
                   AND status = ANY(:allowed)
             RETURNING created_by_user_id
                """
            ),
            {
                "new_status": new_status,
                "status_detail": status_detail,
                "fee_cents": fee_cents,
                "net_cents": net_cents,
                "refunded_cents": refunded_cents,
                "now": datetime.now(UTC),
                "pi": payment_intent_id,
                "allowed": list(allowed),
            },
        ).first()

        # The row was there and the guard admitted it a statement ago, under
        # FOR UPDATE — so nothing coming back is not a stale transition, it is
        # an anomaly. Fail toward a retry rather than record it as handled.
        if updated is None:
            return ChargeApply(ChargeOutcome.NOT_FOUND)

        owner = str(updated[0])
        mismatch = owner if owner != acting_user_id else None
        return ChargeApply(ChargeOutcome.APPLIED, mismatch)


# ---------------------------------------------------------------------------
# The processed-event ledger
# ---------------------------------------------------------------------------


def event_already_processed(event_id: str) -> bool:
    """Has this event already been handled?

    A fast path, NOT the correctness boundary. This read and the insert in
    :func:`record_processed_event` are two statements in two transactions, so
    two simultaneous deliveries of one event both see ``False`` here. What
    actually enforces exactly-once is the primary key on the dedupe table,
    and — for the ledger row itself — the ``SELECT ... FOR UPDATE`` in
    :func:`apply_charge_outcome`.
    """
    with create_standalone_session() as db:
        return db.get(ProcessedPaymentEventRow, event_id) is not None


def record_processed_event(
    *, event_id: str, event_type: str, practice_id: str | None, created: object
) -> None:
    """Mark an event handled so redeliveries short-circuit.

    Call this only once the event has genuinely been dealt with — applied, or
    deliberately determined to be none of this application's business.
    Recording an event we failed to reconcile spends the processor's redelivery
    on nothing and strands the ledger row.

    **Tolerant of the row already being there, on purpose.** Two simultaneous
    deliveries of one event both pass the dedupe read above, and both reach
    here; the primary key lets exactly one insert. The loser has nothing left
    to do — the winner applied the outcome and recorded the event — so it
    records nothing and returns, and its delivery answers with the same
    success. Raising instead would turn a race whose outcome is already
    correct into an unhandled 500 and a wasted redelivery.

    ``ON CONFLICT DO NOTHING`` rather than a second read: a read would be the
    same check-then-act one statement lower down. The database decides, once.

    Note this does NOT weaken the guarantee. A row here still means the event
    was dealt with exactly once, because whoever inserted it is whoever
    applied it.
    """
    with create_standalone_session() as db:
        db.execute(
            insert(ProcessedPaymentEventRow)
            .values(
                event_id=event_id,
                event_type=event_type,
                practice_id=practice_id,
                event_created_at=(
                    datetime.fromtimestamp(created, tz=UTC) if isinstance(created, int) else None
                ),
                processed_at=datetime.now(UTC),
            )
            .on_conflict_do_nothing(index_elements=["event_id"])
        )
        db.commit()


def log_unreconciled(
    *,
    event_id: str,
    event_type: str,
    payment_intent_id: str,
    reason: str,
) -> None:
    """Log a charge that could not be reconciled, loudly enough to alert on.

    A ledger row stuck at ``pending`` while the processor holds a completed
    payment is quiet by nature — nothing downstream notices, the practice
    simply believes it was not paid — so this line is the only signal. Alert on
    ``charge_unreconciled``.

    Processor ids and a fixed reason string only: no client identifier, no
    amount, no name.
    """
    logger.error(
        "charge_unreconciled: payment event matched no ledger row "
        "event=%s type=%s payment_intent=%s reason=%s",
        event_id,
        event_type,
        payment_intent_id,
        reason,
    )
