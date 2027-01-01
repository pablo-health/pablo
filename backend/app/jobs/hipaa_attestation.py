# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""On-demand HIPAA compliance attestation document generator.

Pulls verifiable evidence from the running system (audit_logs stats,
compliance bucket inventory, retention config) and templates it into a
markdown document keyed to HIPAA Safeguard citations and NIST SP 800-66r2
control mappings. Writes to ``gs://<bucket>/attestations/YYYY-MM-DD.md``
for the operator to hand to an auditor.

Intentionally **deterministic** — no LLM involved. Auditors want an
evidence snapshot they can verify line-by-line against GCP APIs and
the database, not a narrated summary. Plain-language executive summary
is phase 2.

Invoke on-demand:

    gcloud run jobs execute hipaa-attestation --region <region>

or as a quarterly scheduled job.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from ..logging_config import configure_job_logging
from .attestation_services import configured_services, named_services, other_model_prefixes
from .review_report_paths import DAILY, MONTHLY, REVIEW_PREFIX, parse_review_report_name

logger = logging.getLogger("hipaa_attestation")

# The daily review is counted over this many whole UTC days before the day the
# report is generated. That day is left out: its review may not have run yet.
DAILY_WINDOW_DAYS = 30
MONTHLY_WINDOW_DAYS = 365
PENTEST_WINDOW_DAYS = 90
HIPAA_RETENTION_FLOOR_DAYS = 2190  # six years, § 164.316(b)(2)(i)
UNREADABLE = "could not be read"
NOT_GIVEN = "This job was not given the service's settings, so this could not be checked."
NAMED = "named by the deployment, not detected"
# The job says so itself when it runs with the service's own settings. Without
# this a report built from defaults would look complete and name nothing.
SETTINGS_GIVEN_ENV = "ATTESTATION_HAS_SERVICE_SETTINGS"
NAMED_SERVICES_ENV = "ATTESTATION_NAMED_SERVICES"
MEASURED = "*Measured by this run.*"
STATED = "*Stated by policy, not checked by this run.*"
# The plain summary names the missing days itself up to this many, then counts them.
_SUMMARY_DATES = 5


@dataclass
class Evidence:
    """Container for everything the attestation template consumes."""

    generated_at: str
    project_id: str
    pablo_version: str

    # Audit log stats
    audit_row_count: int
    audit_practice_count: int
    audit_oldest_ts: str | None
    audit_newest_ts: str | None
    audit_retention_days: int

    # GCS inventory. A count that is None is a listing that failed: the report
    # says so, and never prints it as zero.
    #
    # Reviews are counted as runs, not files: one run writes a file per practice.
    daily_window_start: str
    daily_window_end: str
    daily_review_days: int | None
    daily_review_missing: list[str] | None
    monthly_review_months: int | None
    pentest_count_90d: int | None
    heartbeat_count_30d: int | None
    heartbeat_seen: bool
    last_daily_review: str | None
    last_pentest: str | None
    last_heartbeat: str | None

    # Bucket retention
    compliance_bucket: str | None
    bucket_retention_days: int | None
    bucket_retention_locked: bool | None

    # Read from the settings of the process that generates the report, and only
    # when the job says it was given the service's settings. Otherwise the two
    # sections that depend on them say they could not be checked.
    service_settings_given: bool
    # Services the deployment names itself: (name, what it may receive). None
    # when its list could not be read.
    named_services: list[tuple[str, str]] | None
    require_mfa: bool
    mfa_skipped_in_development: bool
    mfa_exempt_accounts: int
    # (name, what it may receive, the settings the row reads), switched on only.
    outside_services: list[tuple[str, str, tuple[str, ...]]]
    other_model_prefixes: list[str]


