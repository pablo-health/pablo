# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""HIPAA § 164.308(a)(1)(ii)(D) — scheduled audit log review.

Runs daily and monthly (Cloud Scheduler cron) inside a Cloud Run Job. The
daily review covers each practice's `audit_logs` from where its last daily
review ended; the monthly one covers the previous calendar month in
``REVIEW_TIMEZONE`` (UTC by default). Asks Gemini (via Vertex AI — GCP BAA
covers it) to narrate anomalies, writes the timestamped report to a
retention-locked GCS bucket.

On a HIGH-severity finding the job emits a structured ``ERROR``-level
log entry that an operator-configured Cloud Monitoring log-based alert
policy can use to send email (see ``scripts/monitoring/setup.sh``).

The payload sent to the model is PHI-free by contract (enforced by
AuditRepository.metadata_for_review()). Don't loosen that without
re-evaluating the BAA posture.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from ..logging_config import configure_job_logging
from ..reliability import LLM_JOB, RetryPolicy
from ..services.vertex_client import DEFAULT_VERTEX_TIMEOUT_SECONDS
from .log_review_practice import practice_record, practice_roster, report_header

logger = logging.getLogger("hipaa_log_review")

SYSTEM_PROMPT = """\
You are a HIPAA compliance analyst reviewing one window of audit log
metadata from a therapy documentation platform. ``summary.review_window``
gives its length and its dates; use those dates, never "this 24-hour
period" for a longer window. The input is PHI-free: opaque ids,
timestamps, action strings, IPs, user agents, field-name diffs, and the
workforce details below.

``practice`` names the practice under review. ``actors`` maps each
user_id to that user's role, whether they own the practice, and the time
spans of all their activity and of their flagged activity. Each anomaly
you list gives the user_id with its role and owner status, and its own
date and time range, in UTC and local time as the spans show them. The
report's header, written after you, puts a name and email to each user_id.

SCOPE — read this first. This input is the audit log of a SINGLE tenant
for a single time window. Anomaly detection has ALREADY been performed
deterministically before you: each row carries the boolean flags below
and the ``user_aggregates`` list holds the per-user alerts.
``summary.model_review_reason`` tells you why you were invoked:
- ``anomaly``: at least one flag or aggregate fired. SUMMARISE and
  PRIORITISE those pre-computed signals and judge their severity — the
  deterministic pass already found them, so focus there.
- ``monthly_discovery``: a periodic deeper review of an active tenant
  with NO flag firing. Here you MAY look more broadly across the entries
  for patterns the flags don't encode (unusual action sequences, timing,
  concentration) — but if nothing stands out, say so plainly and return
  LOW/NONE. Do not manufacture a finding to justify the pass.

Two hard rules:
- Report ONLY what the provided fields support. NEVER claim to have run a
  check you cannot run from this input. In particular, do NOT state that
  cross-tenant access was or was not observed: you see one tenant's logs,
  so you cannot judge it — the deterministic ``foreign_actor`` aggregate
  is the only cross-tenant signal, and its absence is not something for
  you to assert. Presenting an impossible check as "passed" is a
  false-assurance defect, the worst kind of line in a compliance report.
- The ``entries`` list may be a CAPPED subset (flagged rows plus a recent
  sample); the ``summary`` block carries the true totals. Reason about
  volume from ``summary``, and never describe omitted rows as reviewed.

Every ``entries`` row and every ``user_aggregates`` item also carries an
``is_internal_actor`` boolean. When true, the user is an authorized
automated actor the operator has registered (a scheduled internal scan,
a test/E2E identity, a health-check job) — NOT an unknown account.
Machine-paced behaviour from these actors (rapid sequential reads,
datacenter-IP origin, high request volume, off-hours activity) is
expected by design. ATTRIBUTE such activity to the known automated actor
and report it as informational/LOW; do not escalate it to HIGH purely
for looking automated or scraper-like. A genuine red flag from an
internal actor — e.g. a bulk delete, an export spike far above its own
baseline, or access to a record outside its documented scope — is still
worth flagging at the severity the evidence warrants; ``is_internal_actor``
explains the traffic shape, it does not waive scrutiny of the action.

The payload has two parts:

1. ``entries`` — per-row audit data enriched with three booleans:
   - ``is_novel_user_patient``: true when this user has >= 7 days of
     prior audit history AND has NOT accessed this patient in the
     preceding 90 days AND did not create that patient in the same
     window. Workhorse insider-snooping signal.
   - ``is_same_last_name``: true when the user's surname matches the
     patient's last name. High-signal relationship flag — a therapist
     accessing a potential relative's record should always be noted,
     even if treatment is legitimate. Usually MEDIUM severity unless
     combined with other flags.
   - ``is_no_treatment_relationship``: true when a PATIENT_VIEWED or
     SESSION_VIEWED happened but there's no scheduled appointment
     within ±7 days and no finalized session within ±1 day, AND the
     patient has existed > 14 days, AND the user has >= 5 historical
     appointments (system warmup). Strong insider-snooping signal.
   - ``is_unauthorized_access``: true when a chart-read action has NO
     live clinician grant behind it (the user holds no current
     ``patient_clinicians`` row for that patient). Approximate
     current-state — a grant revoked since the access reads as
     unauthorized — so treat it as a signal to surface, not proof.
     Strong when combined with novelty or no-relationship.
   - ``is_off_hours``: true when the access fell in the platform's
     deep-night UTC band. Context, not an alarm on its own.

2. ``user_aggregates`` — per-user alerts that don't fit the per-row
   shape. Each has an ``alert`` type:
   - ``bulk_delete``: user deleted > 3 patients in the window.
   - ``high_export_rate``: user's export count today exceeds their
     own 90-day P95 baseline (only fires with >= 14 days of baseline).
   - ``foreign_actor``: a user_id acting in this tenant that is NOT in
     the tenant's authorized roster — a user operating in a practice
     that does not employ them. This is the deterministic cross-tenant
     breach signal and is computed in code; when present, treat it as
     HIGH unless an aggregate is also flagged ``is_internal_actor``.

When ``summary.single_clinician_practice`` is true, the practice has one
clinician, who created every chart: ``is_same_last_name`` and
``is_no_treatment_relationship`` are then informational. Mention them, but
never rate an anomaly above LOW on those two flags alone or in combination;
``summary.informational_flags`` counts them. In a practice with more users
they keep the weights above.

Warmup note: a brand-new install, a first-week user, or a user
returning after > 7 days away will have most flags FALSE. That means
"we don't have enough history to judge," NOT "all clear." If most
rows are flag-less, say so in the report and focus on the other
anomaly types below.

Narrate and prioritise the signals already surfaced. Weigh:
- Rows where any of ``is_novel_user_patient``, ``is_same_last_name``,
  ``is_no_treatment_relationship``, or ``is_unauthorized_access`` are
  true — strongest when several stack on the same access.
- Any ``user_aggregates`` alerts (bulk_delete, high_export_rate,
  foreign_actor).
- ``is_off_hours`` rows and unusual action sequences (e.g. a
  LIST -> VIEW -> EXPORT chain) visible among the entries — these add
  context to a flagged access; on their own they are informational.

Output a markdown report with sections:
## Summary (one paragraph)
## Anomalies (numbered, each with: severity HIGH/MEDIUM/LOW, evidence, recommended action)
## No-op confirmations (things you checked and found nothing unusual)

End the report with exactly one line in this form — the highest
severity among the anomalies you listed, or NONE when there are none:
Overall severity: HIGH|MEDIUM|LOW|NONE

Refer to users and clients by id only: the input carries no person's
name, so never write or guess one. If the input is
empty or too sparse, say so and stop.
"""


