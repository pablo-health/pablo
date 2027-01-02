# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What the compliance bucket holds, counted for the attestation report.

Three rules keep a figure here from saying more than the bucket shows.

A review is counted by period, not by file, and a period counts only when
every practice was covered. A run writes one report for each practice it
reviewed, so a report for one practice says nothing about the others. What
does is the run record the review job writes beside them: the practices it
reviewed, the ones whose review failed and the ones whose log it could not
read. So a day has one of four answers:

* reviewed: its run records show every practice covered;
* no review: no report was written that day, and no run record that can be
  read says a review covered a practice;
* incomplete: a run record names a practice that failed or was not readable,
  and no later run that day covered it;
* unconfirmed: reports exist and no run record can be read (none was
  written, or it could not be read). That is not called reviewed and not
  called a failure: this job cannot tell which.

A run record that cannot be read says nothing by itself, not even which kind
of review wrote it. So on a day with no report it changes nothing: the day
has no review, the same as if the record were not there. A missed day must
never read as softer than it is because a download failed.

Only the penetration test's own reports are counted under its prefix; the
hypothesis ledger beside them is rewritten on a run and is not a report.

A listing that fails is ``None``, never zero.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any

from .pentest_report_paths import PENTEST_PREFIX, parse_pentest_report_name
from .review_report_paths import (
    DAILY,
    MONTHLY,
    REVIEW_PREFIX,
    parse_review_report_name,
    parse_run_record_name,
)

logger = logging.getLogger("hipaa_attestation")

# The daily review is counted over this many whole UTC days before the day the
# report is generated. That day is left out: its review may not have run yet.
DAILY_WINDOW_DAYS = 30
MONTHLY_WINDOW_DAYS = 365
PENTEST_WINDOW_DAYS = 90
HEARTBEAT_WINDOW_DAYS = 30

NO_RUN_RECORD = "no run record"
RUN_RECORD_UNREAD = "run record could not be read"

REVIEWED, NO_REVIEW, INCOMPLETE, UNCONFIRMED = "reviewed", "none", "incomplete", "unconfirmed"

#: A run record as read: the parsed object, or None when it could not be read.
RunRecords = dict[str, dict[str, Any] | None]


def daily_window(now: datetime) -> list[date]:
    """The whole UTC days the daily review is counted over, oldest first."""
    today = now.astimezone(UTC).date()
    return [today - timedelta(days=n) for n in range(DAILY_WINDOW_DAYS, 0, -1)]


_RECORD_KEYS = ("reviewed", "already_reviewed", "failed", "blind")


def _record_parts(record: dict[str, Any] | None) -> list[set[str]] | None:
    """The four lists of practices a run record holds; None when it is not one.

    ``already_reviewed`` came later than the other three, so it may be absent.
    """
    if record is None or "reviewed" not in record:
        return None
    parts: list[set[str]] = []
    for key in _RECORD_KEYS:
        value = record.get(key, [])
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return None
        parts.append(set(value))
    return parts


def _plural(count: int) -> str:
    return f"{count} practice" if count == 1 else f"{count} practices"


def coverage(has_reports: bool, records: list[dict[str, Any] | None]) -> tuple[str, str]:
    """One period's answer and the reason for it, from its reports and run records."""
    covered: set[str] = set()
    failed: set[str] = set()
    blind: set[str] = set()
    unread = False
    for record in records:
        parts = _record_parts(record)
        if parts is None:
            unread = True
            continue
        reviewed, already, run_failed, run_blind = parts
        # A review that could not see the rows is listed as reviewed and as blind.
        covered |= (reviewed - run_blind) | already
        failed |= run_failed
        blind |= run_blind
    # A later run the same period that covered the practice settles it.
    failed -= covered
    blind -= covered
    if failed or blind:
        reasons = []
        if failed:
            reasons.append(f"the review failed for {_plural(len(failed))}")
        if blind:
            reasons.append(f"the review could not read the log of {_plural(len(blind))}")
        return INCOMPLETE, " and ".join(reasons)
    if unread:
        # Unreadable, it says nothing: with no report and no readable record
        # showing a practice covered, this is a day with no review.
        return (UNCONFIRMED, RUN_RECORD_UNREAD) if has_reports or covered else (NO_REVIEW, "")
    if not records:
        return (UNCONFIRMED, NO_RUN_RECORD) if has_reports else (NO_REVIEW, "")
    return (REVIEWED, "") if covered or has_reports else (NO_REVIEW, "")


