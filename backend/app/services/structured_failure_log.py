# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""How a provider gateway logs a failed structured call: as the call, or as a leg.

A hedge runs each leg as a single attempt and may still answer the call
through the next leg, so a leg's failure is not the call's. The hedge marks
its legs with ``hedged_legs()`` and logs the call's own outcome; a leg logs
its failure as a WARNING naming the error class. Every other call logs its
failure as an ERROR with the traceback. The mark is a context flag only the
hedge sets, so a caller that picks a single-attempt policy for itself still
gets the ERROR.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import logging
    from collections.abc import Iterator

_in_hedge: ContextVar[bool] = ContextVar("structured_call_in_hedge", default=False)


@contextmanager
def hedged_legs() -> Iterator[None]:
    """Mark the calls made inside this block as legs of a hedge."""
    token = _in_hedge.set(True)
    try:
        yield
    finally:
        _in_hedge.reset(token)


def log_structured_failure(logger: logging.Logger, provider: str, exc: BaseException) -> None:
    """Log a failed structured call, from inside its ``except`` block."""
    if _in_hedge.get():
        logger.warning(
            "%s structured completion failed as a hedged leg: %s", provider, type(exc).__name__
        )
    else:
        logger.exception("%s structured completion failed", provider)