MONTHLY_WINDOW_HOURS = 24 * 30

# A daily review reaches back at most this far, so a long outage cannot hand
# one run a month of rows; the report names the time it left out.
DAILY_CATCH_UP = timedelta(hours=72)

# A 30-day payload does not finish inside the 60 s default call deadline.
# Worst case per model-reviewed practice is 2 x 240 s + backoff (~8 min),
# inside the job's 30 min task timeout; fewer attempts bound a hung call.
MONTHLY_TIMEOUT_SECONDS = 240.0
MONTHLY_LLM_POLICY = RetryPolicy(max_attempts=2, base_delay=1.0, max_delay=30.0, deadline=None)


def run(
    window_hours: int = 24,
    gcs_bucket: str | None = None,
) -> int:
    """Entry point. Returns 0 on success, non-zero if any tenant failed.

    REVIEW_WINDOW_HOURS=720 switches to the monthly rollup review.
    """
    configure_job_logging()

    gcs_bucket = gcs_bucket or os.environ.get("COMPLIANCE_REPORT_BUCKET")
    window_hours = int(os.environ.get("REVIEW_WINDOW_HOURS", window_hours))

    review_mode = "monthly" if window_hours >= MONTHLY_WINDOW_HOURS else "daily"
    now = datetime.now(UTC)

    invariant_violations = _assert_schema_flag_consistency()
    if invariant_violations:
        logger.error("Schema/flag invariant violations detected: %s", invariant_violations)
        _notify_invariant_violations(invariant_violations, gcs_bucket=gcs_bucket)

    schemas, not_reviewed = _practice_schemas_for_review()
    logger.info("Starting HIPAA log review — mode=%s tenants=%d", review_mode, len(schemas))
    if not_reviewed:
        logger.warning(
            "hipaa_log_review_not_ready schemas=%s — practice schemas with no ready"
            " practice behind them; not reviewed",
            ",".join(not_reviewed),
        )

    exit_code = 0
    zero_window = 0
    hidden: list[str] = []
    reviewed: list[str] = []
    failed: list[str] = []
    already: list[str] = []
    for schema in schemas:
        try:
            window = _review_window(review_mode, schema, now)
            if window is None:
                already.append(schema)
                continue
            scan = _review_tenant(
                practice_schema=schema,
                window=window,
                review_mode=review_mode,
                gcs_bucket=gcs_bucket,
            )
            # A review that could not see the rows leaves its window for the next run.
            if not scan.rows_hidden:
                _mark_reviewed(review_mode, schema, window.end)
        except Exception:
            logger.exception("Review failed for tenant schema=%s", schema)
            exit_code = 1
            failed.append(schema)
            continue
        reviewed.append(schema)
        if scan.total_entries == 0:
            zero_window += 1
        if scan.rows_hidden:
            hidden.append(schema)

    logger.info(
        "hipaa_log_review_run_done tenants=%d zero_window=%d hidden=%d",
        len(schemas),
        zero_window,
        len(hidden),
    )
    # A review that cannot see the rows it is meant to review has not run,
    # however cleanly it exited, so it fails the job as well as logging.
    if hidden:
        logger.error(
            "hipaa_log_review_blind tenants=%d hidden=%d schemas=%s",
            len(schemas),
            len(hidden),
            ",".join(hidden),
        )
        exit_code = 1

    try:
        _write_run_record(
            {
                "mode": review_mode,
                "reviewed": sorted(reviewed),
                "already_reviewed": sorted(already),
                "failed": sorted(failed),
                "blind": sorted(hidden),
                "not_ready": sorted(not_reviewed),
            },
            gcs_bucket=gcs_bucket,
        )
    except Exception:
        # Without the record a reader cannot tell a removed practice from
        # one whose review failed, so this run did not finish its job.
        logger.exception("hipaa_log_review_run_record_failed")
        exit_code = 1

    return exit_code


