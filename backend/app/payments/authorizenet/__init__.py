# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The Authorize.Net adapter: the only code in the engine that knows the gateway's API.

Everything else reaches it through :class:`AuthorizeNetProcessor`, looked up by
kind from :mod:`app.payments.registry`.
"""

from __future__ import annotations

from .processor import AuthorizeNetProcessor

__all__ = ["AuthorizeNetProcessor"]