def run() -> int:
    configure_job_logging()

    gcs_bucket = os.environ.get("COMPLIANCE_REPORT_BUCKET")
    project_id = os.environ.get("GCP_PROJECT_ID") or os.environ.get(
        "GOOGLE_CLOUD_PROJECT", "unknown"
    )

    evidence = _gather_evidence(gcs_bucket=gcs_bucket, project_id=project_id)
    report = _render_markdown(evidence)
    report_uri = _write_report(report, gcs_bucket)
    logger.info("Attestation written to %s", report_uri)
    return 0


def _gather_evidence(gcs_bucket: str | None, project_id: str) -> Evidence:
    now = datetime.now(UTC)
    audit_count, audit_practices, audit_oldest, audit_newest = _audit_stats()
    inventory = _bucket_inventory(gcs_bucket, now) if gcs_bucket else _empty_inventory(now)
    retention_days, retention_locked = _bucket_retention(gcs_bucket)

    from ..models.audit import AUDIT_LOG_RETENTION_DAYS  # noqa: PLC0415
    from ..settings import get_settings  # noqa: PLC0415

    settings = get_settings()
    exempt = 0 if settings.is_prod_project else len(settings.e2e_test_emails)
    given = os.environ.get(SETTINGS_GIVEN_ENV, "").strip().lower() in ("1", "true", "yes")
    detected = configured_services(settings) if given else []

    return Evidence(
        generated_at=now.isoformat().replace("+00:00", "Z"),
        project_id=project_id,
        pablo_version=os.environ.get("PABLO_VERSION", "unknown"),
        audit_row_count=audit_count,
        audit_practice_count=audit_practices,
        audit_oldest_ts=audit_oldest,
        audit_newest_ts=audit_newest,
        audit_retention_days=AUDIT_LOG_RETENTION_DAYS,
        daily_window_start=inventory["daily_window_start"],
        daily_window_end=inventory["daily_window_end"],
        daily_review_days=inventory["daily_days"],
        daily_review_missing=inventory["daily_missing"],
        monthly_review_months=inventory["monthly_months"],
        pentest_count_90d=inventory["pentest_count_90d"],
        heartbeat_count_30d=inventory["heartbeat_count_30d"],
        heartbeat_seen=inventory["heartbeat_seen"],
        last_daily_review=inventory["last_daily"],
        last_pentest=inventory["last_pentest"],
        last_heartbeat=inventory["last_heartbeat"],
        compliance_bucket=gcs_bucket,
        bucket_retention_days=retention_days,
        bucket_retention_locked=retention_locked,
        service_settings_given=given,
        named_services=named_services(os.environ.get(NAMED_SERVICES_ENV, "")),
        require_mfa=settings.require_mfa,
        mfa_skipped_in_development=settings.is_development,
        mfa_exempt_accounts=exempt,
        outside_services=[(s.name, s.receives, s.reads) for s in detected],
        other_model_prefixes=other_model_prefixes(settings) if given else [],
    )


def _audit_stats() -> tuple[int, int, str | None, str | None]:
    """Return (row_count, practice_count, oldest_ts_iso, newest_ts_iso).

    ``audit_logs`` lives in each practice's schema, so the stats are summed
    across every practice the daily log review covers. The first version
    queried an unqualified ``audit_logs`` with no schema on the path, which
    cannot resolve once every deployment runs practice schemas; it failed the
    quarterly run outright.

    A practice whose rows this connection cannot read (row-level security,
    when the job runs as a role without access) raises rather than counting
    as zero: a falsely small number in an auditor's document is worse than a
    run that fails and says why.
    """
    from sqlalchemy import text  # noqa: PLC0415

    from ..db import PLATFORM_SCHEMA, _validate_schema_name, get_engine  # noqa: PLC0415
    from .hipaa_log_review import _list_practice_schemas, audit_rows_hidden  # noqa: PLC0415

    total = 0
    oldest: datetime | None = None
    newest: datetime | None = None
    schemas = _list_practice_schemas()
    with get_engine().connect() as conn:
        for schema in schemas:
            _validate_schema_name(schema)
            # Operator job: schema validated by _validate_schema_name(); not web-reachable.
            # nosemgrep
            conn.execute(text(f"SET search_path = {schema}, {PLATFORM_SCHEMA}, public"))
            if audit_rows_hidden(conn, schema):
                raise RuntimeError(
                    f"audit_logs in {schema} has rows this connection cannot read; "
                    "run the attestation as a role that bypasses row-level security"
                )
            count, first, last = conn.execute(
                text('SELECT COUNT(*), MIN("timestamp"), MAX("timestamp") FROM audit_logs')
            ).one()
            total += int(count or 0)
            if first is not None and (oldest is None or first < oldest):
                oldest = first
            if last is not None and (newest is None or last > newest):
                newest = last
        conn.rollback()

    def _iso(ts: datetime | None) -> str | None:
        return ts.isoformat().replace("+00:00", "Z") if ts else None

    return total, len(schemas), _iso(oldest), _iso(newest)