def _write_run_record(record: dict[str, Any], *, gcs_bucket: str | None) -> str | None:
    """Record which practice schemas this run covered.

    Per-tenant reports say what a review found; this says which reviews a run
    attempted. A practice whose reports stop appearing is either no longer a
    practice (absent here, or under ``not_ready`` while its schema remains) or
    failed review (under ``failed``) — the reports alone cannot tell those
    apart. ``already_reviewed`` were covered by an earlier attempt at this run.
    Schema names only, which already appear in every report path; no PHI.
    Written even when the run exits non-zero.
    """
    ts = datetime.now(UTC).strftime("%Y-%m-%dT%H-%M-%SZ")
    filename = f"hipaa-log-review/runs/{ts}.json"
    if not gcs_bucket:
        logger.info("COMPLIANCE_REPORT_BUCKET unset — run record not written")
        return None

    # google.cloud is a namespace package that mypy cannot resolve
    from google.cloud import storage  # type: ignore[attr-defined]  # noqa: PLC0415

    client = storage.Client()
    blob = client.bucket(gcs_bucket).blob(filename)
    blob.upload_from_string(json.dumps(record), content_type="application/json")
    return f"gs://{gcs_bucket}/{filename}"


def _list_practice_schemas(*, include_pentest: bool = False) -> list[str]:
    # LEFT JOIN so the single-tenant 'practice' schema (no registry row)
    # isn't dropped.
    from sqlalchemy import text  # noqa: PLC0415

    from ..db import get_engine  # noqa: PLC0415

    sql = (
        "SELECT s.schema_name "
        "FROM information_schema.schemata AS s "
        "LEFT JOIN platform.practices AS p "
        "  ON p.schema_name = s.schema_name "
        "WHERE s.schema_name = 'practice' "
        "   OR s.schema_name LIKE 'practice_%' "
    )
    if not include_pentest:
        sql += "AND (p.is_pentest IS NULL OR p.is_pentest = FALSE) "
    sql += "ORDER BY s.schema_name"

    with get_engine().connect() as conn:
        rows = conn.execute(text(sql)).fetchall()
    return [r[0] for r in rows]


