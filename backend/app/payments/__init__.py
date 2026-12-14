# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Self-pay card payments: a practice charging its own clients' cards.

* :mod:`app.payments.processor` — the interface every card processor
  implements, and the plain values it trades in. Read this first.
* :mod:`app.payments.registry` — which processor answers to each kind.
* :mod:`app.payments.provider` — the per-deployment configuration point that
  answers "which credentials, and which processor, does this practice charge
  with, and what application fee, if any, is taken from each charge".
* :mod:`app.payments.charge` — creating and confirming a charge.
* :mod:`app.payments.stripe` — the built-in processor. Outside it, only the
  registry imports it, and ``reconcile`` re-exports two of its functions.
* ``app.routes.patient_payments`` / ``app.routes.payment_webhooks`` — the API
  and the outcome receiver.

Nothing here holds money on a practice's behalf and nothing here ever sees a
card number: the browser posts the card straight to the processor and this
package stores an opaque payment-method id plus the brand/last4/expiry the UI
renders.
"""

from __future__ import annotations

from .processor import DEFAULT_PROCESSOR, PaymentProcessor
from .provider import (
    PaymentCredentialProvider,
    PaymentCredentials,
    SettingsPaymentCredentialProvider,
    get_payment_credential_provider,
    register_payment_credential_provider,
)
from .registry import get_payment_processor, register_payment_processor

__all__ = [
    "DEFAULT_PROCESSOR",
    "PaymentCredentialProvider",
    "PaymentCredentials",
    "PaymentProcessor",
    "SettingsPaymentCredentialProvider",
    "get_payment_credential_provider",
    "get_payment_processor",
    "register_payment_credential_provider",
    "register_payment_processor",
]
