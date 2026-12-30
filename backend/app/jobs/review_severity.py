# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Reading the overall severity out of a log-review report, and the floor a
deterministic alert puts under it."""

from __future__ import annotations

import re
from typing import Any

from ..services.internal_actor_scope import OUT_OF_SCOPE_ALERT

# The structured line the SYSTEM_PROMPT asks the model to end with.
# Tolerates markdown bold/blockquote decoration around the line.
_OVERALL_SEVERITY_RE = re.compile(
    r"(?im)^[ \t>*_-]*(?:\*\*)?\s*overall severity(?:\*\*)?\s*[:=]"
    r"\s*(?:\*\*)?\s*(HIGH|MEDIUM|LOW|NONE)\b"
)

# Body of the "## Anomalies" section: everything up to the next heading.
_ANOMALIES_SECTION_RE = re.compile(r"(?ims)^#{1,6}[ \t]*anomalies\b[^\n]*$(.*?)(?=^#{1,6}[ \t]|\Z)")


def parse_severity(report: str) -> str:
    """Extract the overall severity from the markdown report.

    Primary contract: the prompt-mandated ``Overall severity: <TOKEN>``
    line (last occurrence wins). Fallback for non-compliant reports:
    per-anomaly severity markers inside the ``## Anomalies`` section
    only. A bare substring match is wrong here — prose like "no
    HIGH-severity findings were identified" must not page anyone.
    """
    line_matches: list[str] = _OVERALL_SEVERITY_RE.findall(report)
    if line_matches:
        return line_matches[-1].upper()

    section = _ANOMALIES_SECTION_RE.search(report)
    scope = section.group(1) if section else report
    for token in ("HIGH", "MEDIUM", "LOW"):
        if _has_severity_marker(scope, token):
            return token
    return "NONE"


def _has_severity_marker(text: str, token: str) -> bool:
    """True when ``token`` appears as a severity *marker*, not prose.

    Accepted shapes: ``severity: HIGH`` (any spacing/bold), ``[HIGH]``,
    ``**HIGH**``, or a list/numbered item starting with the token
    (``1. HIGH — …``). Negated prose ("No HIGH-severity findings")
    matches none of these.
    """
    patterns = (
        rf"(?i)severity\s*(?:\*\*)?\s*[:\-—]?\s*(?:\*\*)?\s*{token}\b",
        rf"(?i)\[\s*{token}\s*\]",
        rf"(?i)\*\*\s*{token}\s*\*\*",
        rf"(?im)^\s*(?:\d+[.)]|[-*•])\s*\**\s*{token}\b",
    )
    return any(re.search(p, text) for p in patterns)


_HELD_AT_MEDIUM = (
    "\n## Held at MEDIUM\n"
    "A registered automated actor acted in a practice it is not registered for "
    "(``internal_actor_out_of_scope``). A test identity in a real practice is how a "
    "leaked credential would show, so this report is never rated below MEDIUM.\n"
    "Overall severity: MEDIUM\n"
)


def hold_at_medium(report: str, severity: str, aggregates: list[dict[str, Any]]) -> tuple[str, str]:
    """Raise ``report`` to MEDIUM when it rates an out-of-scope actor lower."""
    if severity in ("MEDIUM", "HIGH") or not any(
        a.get("alert") == OUT_OF_SCOPE_ALERT for a in aggregates
    ):
        return report, severity
    return report + _HELD_AT_MEDIUM, "MEDIUM"