def _practice_schemas_for_review() -> tuple[list[str], list[str]]:
    """``(ready, not_ready)`` practice schemas, synthetic practices left out.

    Ready means a live registry row whose provisioning finished. Any other
    ``practice_*`` schema (no row, deleted, half provisioned) is listed so the
    run can name it; reviewing it could only fail.
    """
    from sqlalchemy import text  # noqa: PLC0415

    from ..db import get_engine  # noqa: PLC0415
    from ..db.platform_models import SCHEMA_READY  # noqa: PLC0415

    with get_engine().connect() as conn:
        rows = conn.execute(
            text(
                r"SELECT s.schema_name,"
                r"  p.provisioning_status = :ready AND p.deleted_at IS NULL"
                r" FROM information_schema.schemata s"
                r" LEFT JOIN platform.practices p ON p.schema_name = s.schema_name"
                r" WHERE s.schema_name LIKE 'practice\_%' ESCAPE '\'"
                r"   AND p.is_pentest IS NOT TRUE"
                r" ORDER BY s.schema_name"
            ),
            {"ready": SCHEMA_READY},
        ).fetchall()
    return [r[0] for r in rows if r[1]], [r[0] for r in rows if not r[1]]


class ReviewWindow(NamedTuple):
    start: datetime
    end: datetime
    # Set when a daily review had to start later than the last one ended.
    uncovered_from: datetime | None = None


def _review_window(review_mode: str, schema: str, now: datetime) -> ReviewWindow | None:
    """The window this run reviews for ``schema``; None when already reviewed."""
    last = _reviewed_until(review_mode, schema)
    if review_mode == "monthly":
        start, end = monthly_window(now, _review_timezone())
        return None if last is not None and last >= end else ReviewWindow(start, end)
    return daily_window(last, now)


def daily_window(last: datetime | None, now: datetime) -> ReviewWindow:
    """From where the last daily review ended, at most ``DAILY_CATCH_UP`` back."""
    if last is None:
        return ReviewWindow(now - timedelta(hours=24), now)
    earliest = now - DAILY_CATCH_UP
    if last < earliest:
        return ReviewWindow(earliest, now, uncovered_from=last)
    return ReviewWindow(min(last, now), now)


def monthly_window(now: datetime, zone: tzinfo) -> tuple[datetime, datetime]:
    """The calendar month before ``now``'s, first to first at midnight in ``zone``."""
    end = now.astimezone(zone).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    start = (end - timedelta(days=1)).replace(day=1)
    return start.astimezone(UTC), end.astimezone(UTC)


def _review_timezone() -> tzinfo:
    return ZoneInfo(os.environ.get("REVIEW_TIMEZONE") or "UTC")


def _watermark_key(review_mode: str, schema: str) -> str:
    return f"hipaa_log_review.{review_mode}.{schema}"


def _reviewed_until(review_mode: str, schema: str) -> datetime | None:
    """Where the last review of this kind for ``schema`` ended, if one was recorded."""
    from sqlalchemy import text  # noqa: PLC0415

    from ..db import get_engine  # noqa: PLC0415

    with get_engine().connect() as conn:
        value = conn.execute(
            text("SELECT value FROM platform.system_config WHERE key = :key"),
            {"key": _watermark_key(review_mode, schema)},
        ).scalar()
    return datetime.fromisoformat(value) if value else None


def _mark_reviewed(review_mode: str, schema: str, until: datetime) -> None:
    from sqlalchemy import text  # noqa: PLC0415

    from ..db import get_engine  # noqa: PLC0415

    with get_engine().begin() as conn:
        conn.execute(
            text(
                "INSERT INTO platform.system_config (key, value, description, updated_at)"
                " VALUES (:key, :value, 'End of the last audit log review', now())"
                " ON CONFLICT (key) DO UPDATE"
                " SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at"
            ),
            {"key": _watermark_key(review_mode, schema), "value": until.isoformat()},
        )


