# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which registered automated actors the audit review treats as internal in a practice.

``INTERNAL_ACTOR_USER_IDS`` is a comma-separated list of authenticated actor ids.
A bare ``<id>`` is internal in every practice. ``<id>@<practice schema>`` is
internal in that practice only; repeat the entry for each practice it may act in.
A scoped actor seen anywhere else is judged on behaviour, like any other user, and
raises an ``internal_actor_out_of_scope`` alert that keeps the report at MEDIUM or
above. Register by authenticated id only, never by a header the caller sets.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

OUT_OF_SCOPE_ALERT = "internal_actor_out_of_scope"


def actors_for(raw: str, practice_schema: str) -> tuple[set[str], set[str]]:
    """The actors internal in ``practice_schema``, and those registered only elsewhere."""
    everywhere: set[str] = set()
    scopes: dict[str, set[str]] = defaultdict(set)
    for item in raw.split(","):
        actor, scoped, schema = (part.strip() for part in item.partition("@"))
        if not actor:
            continue
        if scoped:
            scopes[actor].add(schema)
        else:
            everywhere.add(actor)
    internal = everywhere | {a for a, schemas in scopes.items() if practice_schema in schemas}
    return internal, set(scopes) - internal


def out_of_scope_alerts(entries: list[dict[str, Any]], actor_ids: set[str]) -> list[dict]:
    """One alert per out-of-scope actor that appears in ``entries``."""
    counts = Counter(e["user_id"] for e in entries if e["user_id"] in actor_ids)
    return [
        {
            "user_id": uid,
            "alert": OUT_OF_SCOPE_ALERT,
            "count": count,
            "detail": "registered automated actor acting in a practice it is not registered for",
        }
        for uid, count in counts.items()
    ]
