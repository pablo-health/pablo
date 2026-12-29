# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which of a practice's appointment types are one service.

A service offered by several clinicians is not a row of its own: it is their
types that share a name and a length. Every screen that groups types into
services imports :func:`service_key` rather than deriving its own grouping.
"""

from __future__ import annotations

type ServiceKey = tuple[str, int]


def service_key(name: str, duration_minutes: int) -> ServiceKey:
    """The name trimmed and case-folded, and the length: two lengths are two services."""
    return (name.strip().casefold(), duration_minutes)