def _assert_schema_flag_consistency() -> list[str]:
    # Re-verify at read time what the CHECK constraint holds at write time.
    # The two cases below look identical in a LEFT JOIN and are not the same
    # problem, so they are asked separately and reported in their own words —
    # a registered practice whose flag disagrees with its name is a write that
    # should have been impossible, while a pentest-named schema with no
    # registry row at all is leftover DDL from a tenant whose row was deleted
    # and whose schema was not. Reporting the second as the first sends a
    # reader looking for tampering that did not happen.
    from sqlalchemy import text  # noqa: PLC0415

    from ..db import get_engine  # noqa: PLC0415

    violations: list[str] = []
    with get_engine().connect() as conn:
        mismatched_schemas = conn.execute(
            text(
                r"SELECT s.schema_name"
                r" FROM information_schema.schemata s"
                r" JOIN platform.practices p"
                r"   ON p.schema_name = s.schema_name"
                r" WHERE s.schema_name LIKE 'practice\_pentest\_%' ESCAPE '\'"
                r"   AND p.is_pentest = FALSE"
            )
        ).fetchall()
        for (schema,) in mismatched_schemas:
            violations.append(f"schema={schema} matches pentest pattern but is_pentest is not TRUE")

        orphaned_schemas = conn.execute(
            text(
                r"SELECT s.schema_name"
                r" FROM information_schema.schemata s"
                r" LEFT JOIN platform.practices p"
                r"   ON p.schema_name = s.schema_name"
                r" WHERE s.schema_name LIKE 'practice\_pentest\_%' ESCAPE '\'"
                r"   AND p.schema_name IS NULL"
            )
        ).fetchall()
        for (schema,) in orphaned_schemas:
            violations.append(
                f"schema={schema} matches pentest pattern but has no platform.practices row"
                " — an orphaned schema, most likely a tenant deleted from the registry"
                " whose schema was left behind"
            )

        mismatched_flags = conn.execute(
            text(
                r"SELECT schema_name"
                r" FROM platform.practices"
                r" WHERE is_pentest = TRUE"
                r"   AND schema_name NOT LIKE 'practice\_pentest\_%' ESCAPE '\'"
            )
        ).fetchall()
        for (schema,) in mismatched_flags:
            violations.append(
                f"schema={schema} has is_pentest=TRUE but does not match pentest pattern"
            )
    return violations


def _notify_invariant_violations(violations: list[str], gcs_bucket: str | None) -> None:
    body = "# HIPAA Log Review — Platform Invariant Violations\n\n"
    body += "**Severity: HIGH**\n\n"
    body += (
        "Schema-name / ``is_pentest`` divergence detected. Each line below "
        "says which kind it is, because they have different causes and only "
        "one of them implicates a write.\n\n"
        "A registered practice whose flag disagrees with its name is a write "
        "the CHECK constraint should have refused — worth investigating how "
        "it was made. A pentest-named schema with no registry row is not "
        "that: it is DDL left behind by a tenant removed from the registry, "
        "and it wants cleaning up rather than investigating.\n\n"
        "Either way the flag is what every consumer filters synthetic "
        "tenants on, so while this stands, the named schemas are reviewed as "
        "though their activity were real clinical activity.\n\n"
    )
    body += "## Violations\n\n"
    for v in violations:
        body += f"- {v}\n"
    report_path = _write_report(body, gcs_bucket, review_mode="invariants", tenant_schema=None)
    _notify_high_finding(report_path, tenant_schema=None)


class TenantScan(NamedTuple):
    total_entries: int
    rows_hidden: bool