def _daily_window(now: datetime) -> list[date]:
    """The whole UTC days the daily review is counted over, oldest first."""
    today = now.astimezone(UTC).date()
    return [today - timedelta(days=n) for n in range(DAILY_WINDOW_DAYS, 0, -1)]


def _review_inventory(names: list[str] | None, now: datetime) -> dict[str, Any]:
    """Count review runs from the report names under the review prefix.

    A run writes one file per practice, so files are not counted: the daily
    figure is the UTC days that have a daily report, the monthly one the
    calendar months that have a rollup. ``names`` is None when the listing
    failed, and every figure is then None.
    """
    window = _daily_window(now)
    inventory: dict[str, Any] = {
        "daily_window_start": window[0].isoformat(),
        "daily_window_end": window[-1].isoformat(),
        "daily_days": None,
        "daily_missing": None,
        "monthly_months": None,
        "last_daily": None,
    }
    if names is None:
        return inventory

    reports = [r for r in map(parse_review_report_name, names) if r is not None]
    daily = [r for r in reports if r.mode == DAILY]
    reviewed = {r.written_at.date() for r in daily}
    missing = [d.isoformat() for d in window if d not in reviewed]
    since = now - timedelta(days=MONTHLY_WINDOW_DAYS)
    months = {
        (r.written_at.year, r.written_at.month)
        for r in reports
        if r.mode == MONTHLY and r.written_at >= since
    }
    inventory["daily_days"] = len(window) - len(missing)
    inventory["daily_missing"] = missing
    inventory["monthly_months"] = len(months)
    # Practices reviewed in one run share a timestamp; the name settles the tie.
    latest = max(daily, key=lambda r: (r.written_at, r.name), default=None)
    inventory["last_daily"] = latest.name if latest else None
    return inventory


def _empty_inventory(now: datetime) -> dict[str, Any]:
    """What an installation with no compliance bucket has: nothing, and it is readable."""
    return _review_inventory([], now) | {
        "pentest_count_90d": 0,
        "heartbeat_count_30d": 0,
        "heartbeat_seen": False,
        "last_pentest": None,
        "last_heartbeat": None,
    }


def _unread_inventory(now: datetime) -> dict[str, Any]:
    """Every figure unread: the bucket could not be listed at all."""
    return _review_inventory(None, now) | {
        "pentest_count_90d": None,
        "heartbeat_count_30d": None,
        "heartbeat_seen": False,
        "last_pentest": None,
        "last_heartbeat": None,
    }


