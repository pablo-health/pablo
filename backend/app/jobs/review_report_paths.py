# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Where the log review writes its reports, and how to read a name back.

The review job builds every report name here, and the attestation job reads
them back here, so the two cannot disagree about the layout. They did once: the
review wrote one file per practice while the attestation listed the folder of a
single-practice layout, and reported that no review had ever run.

The layout, under the compliance bucket::

    hipaa-log-review/<practice schema>/<mode>/<timestamp>.md
    hipaa-log-review/<mode>/<timestamp>.md          (a run with no schema)

``mode`` is ``daily`` or ``monthly`` for a review. Other folders sit beside
them (the run records, the invariant reports); they are not reviews and
:func:`parse_review_report_name` answers ``None`` for them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

REVIEW_PREFIX = "hipaa-log-review/"
DAILY = "daily"
MONTHLY = "monthly"
REVIEW_MODES = (DAILY, MONTHLY)

_STAMP = "%Y-%m-%dT%H-%M-%SZ"
_SUFFIX = ".md"
_FLAT_PARTS = 2  # <mode>/<file>
_PRACTICE_PARTS = 3  # <schema>/<mode>/<file>


@dataclass(frozen=True)
class ReviewReport:
    """One review report, as its name describes it."""

    name: str
    mode: str
    schema: str | None
    written_at: datetime


def review_report_name(mode: str, written_at: datetime, schema: str | None = None) -> str:
    """The object name for a report of ``mode`` written at ``written_at``."""
    stamp = written_at.astimezone(UTC).strftime(_STAMP)
    folder = f"{schema}/{mode}" if schema else mode
    return f"{REVIEW_PREFIX}{folder}/{stamp}{_SUFFIX}"


def parse_review_report_name(name: str) -> ReviewReport | None:
    """Read a name :func:`review_report_name` built; ``None`` for anything else."""
    if not name.startswith(REVIEW_PREFIX) or not name.endswith(_SUFFIX):
        return None
    parts = name[len(REVIEW_PREFIX) :].split("/")
    if len(parts) == _FLAT_PARTS:
        schema, (mode, filename) = None, parts
    elif len(parts) == _PRACTICE_PARTS and parts[0]:
        schema, mode, filename = parts
    else:
        return None
    if mode not in REVIEW_MODES:
        return None
    try:
        written_at = datetime.strptime(filename[: -len(_SUFFIX)], _STAMP).replace(tzinfo=UTC)
    except ValueError:
        return None
    return ReviewReport(name=name, mode=mode, schema=schema, written_at=written_at)