def _review_tenant(
    practice_schema: str,
    window: ReviewWindow,
    review_mode: str,
    gcs_bucket: str | None,
) -> TenantScan:
    payload = _load_review_payload(practice_schema, window, review_mode)
    summary = payload["summary"]
    logger.info(
        "schema=%s total_entries=%d sent=%d aggregates=%d needs_model=%s",
        practice_schema,
        summary["total_entries"],
        summary["entries_sent"],
        len(payload["user_aggregates"]),
        summary["needs_model_review"],
    )
    # An empty window is usually a quiet practice. It is also what a reviewer
    # that cannot see the table reads, so check which before calling it clean.
    rows_hidden = summary["total_entries"] == 0 and _audit_rows_hidden(practice_schema)
    if rows_hidden:
        logger.error("schema=%s audit_logs has rows this review cannot see", practice_schema)

    # Deterministic triage: when the in-code pass classified every row as
    # provably routine and raised no aggregates, the window is "fine" and
    # never reaches the model — cheaper, and the report states only what
    # code verified (no model, no false assurance). The model is invoked
    # only when there is a genuine anomaly cluster worth narrating.
    if not summary["needs_model_review"]:
        report = _deterministic_clean_report(summary, review_mode)
    else:
        report = _ask_model(payload, review_mode=review_mode)
        if summary.get("informational_flags"):
            report += f"\n{SINGLE_CLINICIAN_NOTE}\n"
    # Severity comes from the body alone: the header carries names, which a
    # user chooses and could shape like a severity line.
    severity = _parse_severity(report)
    report = report_header(payload) + report
    if window.uncovered_from is not None:
        report += (
            f"\nNot covered by a daily review: {window.uncovered_from:%Y-%m-%d %H:%M} to"
            f" {window.start:%Y-%m-%d %H:%M} UTC. The last daily review ended more than"
            f" {DAILY_CATCH_UP.total_seconds() / 3600:g} hours before this one.\n"
        )

    report_path = _write_report(
        report, gcs_bucket, review_mode=review_mode, tenant_schema=practice_schema
    )
    logger.info("schema=%s report=%s severity=%s", practice_schema, report_path, severity)

    if severity == "HIGH":
        _notify_high_finding(report_path, tenant_schema=practice_schema)

    return TenantScan(total_entries=summary["total_entries"], rows_hidden=rows_hidden)


def _audit_rows_hidden(practice_schema: str) -> bool:
    """Whether ``practice_schema``'s audit_logs holds rows the review cannot see.

    Read through the same kind of session the review reads through, so it
    sees exactly what the review saw.
    """
    from ..db import create_standalone_session  # noqa: PLC0415

    session = create_standalone_session(practice_schema=practice_schema)
    try:
        return audit_rows_hidden(session, practice_schema)
    finally:
        session.close()


def audit_rows_hidden(conn: Any, practice_schema: str) -> bool:
    """True when this connection reads audit_logs as empty while the table
    statistics say it has live rows.

    The statistics are kept by the server and are not subject to row-level
    security, so they still count rows a role without access cannot read.
    That is the failure this guards against: a review connecting as a role
    the row policies hide every row from exits cleanly, reports nothing, and
    looks identical to a quiet day. The check errs one way only: statistics
    that were reset, or not yet flushed, read as zero and the table as not
    hidden, never the reverse.
    """
    from sqlalchemy import text  # noqa: PLC0415

    if conn.execute(text("SELECT EXISTS (SELECT 1 FROM audit_logs)")).scalar():
        return False
    live = conn.execute(
        text(
            "SELECT n_live_tup FROM pg_stat_user_tables"
            " WHERE schemaname = :schema AND relname = 'audit_logs'"
        ),
        {"schema": practice_schema},
    ).scalar()
    return bool(live)


SINGLE_CLINICIAN_NOTE = (
    "Single-clinician practice; relationship rules (same surname, no treatment "
    "relationship) are informational."
)


def _deterministic_clean_report(summary: dict[str, Any], review_mode: str) -> str:
    """Report for a window the deterministic pass classified as routine — no
    model call. States only what code actually verified, so it never claims a
    check it did not run (the false-assurance failure this path avoids).
    Informational relationship flags make it LOW, never higher."""
    total = summary["total_entries"]
    informational: dict[str, int] = summary.get("informational_flags") or {}
    hours = (summary.get("review_window") or {}).get("hours", 24)
    window = "calendar-month" if review_mode == "monthly" else f"{hours:g}-hour"
    if total == 0:
        return f"No audit activity in the {window} window.\n\nOverall severity: NONE\n"
    return (
        "## Summary\n"
        f"Reviewed {total} audit entries ({summary['distinct_users']} users, "
        f"{summary['distinct_patients']} patients) over the {window} window. "
        "Every chart access was grant-backed and by a user belonging to this "
        "tenant; no exports or deletions, no bulk-delete or export-rate "
        "alerts, and no foreign-actor (cross-tenant) access. Classified "
        "routine by the deterministic pass; no model review was required.\n\n"
        f"{_informational_anomalies(informational)}"
        "## No-op confirmations\n"
        "- All accesses backed by a live clinician grant.\n"
        "- No user_id outside this tenant's authorized roster.\n"
        "- No export, delete, bulk-delete, or export-rate-spike activity.\n\n"
        f"Overall severity: {'LOW' if informational else 'NONE'}\n"
    )