def _bucket_inventory(gcs_bucket: str, now: datetime) -> dict[str, Any]:
    """List evidence blobs under each routine's prefix and summarize."""
    try:
        # google.cloud is a namespace package that mypy cannot resolve
        from google.cloud import storage  # type: ignore[attr-defined]  # noqa: PLC0415
    except ImportError:
        logger.exception("google-cloud-storage not installed: the bucket cannot be read")
        return _unread_inventory(now)

    client = storage.Client()
    bucket = client.bucket(gcs_bucket)

    # One listing for the reviews: the reports sit a folder per practice deep.
    reviews = _list_blobs(bucket, REVIEW_PREFIX)
    pentest = _list_blobs(bucket, "pentest/")
    heartbeat = _list_blobs(bucket, "heartbeat/")

    names = None if reviews is None else [b.name for b in reviews]
    return _review_inventory(names, now) | {
        "pentest_count_90d": (
            None
            if pentest is None
            else _count_since(pentest, now - timedelta(days=PENTEST_WINDOW_DAYS))
        ),
        "heartbeat_count_30d": (
            None if heartbeat is None else _count_since(heartbeat, now - timedelta(days=30))
        ),
        "heartbeat_seen": bool(heartbeat),
        "last_pentest": _latest_name(pentest or []),
        "last_heartbeat": _latest_name(heartbeat or []),
    }


def _list_blobs(bucket: Any, prefix: str) -> list[Any] | None:
    """The blobs under ``prefix``, or None when the listing failed.

    None and an empty list are different answers: the report prints a failed
    listing as unread, never as a count of zero.
    """
    try:
        return list(bucket.list_blobs(prefix=prefix))
    except Exception:
        logger.exception("Failed to list %s: reported as unread", prefix)
        return None


def _count_since(blobs: list[Any], cutoff: datetime) -> int:
    return sum(1 for b in blobs if getattr(b, "time_created", None) and b.time_created >= cutoff)


def _latest_name(blobs: list[Any]) -> str | None:
    if not blobs:
        return None
    sorted_blobs = sorted(
        (b for b in blobs if getattr(b, "time_created", None)),
        key=lambda b: b.time_created,
        reverse=True,
    )
    return sorted_blobs[0].name if sorted_blobs else None


