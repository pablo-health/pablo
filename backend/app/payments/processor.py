# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The card processor a practice's client payments run on.

The routes, the charge path and the payment webhook reach a processor only
through :class:`PaymentProcessor` and the plain values below. Request shapes,
event shapes and the API client live in the processor's adapter
(``app.payments.stripe`` and ``app.payments.authorizenet``), and nothing outside
an adapter imports it. Which processor a practice uses is ``PaymentCredentials.processor``,
so it is configurable per practice by the deployment's credential provider.

Ids a processor hands back (customer, saved card, payment) are opaque strings
here: the engine stores them and passes them back, and never reads them.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from ..settings import Settings
    from .provider import PaymentCredentials

#: The processor a practice uses unless its credential provider names another.
DEFAULT_PROCESSOR = "stripe"


class PaymentEventKind(StrEnum):
    """What a processor event means for one of this application's charges."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REFUNDED = "refunded"
    DISPUTE_OPENED = "dispute_opened"
    DISPUTE_CLOSED = "dispute_closed"


@dataclass(frozen=True, slots=True)
class CardSetup:
    """A card-setup attempt as the processor reports it.

    ``payment_method_id`` is set only once the setup has succeeded.
    """

    customer_id: str | None
    payment_method_id: str | None


@dataclass(frozen=True, slots=True)
class CardDetails:
    """The display fields of a saved card, read from the processor."""

    brand: str | None
    last4: str | None
    exp_month: int | None
    exp_year: int | None


@dataclass(frozen=True, slots=True)
class ChargeRequest:
    """One off-session charge of a saved card.

    ``metadata`` is the engine's opaque ids, which the processor must hand back
    on every event about this charge. ``idempotency_key`` comes from the ledger
    row, so a retried request cannot charge twice.
    """

    amount_cents: int
    currency: str
    customer_id: str
    payment_method_id: str
    metadata: Mapping[str, str]
    application_fee_cents: int
    idempotency_key: str


@dataclass(frozen=True, slots=True)
class ChargeAttempt:
    """How a confirm ended. A decline is an outcome, not an error."""

    succeeded: bool
    #: The processor's reason token on a failure (a decline code, or the
    #: payment's own status when it gave none). ``None`` on success.
    detail: str | None


@dataclass(frozen=True, slots=True)
class PaymentEvent:
    """A verified webhook delivery, read just far enough to route it.

    ``kind`` is ``None`` for an event this engine does not act on. ``body`` is
    the processor's own object and is read only by the adapter's methods.
    """

    event_id: str
    event_type: str
    kind: PaymentEventKind | None
    created: object
    body: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class LedgerUpdate:
    """What an event writes to the ledger row it belongs to."""

    #: The processor's payment id, which the ledger row is keyed on.
    payment_id: str
    new_status: str
    status_detail: str | None
    fee_cents: int | None
    net_cents: int | None


@dataclass(frozen=True, slots=True)
class DisputeDetails:
    """A dispute's plain values, for the deployment's dispute hooks."""

    dispute_id: str
    amount_cents: int | None
    currency: str | None
    reason: str | None
    evidence_due_by: datetime | None
    #: The closed dispute's outcome; ``None`` while it is open.
    outcome: str | None


class PaymentProcessor(Protocol):
    """A card processor, as the payments engine uses one.

    Every call that reaches the processor raises ``HTTPException(502)`` when it
    fails, except where a method says otherwise.
    """

    #: The key a practice's credentials name this processor by.
    kind: str

    # --- Saved cards --------------------------------------------------------

    def create_customer(
        self, credentials: PaymentCredentials, *, metadata: Mapping[str, str], idempotency_key: str
    ) -> str:
        """Create the client's customer record; return its id."""
        ...

    def start_card_setup(self, credentials: PaymentCredentials, *, customer_id: str) -> str:
        """Start collecting a card for off-session use; return the browser's setup handle."""
        ...

    def card_form_url(self, credentials: PaymentCredentials) -> str | None:
        """The script the browser loads to collect a card, when the UI cannot know it."""
        ...

    def read_card_setup(
        self, credentials: PaymentCredentials, setup_id: str, *, customer_id: str
    ) -> CardSetup:
        """Read back (or finish) a card setup the browser says it completed.

        ``customer_id`` is the client's customer the card is being saved to.
        """
        ...

    def read_card(self, credentials: PaymentCredentials, payment_method_id: str) -> CardDetails:
        """Read a saved card's display fields."""
        ...

    # --- Charges ------------------------------------------------------------

    def create_charge(self, credentials: PaymentCredentials, charge: ChargeRequest) -> str:
        """Create the payment unconfirmed, so no money moves; return its id."""
        ...

    def confirm_charge(
        self,
        credentials: PaymentCredentials,
        payment_id: str,
        charge: ChargeRequest,
        *,
        idempotency_key: str,
    ) -> ChargeAttempt:
        """Confirm the payment: the card is charged here, or declined.

        ``charge`` is the request :meth:`create_charge` was given, for a
        processor that sends the amount and card only at this step.
        """
        ...

    # --- Webhook events -----------------------------------------------------

    def verify_event(
        self,
        body: bytes,
        headers: Mapping[str, str],
        settings: Settings,
        *,
        credentials: PaymentCredentials | None = None,
    ) -> bool:
        """Check the delivery's signature over the raw body, in constant time.

        ``credentials`` are the practice's, when the signing key is its own.
        """
        ...

    def read_event(self, payload: dict[str, Any]) -> PaymentEvent:
        """Read a verified delivery's id, type and kind."""
        ...

    def load_event(
        self, event: PaymentEvent, credentials: PaymentCredentials | None
    ) -> PaymentEvent:
        """The event with whatever the processor holds about it but did not deliver.

        Called after dedupe; raises ``HTTPException(503)`` when the processor
        cannot be reached, so the delivery is retried.
        """
        ...

    def ledger_update(self, event: PaymentEvent) -> LedgerUpdate:
        """What a handled event writes to its ledger row."""
        ...

    def event_metadata(self, event: PaymentEvent, settings: Settings) -> dict[str, Any]:
        """The engine's metadata for the event's charge, or ``{}`` if it has none.

        May ask the processor; raises ``HTTPException(503)`` when it cannot.
        """
        ...

    def return_platform_fee(self, event: PaymentEvent, settings: Settings) -> int:
        """Return the deployment's fee share owed back on a refund; the cents returned.

        Raises ``HTTPException(503)`` when the processor cannot be reached.
        """
        ...

    def dispute_details(self, event: PaymentEvent) -> DisputeDetails:
        """The dispute a ``DISPUTE_*`` event is about."""
        ...
