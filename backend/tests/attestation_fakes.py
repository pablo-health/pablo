# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A made-up compliance bucket and the evidence an attestation is rendered from."""

import json
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

from app.jobs import hipaa_attestation
from app.jobs.hipaa_attestation import Evidence
from app.jobs.review_report_paths import parse_review_report_name, run_record_name

# A Thursday noon, so "the 30 whole UTC days before today" is 2026-03-17 to 2026-04-15.
NOW = datetime(2026, 4, 16, 12, 0, tzinfo=UTC)

#: What a run record holds: the parsed object, or an exception the read raises.
Records = dict[str, dict[str, object] | Exception | str]


def evidence(**overrides) -> Evidence:  # type: ignore[no-untyped-def]
    defaults = {
        "generated_at": "2026-04-17T12:00:00Z",
        "project_id": "example-project",
        "pablo_version": "v1.2.3",
        "audit_row_count": 1234,
        "audit_practice_count": 3,
        "audit_oldest_ts": "2025-10-01T00:00:00Z",
        "audit_newest_ts": "2026-04-17T11:59:00Z",
        "audit_retention_days": 2555,
        "daily_window_start": "2026-03-17",
        "daily_window_end": "2026-04-15",
        "daily_review_days": 29,
        "daily_review_missing": ["2026-04-02"],
        "daily_review_incomplete": [],
        "daily_review_unconfirmed": [],
        "monthly_review_months": 6,
        "monthly_review_partial": [],
        "pentest_count_90d": 12,
        "heartbeat_count_30d": 4,
        "heartbeat_seen": True,
        "last_daily_review": "hipaa-log-review/practice_a/daily/2026-04-15T07-00-00Z.md",
        "last_pentest": "pentest/2026-04-14T02-00-00Z-0a1b2c3d.md",
        "last_heartbeat": "heartbeat/2026-04-14T09-00-00Z.txt",
        "compliance_bucket": "example-compliance-reports",
        "bucket_retention_days": 2555,
        "bucket_retention_locked": True,
        "service_settings_given": True,
        "named_services": [],
        "require_mfa": True,
        "mfa_skipped_in_development": False,
        "mfa_exempt_accounts": 0,
        "outside_services": [
            (
                "AI models on Google Cloud Vertex AI",
                "The text a model is asked about",
                ("ai_model",),
            )
        ],
        "other_model_prefixes": [],
    }
    defaults.update(overrides)
    return Evidence(**defaults)


def fake_blob(name: str, time_created: datetime) -> MagicMock:
    blob = MagicMock()
    blob.name = name
    blob.time_created = time_created
    return blob


def run_records_for(names: list[str], **flaws: list[str]) -> Records:
    """The run record each run behind ``names`` would have written, all practices covered.

    One record for each (mode, moment) the reports share, as one run writes.
    ``flaws`` adds practices to ``failed`` or ``blind`` on every record.
    """
    runs: dict[tuple[str, datetime], list[str]] = {}
    for report in filter(None, map(parse_review_report_name, names)):
        runs.setdefault((report.mode, report.written_at), []).append(report.schema or "practice")
    return {
        run_record_name(written_at): {
            "mode": mode,
            "reviewed": sorted(schemas),
            "already_reviewed": [],
            "failed": flaws.get("failed", []),
            "blind": flaws.get("blind", []),
            "not_ready": [],
        }
        for (mode, written_at), schemas in runs.items()
    }


class Bucket:
    """A bucket that lists the given names, or fails for the prefixes in ``broken``.

    Every object was created at ``NOW`` whatever its name says, as an object
    rewritten today is: a count has to come from what it is, not when it
    was last written.
    """

    def __init__(
        self, names: list[str], broken: tuple[str, ...] = (), records: Records | None = None
    ) -> None:
        self.records = records or {}
        self.names, self.broken = [*names, *self.records], broken
        self.downloads: list[str] = []

    def _blob(self, name: str) -> MagicMock:
        blob = fake_blob(name, NOW)

        def download() -> bytes:
            self.downloads.append(name)
            content = self.records[name]
            if isinstance(content, Exception):
                raise content
            return content.encode() if isinstance(content, str) else json.dumps(content).encode()

        blob.download_as_bytes.side_effect = download
        return blob

    def list_blobs(self, prefix: str) -> list[MagicMock]:
        if prefix in self.broken:
            raise RuntimeError("listing refused")
        return [self._blob(n) for n in self.names if n.startswith(prefix)]


def inventory_for(bucket: Bucket) -> dict[str, object]:
    client = MagicMock()
    client.bucket.return_value = bucket
    with patch("google.cloud.storage.Client", return_value=client):
        return hipaa_attestation._bucket_inventory("b", NOW)


def report_for(
    names: list[str], broken: tuple[str, ...] = (), records: Records | None = None
) -> str:
    """The attestation an installation with these bucket objects gets."""
    inventory = inventory_for(Bucket(names, broken, records))
    return hipaa_attestation._render_markdown(
        evidence(
            daily_window_start=inventory["daily_window_start"],
            daily_window_end=inventory["daily_window_end"],
            daily_review_days=inventory["daily_days"],
            daily_review_missing=inventory["daily_missing"],
            daily_review_incomplete=inventory["daily_incomplete"],
            daily_review_unconfirmed=inventory["daily_unconfirmed"],
            monthly_review_months=inventory["monthly_months"],
            monthly_review_partial=inventory["monthly_partial"],
            pentest_count_90d=inventory["pentest_count_90d"],
            heartbeat_count_30d=inventory["heartbeat_count_30d"],
            heartbeat_seen=inventory["heartbeat_seen"],
            last_daily_review=inventory["last_daily"],
            last_pentest=inventory["last_pentest"],
            last_heartbeat=inventory["last_heartbeat"],
        )
    )


def reviewed_report(names: list[str], broken: tuple[str, ...] = ()) -> str:
    """The attestation when every run behind ``names`` left a clean run record."""
    return report_for(names, broken, run_records_for(names))


def row(report: str, label: str) -> str:
    """The value cell of the table row whose label starts with ``label``."""
    [line] = [ln for ln in report.splitlines() if ln.startswith(f"| {label}")]
    return line.split("|")[2].strip()


def summary_lines(report: str) -> list[str]:
    body = report.split("## In plain words")[1].split("## How to read this", maxsplit=1)[0]
    return [line for line in body.splitlines() if line.strip()]