def _bucket_retention(gcs_bucket: str | None) -> tuple[int | None, bool | None]:
    if not gcs_bucket:
        return None, None
    try:
        # google.cloud is a namespace package that mypy cannot resolve
        from google.cloud import storage  # type: ignore[attr-defined]  # noqa: PLC0415
    except ImportError:
        return None, None
    try:
        bucket = storage.Client().get_bucket(gcs_bucket)
    except Exception:
        logger.exception("Failed to fetch bucket metadata")
        return None, None
    seconds = getattr(bucket, "retention_period", None)
    locked = getattr(bucket, "retention_policy_locked", None)
    days = int(seconds // 86400) if seconds else None
    return days, locked


def _figure(value: int | None) -> str:
    return UNREADABLE if value is None else f"{value:,}"


def _name(value: str | None, *, read: bool) -> str:
    if not read:
        return UNREADABLE
    return f"`{value}`" if value else "`(none)`"


def _yes_no(value: bool) -> str:
    return "yes" if value else "no"


def _services_table(e: Evidence) -> str:
    """The outside services: the ones detected from settings, then the ones named."""
    rows = [
        f"| {name} | {receives} | {', '.join(f'`{s.upper()}`' for s in reads) or 'always listed'} |"
        for name, receives, reads in e.outside_services
    ]
    rows += [f"| {name} | {receives} | {NAMED} |" for name, receives in e.named_services or []]
    parts = []
    if not e.service_settings_given:
        parts.append(
            f"**{NOT_GIVEN}** Set `{SETTINGS_GIVEN_ENV}=true` on a job that runs with them."
        )
    if e.named_services is None:
        parts.append(
            f"**The deployment's own list could not be read:** `{NAMED_SERVICES_ENV}` is not "
            "a JSON list of objects with a `name` and what it `receives`."
        )
    if rows:
        parts.append(
            "| Service | May receive | How it is known |\n|---|---|---|\n" + "\n".join(rows)
        )
    elif e.service_settings_given and e.named_services is not None:
        parts.append("None configured.")
    return "\n\n".join(parts)


def _second_factor(e: Evidence) -> str:
    if not e.service_settings_given:
        return f"**{NOT_GIVEN}**"
    return f"""| Setting | Value |
|---|---|
| A second factor is required (`REQUIRE_MFA`) | {_yes_no(e.require_mfa)} |
| The check is skipped because this is a development environment | {
        _yes_no(e.mfa_skipped_in_development)
    } |
| Accounts exempt from it (`E2E_TEST_EMAILS`, never in a production project) | {
        e.mfa_exempt_accounts
    } |

When it is required, the backend refuses a signed-in request whose sign-in
carried no second factor, on every route that asks for one. This run reads
the setting; it does not walk the routes."""


def _summary(e: Evidence) -> str:
    """Ten lines at most, for an owner who is not an engineer."""
    if e.daily_review_missing is None:
        reviews = f"Daily log reviews {UNREADABLE}: the report folder could not be listed."
    elif not e.daily_review_missing:
        reviews = f"A daily log review ran on each of the last {DAILY_WINDOW_DAYS} days."
    else:
        missing = e.daily_review_missing
        days = ", ".join(missing) if len(missing) <= _SUMMARY_DATES else "listed below"
        reviews = (
            f"GAP: {len(missing)} of the last {DAILY_WINDOW_DAYS} days had no daily log "
            f"review ({days})."
        )
    if e.pentest_count_90d is None:
        pentests = f"Security tests {UNREADABLE}."
    elif e.pentest_count_90d == 0:
        pentests = f"GAP: no security test report in the last {PENTEST_WINDOW_DAYS} days."
    else:
        pentests = (
            f"Security test reports in the last {PENTEST_WINDOW_DAYS} days: {e.pentest_count_90d}."
        )
    services = len(e.outside_services) + len(e.named_services or [])
    services_line = (
        f"- Outside services that may receive client data: {services}, listed under "
        "§ 164.314(a). Each needs a signed agreement (a BAA) before it is used."
    )
    lines = []
    if not e.service_settings_given:
        services_line = (
            f"- Outside services named by the deployment: {services}. The ones its "
            "settings switch on are not listed (see the gap below)."
        )
        lines.append(
            "- GAP: this job was not given the service's settings, so the outside services "
            "and the second-factor setting could not be checked."
        )
    if e.named_services is None:
        lines.append("- GAP: the deployment's own list of outside services could not be read.")
    return "\n".join(
        [
            "- This counts the evidence this installation kept. It is not an audit.",
            f"- Audit log: {e.audit_row_count:,} entries across "
            f"{e.audit_practice_count} practices.",
            f"- {reviews}",
            f"- Monthly log reviews in the last year: {_figure(e.monthly_review_months)}.",
            f"- {pentests}",
            services_line,
            "- This report does not say whether the reviews found anything. Read the "
            "review reports for that.",
            '- Sections marked "stated by policy" describe how Pablo is meant to be set '
            "up. This run did not check them.",
            *lines,
        ]
    )


def _render_markdown(e: Evidence) -> str:
    """Deterministic template. No LLM: every measured line traces to a queryable fact."""
    reviews_read = e.daily_review_days is not None
    daily_days = f"{e.daily_review_days} of {DAILY_WINDOW_DAYS}" if reviews_read else UNREADABLE
    if e.daily_review_missing is None:
        daily_missing = UNREADABLE
    else:
        daily_missing = ", ".join(e.daily_review_missing) or "none"
    if e.heartbeat_count_30d is None:
        last_heartbeat = heartbeat_count = UNREADABLE
    elif not e.heartbeat_seen:
        last_heartbeat = heartbeat_count = "not configured"
    else:
        last_heartbeat = _name(e.last_heartbeat, read=True)
        heartbeat_count = _figure(e.heartbeat_count_30d)
    retention_line = (
        f"{e.bucket_retention_days} days"
        + (" (LOCKED)" if e.bucket_retention_locked else " (not yet locked)")
        if e.bucket_retention_days is not None
        else "not configured"
    )
    if e.audit_retention_days >= HIPAA_RETENTION_FLOOR_DAYS:
        retention_floor = "meets"
    else:
        retention_floor = "is BELOW"
    other_models = (
        "\n\nModels are also configured with a provider prefix this codebase does not "
        f"know: {', '.join(f'`{p}`' for p in e.other_model_prefixes)}. Find out where those "
        "calls go; they are not in the table."
        if e.other_model_prefixes
        else ""
    )
    bucket = e.compliance_bucket or "<unconfigured>"
    return f"""# Pablo HIPAA Attestation Snapshot

Generated: {e.generated_at}
Project:   {e.project_id}
Version:   {e.pablo_version}

## In plain words

{_summary(e)}

## How to read this

This is a point-in-time snapshot, mapped to the HIPAA Security Rule
(45 CFR § 164 Subpart C) and NIST SP 800-66 r2. Each section is marked one
of two ways:

- **Measured by this run**: a count or a setting this job read from the
  running system: object listings, database queries, bucket metadata and
  the process's own settings. Re-run the job to verify.
- **Stated by policy, not checked by this run**: how Pablo is designed or
  meant to be deployed. Nothing here verifies it.

---

## § 164.308  Administrative Safeguards

### § 164.308(a)(1)(ii)(D) — Information System Activity Review

{MEASURED}

The log review job reads each practice's audit log, over a 24-hour window
(daily) and over a calendar month (monthly), and writes one report for
each practice under `gs://{bucket}/hipaa-log-review/`. How often it runs
is set by the deployment's scheduler. This run counts the reports it finds.

| Metric | Value |
|---|---|
| Days with a daily review, {e.daily_window_start} to {e.daily_window_end} | {daily_days} |
| Days in that window with no daily review | {daily_missing} |
| Months with a monthly rollup in last 365 days | {_figure(e.monthly_review_months)} |
| Most recent daily review | {_name(e.last_daily_review, read=reviews_read)} |

A review run writes one report for each practice, so days and months are
counted, not files. The window is the {DAILY_WINDOW_DAYS} whole UTC days before the
day this document was generated; that day's review may not have run yet.
These counts say that a review ran, not what it found.

### § 164.308(a)(8) — Evaluation (Pentest)

{MEASURED}

The penetration test job writes its reports under `gs://{bucket}/pentest/`.
How often it runs is set by the deployment. This run counts the reports
from the last {PENTEST_WINDOW_DAYS} days.

| Metric | Value |
|---|---|
| Pentests in last {PENTEST_WINDOW_DAYS} days | {_figure(e.pentest_count_90d)} |
| Most recent pentest | {_name(e.last_pentest, read=e.pentest_count_90d is not None)} |

Maps to **NIST SP 800-53 CA-8 (Penetration Testing)**.

---

## § 164.312  Technical Safeguards

### § 164.312(b) — Audit Controls

{MEASURED}

| Metric | Value |
|---|---|
| Rows in `audit_logs` | {e.audit_row_count:,} |
| Practices counted | {e.audit_practice_count} |
| Oldest entry | `{e.audit_oldest_ts or "(empty)"}` |
| Newest entry | `{e.audit_newest_ts or "(empty)"}` |
| Configured retention (days) | {e.audit_retention_days} |

Retention of {e.audit_retention_days} days {retention_floor} the HIPAA minimum
of 6 years (§ 164.316(b)(2)(i), {HIPAA_RETENTION_FLOOR_DAYS} days).

{STATED} Routes that touch client data write an `audit_logs` row through
one service, and the table holds ids, action names, timestamps and field
names, never names or free text. Both are rules of the codebase, kept by
its tests. This run counts the rows; it does not check that every route
writes one.

Maps to **NIST SP 800-53 AU-2, AU-6, AU-12**.

### § 164.312(a)(2)(i) — Unique User Identification

{STATED}

Every user record has an id of its own, assigned by the system, and a
session is tied to that id. Sign-in is handled by the deployment's
identity provider.

### § 164.312(d) — Person/Entity Authentication

{MEASURED}

{_second_factor(e)}

{STATED} Which second factors are offered (an authenticator-app code, a
passkey) and the password rules are set in the identity provider. The
install script for a single-server deployment sets a minimum password
length of 15 there (`deploy/vm/lib/identity.sh`).

### § 164.312(e)(1) — Transmission Security

{STATED}

Pablo is meant to be served over HTTPS only and to reach its database over
an encrypted connection. Both depend on how the deployment is hosted.

### At-rest encryption (§ 164.312(a)(2)(iv))

{STATED}

Pablo keeps client data in the deployment's database, object storage and
secret store, and relies on each to encrypt what it holds. Whether they do,
and with whose keys, is a setting of the hosting account.

---

## § 164.314  Organizational Requirements

### § 164.314(a) — Business Associate Contracts

{MEASURED}

The services outside the database that may receive client data: the ones
switched on in this process's settings, and the ones the deployment names
itself.

{_services_table(e)}{other_models}

**Sign a BAA with each provider named above before it is used with client
data.** This run reads settings; it cannot tell whether an agreement is
signed.

Settings cannot show what a deployment adds in code (its own email or
text-message gateway, a model provider of its own). A deployment names
those itself in `{NAMED_SERVICES_ENV}`; this run prints them as given and
does not detect them. Services that hold no client data are not listed.

---

## § 164.316  Policies, Procedures, and Documentation

### § 164.316(b)(2)(i) — Retention of Documentation (6-year minimum)

{MEASURED}

The compliance reports bucket (`gs://{bucket}`) has a retention policy of
**{retention_line}**. A locked policy cannot be shortened for the
configured period.

{STATED} An audit log row carries an `expires_at` {e.audit_retention_days}
days after it is written. Rows past that date are deleted by the audit
retention job (`app.jobs.audit_retention_cron`) when the deployment
schedules it. This run does not check that it is scheduled.

---

## Pipeline health

{MEASURED}

| Signal | Last observed |
|---|---|
| Most recent heartbeat file | {last_heartbeat} |
| Heartbeat files in last 30 days | {heartbeat_count} |

The heartbeat job writes one file each time it runs. "not configured"
means no heartbeat file exists at all.

{STATED} A deployment should alert on the ERROR line a log review writes
for a HIGH finding, and when no review has completed for more than a day.
Whether those alerts exist is not checked by this run.

---

## References

- HIPAA Security Rule: 45 CFR § 164 Subpart C
- NIST SP 800-66 r2 (February 2024): Implementing the HIPAA Security Rule
- NIST SP 800-53 r5: Security and Privacy Controls for Information Systems

---

*This document is generated by ``backend/app/jobs/hipaa_attestation.py``
and is reproducible. To regenerate, run the job again:*

```
python -m app.jobs.hipaa_attestation
```
"""


def _write_report(report: str, gcs_bucket: str | None) -> str:
    ts = datetime.now(UTC).strftime("%Y-%m-%d")
    filename = f"attestations/{ts}.md"
    if not gcs_bucket:
        logger.warning("COMPLIANCE_REPORT_BUCKET unset — printing attestation to stdout")
        sys.stdout.write(report + "\n")
        return f"stdout://{filename}"
    try:
        # google.cloud is a namespace package that mypy cannot resolve
        from google.cloud import storage  # type: ignore[attr-defined]  # noqa: PLC0415
    except ImportError:
        logger.exception("google-cloud-storage not installed — cannot upload")
        raise

    client = storage.Client()
    client.bucket(gcs_bucket).blob(filename).upload_from_string(
        report, content_type="text/markdown"
    )
    return f"gs://{gcs_bucket}/{filename}"


if __name__ == "__main__":
    sys.exit(run())
