# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Giving the application fee back when a charge is refunded.

A refund the practice issues, in its own dashboard or anywhere else, returns
the client's money but not the deployment's application fee: Stripe leaves the
fee with whoever charged it until that account refunds it. This returns the
share of the fee that matches the share of the charge refunded.

The amount comes from state, never from the event. Each call compares the fee
that should have been returned by now with what Stripe says was returned, and
refunds only the difference. A redelivery, a second partial refund, or a fee
Stripe already returned on its own all end up with the right total.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status

from .stripe_api import stripe_request

if TYPE_CHECKING:
    from ..settings import Settings

logger = logging.getLogger(__name__)


def fee_owed_back(fee_cents: int, charge_cents: int, refunded_cents: int) -> int:
    """The part of the fee matching the part of the charge refunded, rounded half up."""
    if charge_cents <= 0:
        return 0
    refunded_cents = min(refunded_cents, charge_cents)
    return (fee_cents * refunded_cents * 2 + charge_cents) // (charge_cents * 2)


def refund_application_fee(event_type: str, charge: dict[str, Any], settings: Settings) -> int:
    """Return the application fee owed back on a refunded charge; the cents refunded now.

    Only a ``charge.refunded`` event whose Charge carries an application fee
    owes anything. Raises ``HTTPException(503)`` when Stripe cannot be reached,
    so the webhook leaves the event unrecorded and Stripe redelivers it.
    """
    fee_id = charge.get("application_fee")
    if event_type != "charge.refunded" or not isinstance(fee_id, str) or not fee_id:
        return 0
    try:
        return _refund(fee_id, charge, settings.stripe_secret_key.get_secret_value())
    except HTTPException:
        logger.warning("application_fee_refund_failed fee=%s", fee_id)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "could not refund the fee; please retry"
        ) from None


def _refund(fee_id: str, charge: dict[str, Any], secret_key: str) -> int:
    # The fee is the platform's object, so no Stripe-Account header.
    fee = stripe_request("GET", f"/v1/application_fees/{fee_id}", secret_key=secret_key)
    owed = fee_owed_back(
        int(fee.get("amount") or 0),
        int(charge.get("amount") or 0),
        int(charge.get("amount_refunded") or 0),
    )
    to_refund = owed - int(fee.get("amount_refunded") or 0)
    if to_refund <= 0:
        return 0

    stripe_request(
        "POST",
        f"/v1/application_fees/{fee_id}/refunds",
        secret_key=secret_key,
        data={"amount": to_refund},
        # Keyed on the total owed back, so two deliveries of the same refund
        # collapse into one fee refund.
        idempotency_key=f"application-fee-refund:{fee_id}:{owed}",
    )
    logger.info("application_fee_refunded fee=%s", fee_id)
    return to_refund