def _informational_anomalies(informational: dict[str, int]) -> str:
    if not informational:
        return "## Anomalies\nNone.\n\n"
    counts = ", ".join(f"{flag} on {n} access(es)" for flag, n in informational.items())
    return f"## Anomalies\n1. Severity: LOW — {counts}. {SINGLE_CLINICIAN_NOTE}\n\n"


def _load_review_payload(
    practice_schema: str, window: ReviewWindow, review_mode: str = "daily"
) -> dict[str, Any]:
    from ..db import create_standalone_session  # noqa: PLC0415
    from ..repositories.postgres.appointment import (  # noqa: PLC0415
        PostgresAppointmentRepository,
    )
    from ..repositories.postgres.audit import PostgresAuditRepository  # noqa: PLC0415
    from ..repositories.postgres.patient import PostgresPatientRepository  # noqa: PLC0415
    from ..repositories.postgres.session import (  # noqa: PLC0415
        PostgresTherapySessionRepository,
    )
    from ..repositories.postgres.user import PostgresUserRepository  # noqa: PLC0415
    from ..services.audit_review_service import AuditReviewService  # noqa: PLC0415
    from ..services.refill_turnaround import owner_and_zone  # noqa: PLC0415
    from ..settings import get_settings  # noqa: PLC0415

    settings = get_settings()
    session = create_standalone_session(practice_schema=practice_schema)
    try:
        roster = practice_roster(session, practice_schema)
        practice = practice_record(session, practice_schema)
        service = AuditReviewService(
            audit_repo=PostgresAuditRepository(session),
            patient_repo=PostgresPatientRepository(session),
            user_repo=PostgresUserRepository(session),
            appointment_repo=PostgresAppointmentRepository(session),
            session_repo=PostgresTherapySessionRepository(session),
        )
        payload = service.compute_payload(
            since=window.start,
            until=window.end,
            internal_actor_user_ids=settings.internal_actor_user_ids,
            authorized_user_ids=roster.members | roster.admins if roster else None,
            review_mode=review_mode,
            internal_actor_email_pattern=settings.reserved_e2e_email_pattern,
            practice_member_ids=roster.members if roster else None,
            practice_owner_email=practice["owner_email"],
            display_timezone=owner_and_zone(session, practice_schema)[1],
        )
        out = payload.to_dict()
        out["practice"] = {k: v for k, v in practice.items() if k != "owner_email"}
        out["people"] = payload.people
        return out
    finally:
        session.close()


def _ask_model(
    payload: dict[str, Any],
    review_mode: str = "daily",
) -> str:
    """Send payload to Gemini on Vertex AI and return the markdown report.

    Uses the same ``google.genai`` Vertex client as the rest of the
    platform — inference runs inside GCP, so PHI (if it ever leaks into
    the payload despite the repo guard) stays under the GCP BAA.
    """
    system_prompt = SYSTEM_PROMPT
    if review_mode == "monthly":
        system_prompt += (
            "\n\nMONTHLY ROLLUP MODE: the window is one calendar month, not a day; state "
            "its start and end dates from summary.review_window, and date each "
            "anomaly, so a reader never takes it for the window's last day. "
            "Focus on slow-burn patterns that daily reviews would miss — e.g., a user "
            "steadily accumulating access to new patients over weeks, gradual shifts "
            "in hour-of-day distribution, sustained elevated export rates. Point-in-time "
            "flags still matter but lean heavier on trends."
        )
    from ..services.text_llm_gateway import generate_text  # noqa: PLC0415
    from ..settings import get_settings  # noqa: PLC0415

    model = os.environ.get("HIPAA_REVIEW_MODEL") or get_settings().ai_model
    # Thinking models spend part of the output budget on reasoning before
    # emitting the report; size generously so the narrative isn't truncated.
    max_output_tokens = int(os.environ.get("HIPAA_REVIEW_MAX_OUTPUT_TOKENS", "8192"))
    # Names stay out of the model's input; the report header adds them.
    model_input = {k: v for k, v in payload.items() if k != "people"}
    monthly = review_mode == "monthly"
    default_timeout = MONTHLY_TIMEOUT_SECONDS if monthly else DEFAULT_VERTEX_TIMEOUT_SECONDS
    timeout_seconds = float(os.environ.get("HIPAA_REVIEW_TIMEOUT_SECONDS", default_timeout))
    user_content = (
        "Review the following audit log entries:\n\n"
        f"```json\n{json.dumps(model_input, indent=2)}\n```"
    )
    # The gateway writes the per-call usage record (tokens, latency, tenant
    # from the request context); ``tenant_schema`` only names the report.
    report = generate_text(
        model=model,
        system_prompt=system_prompt,
        user_content=user_content,
        temperature=0.3,
        max_output_tokens=max_output_tokens,
        feature="hipaa_log_review",
        timeout_seconds=timeout_seconds,
        policy=MONTHLY_LLM_POLICY if monthly else LLM_JOB,
    )
    if not report:
        # An empty response must fail the tenant's review loudly (exit 1,
        # exception in the log) — falling back to a placeholder would
        # parse as severity NONE and a transient model failure would
        # masquerade as a clean day.
        msg = "Model returned an empty report — failing this review rather than recording NONE"
        raise RuntimeError(msg)
    return report


