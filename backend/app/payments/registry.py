# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which :class:`PaymentProcessor` answers to each processor kind.

The built-in Stripe and Authorize.Net processors are registered from the start. A deployment adds
its own with :func:`register_payment_processor` during startup, before the
first request, and names it from its credential provider.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .authorizenet import AuthorizeNetProcessor
from .stripe import StripeProcessor

if TYPE_CHECKING:
    from .processor import PaymentProcessor

_processors: dict[str, PaymentProcessor] = {}


def register_payment_processor(processor: PaymentProcessor) -> None:
    """Install ``processor`` under its ``kind``, replacing any already there."""
    _processors[processor.kind] = processor


def get_payment_processor(kind: str) -> PaymentProcessor | None:
    """The processor registered as ``kind``, or ``None``."""
    return _processors.get(kind)


register_payment_processor(StripeProcessor())
register_payment_processor(AuthorizeNetProcessor())
