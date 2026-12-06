# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Whether a route's dependency tree carries a given dependency, at any depth.

Shared by the route guards (``test_route_mfa_guardrails``, ``test_id_route_cases``)
so each asks the question the same way.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi.dependencies.models import Dependant


def has_dependency(dependant: Dependant, targets: tuple[Callable[..., Any], ...]) -> bool:
    """True if any of ``targets`` appears anywhere in this tree."""
    if dependant.call in targets:
        return True
    return any(has_dependency(sub, targets) for sub in dependant.dependencies)