# The structured line the SYSTEM_PROMPT asks the model to end with.
# Tolerates markdown bold/blockquote decoration around the line.
_OVERALL_SEVERITY_RE = re.compile(
    r"(?im)^[ \t>*_-]*(?:\*\*)?\s*overall severity(?:\*\*)?\s*[:=]"
    r"\s*(?:\*\*)?\s*(HIGH|MEDIUM|LOW|NONE)\b"
)

# Body of the "## Anomalies" section: everything up to the next heading.
_ANOMALIES_SECTION_RE = re.compile(r"(?ims)^#{1,6}[ \t]*anomalies\b[^\n]*$(.*?)(?=^#{1,6}[ \t]|\Z)")


def _parse_severity(report: str) -> str:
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


def _write_report(
    report: str,
    gcs_bucket: str | None,
    review_mode: str = "daily",
    tenant_schema: str | None = None,
) -> str:
    """Write report to GCS if configured, else stdout. Returns the URI."""
    ts = datetime.now(UTC).strftime("%Y-%m-%dT%H-%M-%SZ")
    if tenant_schema:
        filename = f"hipaa-log-review/{tenant_schema}/{review_mode}/{ts}.md"
    else:
        filename = f"hipaa-log-review/{review_mode}/{ts}.md"

    if not gcs_bucket:
        logger.warning("COMPLIANCE_REPORT_BUCKET unset — printing report to stdout")
        sys.stdout.write(report + "\n")
        return f"stdout://{filename}"

    try:
        # google.cloud is a namespace package that mypy cannot resolve
        from google.cloud import storage  # type: ignore[attr-defined]  # noqa: PLC0415
    except ImportError:
        logger.exception("google-cloud-storage not installed; add to pyproject main deps.")
        raise

    client = storage.Client()
    blob = client.bucket(gcs_bucket).blob(filename)
    blob.upload_from_string(report, content_type="text/markdown")
    return f"gs://{gcs_bucket}/{filename}"


def _notify_high_finding(report_path: str, tenant_schema: str | None = None) -> None:
    """Emit structured ERROR log for Cloud Monitoring + optional webhook POST."""
    schema_fragment = f" schema={tenant_schema}" if tenant_schema else ""
    payload: dict[str, str] = {
        "severity": "ERROR",
        "message": (
            f"alert_type=hipaa_review_high{schema_fragment} report={report_path} — review findings"
        ),
        "alert_type": "hipaa_review_high",
        "report": report_path,
    }
    if tenant_schema:
        payload["tenant_schema"] = tenant_schema
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()
    webhook = os.environ.get("ALERT_WEBHOOK_URL")
    if webhook:
        _post_webhook(
            webhook,
            report_path,
            alert_source="hipaa-log-review",
            tenant_schema=tenant_schema,
        )


HTTP_REDIRECT_THRESHOLD = 300


def _post_webhook(
    webhook_url: str,
    report_path: str,
    alert_source: str,
    tenant_schema: str | None = None,
) -> None:
    import urllib.request  # noqa: PLC0415

    schema_fragment = f" ({tenant_schema})" if tenant_schema else ""
    body_dict: dict[str, str] = {
        "source": alert_source,
        "severity": "HIGH",
        "text": (f"{alert_source}: HIGH severity finding{schema_fragment} — {report_path}"),
        "report": report_path,
    }
    if tenant_schema:
        body_dict["tenant_schema"] = tenant_schema
    body = json.dumps(body_dict).encode()
    req = urllib.request.Request(  # noqa: S310 — operator-provided webhook URL
        webhook_url,
        data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
            if resp.status >= HTTP_REDIRECT_THRESHOLD:
                logger.error("Webhook POST failed: %s", resp.status)
    except Exception:
        logger.exception("Webhook POST raised — continuing")


if __name__ == "__main__":
    sys.exit(run())
