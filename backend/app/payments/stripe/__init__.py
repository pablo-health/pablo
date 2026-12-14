# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The Stripe adapter: the only code in the engine that knows Stripe's API.

Everything else reaches it through :class:`StripeProcessor`, looked up by kind
from :mod:`app.payments.registry`.
"""

from __future__ import annotations

from .processor import StripeProcessor

__all__ = ["StripeProcessor"]
