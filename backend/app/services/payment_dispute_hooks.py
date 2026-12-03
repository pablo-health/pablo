# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Deployment-configurable processing when a client disputes a card charge.

A dispute has an evidence deadline, and the processor's own email about it is
easy to miss. A deployment that wants someone told registers a callback here;
**the default is no callbacks at all**, and the engine itself sends nothing.

The payment webhook dispatches one event per processed dispute event, only
when the ledger row actually moved, and after the response. The rules are the
other hook seams' (:mod:`app.services.refill_request_hooks`):

* Plain values, never a session or an ORM row.
* A raising callback changes neither the webhook's answer nor the ledger.
* Nothing person-shaped in the event, and the failure log names only the
  ledger row and the callback's type.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from datetime import datetime

logger = logging.getLogger(__name__)

PaymentDisputeEventKind = Literal["opened", "closed"]


@dataclass(frozen=True)
class PaymentDisputeEvent:
    """A dispute opening or closing on one of this app's charges.

    ``charge_id`` is the ledger row (``patient_charges.id``). ``reason`` is the
    processor's category (``fraudulent``, ``product_not_received``, ...).
    ``outcome`` is set only on ``closed`` (``won``, ``lost``,
    ``warning_closed``, ...).
    """

    kind: PaymentDisputeEventKind
    practice_id: str | None
    practice_schema: str
    charge_id: str
    dispute_id: str
    payment_intent_id: str
    amount_cents: int | None
    currency: str | None
    reason: str | None
    evidence_due_by: datetime | None
    outcome: str | None = None


class PaymentDisputeHook(Protocol):
    """A callback invoked once per event, after the webhook has answered."""

    def __call__(self, event: PaymentDisputeEvent, /) -> None:
        """Handle one event. Must not assume a request, a tenant context or a session."""


_hooks: list[PaymentDisputeHook] = []


def register_payment_dispute_hook(hook: PaymentDisputeHook) -> None:
    """Add *hook*. Call during startup; callbacks run in registration order."""
    _hooks.append(hook)


def clear_payment_dispute_hooks() -> None:
    """Drop every registered callback. For test isolation."""
    _hooks.clear()


def dispatch_payment_dispute_event(event: PaymentDisputeEvent) -> None:
    """Hand *event* to every registered callback, surviving each one."""
    for hook in tuple(_hooks):
        try:
            hook(event)
        except Exception:
            # No traceback: one built from the event can carry the amount.
            logger.warning(
                "payment dispute hook failed: hook=%s kind=%s charge_id=%s",
                type(hook).__name__,
                event.kind,
                event.charge_id,
            )