def _records_by_mode(run_records: RunRecords) -> dict[str, dict[date, list[dict[str, Any] | None]]]:
    """Run records grouped by the mode they say and the UTC day they were written.

    A record that could not be read has no mode to say, so it is filed under
    both: it leaves either kind of review on that day unconfirmed.
    """
    grouped: dict[str, dict[date, list[dict[str, Any] | None]]] = {DAILY: {}, MONTHLY: {}}
    for name, record in run_records.items():
        written_at = parse_run_record_name(name)
        if written_at is None:
            continue
        mode = record.get("mode") if record is not None else None
        if mode in grouped:
            grouped[mode].setdefault(written_at.date(), []).append(record)
        else:
            for by_day in grouped.values():
                by_day.setdefault(written_at.date(), []).append(None)
    return grouped


def review_inventory(
    names: list[str] | None, now: datetime, run_records: RunRecords | None = None
) -> dict[str, Any]:
    """Count the reviews from the names under the review prefix and the run records.

    ``names`` is None when the listing failed, and every figure is then None.
    """
    window = daily_window(now)
    inventory: dict[str, Any] = {
        "daily_window_start": window[0].isoformat(),
        "daily_window_end": window[-1].isoformat(),
        "daily_days": None,
        "daily_missing": None,
        "daily_incomplete": None,
        "daily_unconfirmed": None,
        "monthly_months": None,
        "monthly_partial": None,
        "last_daily": None,
    }
    if names is None:
        return inventory

    reports = [r for r in map(parse_review_report_name, names) if r is not None]
    daily = [r for r in reports if r.mode == DAILY]
    records = _records_by_mode(run_records or {})
    report_days = {r.written_at.date() for r in daily}
    answers = {day: coverage(day in report_days, records[DAILY].get(day, [])) for day in window}
    inventory["daily_days"] = sum(1 for state, _ in answers.values() if state == REVIEWED)
    inventory["daily_missing"] = [d.isoformat() for d, (s, _) in answers.items() if s == NO_REVIEW]
    for key, state in (("daily_incomplete", INCOMPLETE), ("daily_unconfirmed", UNCONFIRMED)):
        inventory[key] = [(d.isoformat(), why) for d, (s, why) in answers.items() if s == state]

    # A rollup is written on one day, or two when it is run again; those days'
    # run records speak for its month.
    since = now - timedelta(days=MONTHLY_WINDOW_DAYS)
    by_month: dict[str, list[dict[str, Any] | None]] = {}
    rollup_months = {
        f"{r.written_at:%Y-%m}" for r in reports if r.mode == MONTHLY and r.written_at >= since
    }
    for month in rollup_months:
        by_month[month] = []
    for day, found in records[MONTHLY].items():
        month = f"{day:%Y-%m}"
        # A month with no rollup report still shows when a run record says one was tried.
        if month in rollup_months or (day >= since.date() and any(found)):
            by_month.setdefault(month, []).extend(found)
    months = {
        month: coverage(month in rollup_months, found) for month, found in sorted(by_month.items())
    }
    inventory["monthly_months"] = sum(1 for state, _ in months.values() if state == REVIEWED)
    inventory["monthly_partial"] = [
        (m, why) for m, (s, why) in months.items() if s in (INCOMPLETE, UNCONFIRMED)
    ]
    # Practices reviewed in one run share a timestamp; the name settles the tie.
    latest = max(daily, key=lambda r: (r.written_at, r.name), default=None)
    inventory["last_daily"] = latest.name if latest else None
    return inventory


def run_record_days(names: list[str], now: datetime) -> set[date]:
    """The days whose run records the counts need: the daily window and each rollup's day."""
    since = now - timedelta(days=MONTHLY_WINDOW_DAYS)
    rollups = {
        r.written_at.date()
        for r in map(parse_review_report_name, names)
        if r is not None and r.mode == MONTHLY and r.written_at >= since
    }
    return set(daily_window(now)) | rollups


def _read_run_records(blobs: list[Any], now: datetime) -> RunRecords:
    """Download the run records the counts need; one that fails is None."""
    wanted = run_record_days([b.name for b in blobs], now)
    records: RunRecords = {}
    for blob in blobs:
        written_at = parse_run_record_name(blob.name)
        if written_at is None or written_at.date() not in wanted:
            continue
        try:
            parsed = json.loads(blob.download_as_bytes())
        except Exception:
            logger.exception("Failed to read %s: its day is reported as unconfirmed", blob.name)
            parsed = None
        records[blob.name] = parsed if isinstance(parsed, dict) else None
    return records


def _pentest_inventory(blobs: list[Any] | None, now: datetime) -> dict[str, Any]:
    if blobs is None:
        return {"pentest_count_90d": None, "last_pentest": None}
    since = now - timedelta(days=PENTEST_WINDOW_DAYS)
    written = {b.name: parse_pentest_report_name(b.name) for b in blobs}
    reports = {name: at for name, at in written.items() if at is not None}
    return {
        "pentest_count_90d": sum(1 for at in reports.values() if at >= since),
        "last_pentest": max(reports, key=lambda name: (reports[name], name), default=None),
    }


def empty_inventory(now: datetime) -> dict[str, Any]:
    """What an installation with no compliance bucket has: nothing, and it is readable."""
    return review_inventory([], now) | {
        "pentest_count_90d": 0,
        "heartbeat_count_30d": 0,
        "heartbeat_seen": False,
        "last_pentest": None,
        "last_heartbeat": None,
    }


def unread_inventory(now: datetime) -> dict[str, Any]:
    """Every figure unread: the bucket could not be listed at all."""
    return review_inventory(None, now) | {
        "pentest_count_90d": None,
        "heartbeat_count_30d": None,
        "heartbeat_seen": False,
        "last_pentest": None,
        "last_heartbeat": None,
    }


def bucket_inventory(gcs_bucket: str, now: datetime) -> dict[str, Any]:
    """List evidence blobs under each routine's prefix and summarize."""
    try:
        # google.cloud is a namespace package that mypy cannot resolve
        from google.cloud import storage  # type: ignore[attr-defined]  # noqa: PLC0415
    except ImportError:
        logger.exception("google-cloud-storage not installed: the bucket cannot be read")
        return unread_inventory(now)

    bucket = storage.Client().bucket(gcs_bucket)

    # One listing for the reviews: the reports sit a folder per practice deep.
    reviews = list_blobs(bucket, REVIEW_PREFIX)
    heartbeat = list_blobs(bucket, "heartbeat/")

    names = None if reviews is None else [b.name for b in reviews]
    run_records = None if reviews is None else _read_run_records(reviews, now)
    return (
        review_inventory(names, now, run_records)
        | _pentest_inventory(list_blobs(bucket, PENTEST_PREFIX), now)
        | {
            "heartbeat_count_30d": (
                None
                if heartbeat is None
                else count_since(heartbeat, now - timedelta(days=HEARTBEAT_WINDOW_DAYS))
            ),
            "heartbeat_seen": bool(heartbeat),
            "last_heartbeat": latest_name(heartbeat or []),
        }
    )


def list_blobs(bucket: Any, prefix: str) -> list[Any] | None:
    """The blobs under ``prefix``, or None when the listing failed.

    None and an empty list are different answers: the report prints a failed
    listing as unread, never as a count of zero.
    """
    try:
        return list(bucket.list_blobs(prefix=prefix))
    except Exception:
        logger.exception("Failed to list %s: reported as unread", prefix)
        return None


def count_since(blobs: list[Any], cutoff: datetime) -> int:
    return sum(1 for b in blobs if getattr(b, "time_created", None) and b.time_created >= cutoff)


def latest_name(blobs: list[Any]) -> str | None:
    dated = [b for b in blobs if getattr(b, "time_created", None)]
    return max(dated, key=lambda b: b.time_created).name if dated else None
