# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Tests for HIPAA attestation document generator."""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from app.jobs import hipaa_attestation, hipaa_log_review
from app.jobs.attestation_services import (
    CREDENTIALS,
    NOT_A_RECIPIENT,
    SERVICES,
    configured_services,
    named_services,
    other_model_prefixes,
    provider_shaped,
)
from app.jobs.hipaa_attestation import Evidence
from app.jobs.review_report_paths import (
    DAILY,
    MONTHLY,
    parse_review_report_name,
    review_report_name,
)
from app.settings import Settings

# A Thursday noon, so "the 30 whole UTC days before today" is 2026-03-17 to 2026-04-15.
NOW = datetime(2026, 4, 16, 12, 0, tzinfo=UTC)


def _evidence(**overrides) -> Evidence:  # type: ignore[no-untyped-def]
    defaults = {
        "generated_at": "2026-04-17T12:00:00Z",
        "project_id": "pablohealth-test",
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
        "monthly_review_months": 6,
        "pentest_count_90d": 12,
        "heartbeat_count_30d": 4,
        "heartbeat_seen": True,
        "last_daily_review": "hipaa-log-review/practice_a/daily/2026-04-17T07-00-00Z.md",
        "last_pentest": "pentest/2026-04-14T02-00-00Z.md",
        "last_heartbeat": "heartbeat/2026-04-14T09-00-00Z.txt",
        "compliance_bucket": "pablohealth-test-compliance-reports",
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


class TestRenderMarkdown:
    def test_contains_hipaa_citations(self) -> None:
        md = hipaa_attestation._render_markdown(_evidence())
        for citation in (
            "§ 164.308(a)(1)(ii)(D)",
            "§ 164.308(a)(8)",
            "§ 164.312(b)",
            "§ 164.312(d)",
            "§ 164.312(e)(1)",
            "§ 164.314(a)",
            "§ 164.316(b)(2)(i)",
        ):
            assert citation in md, f"missing citation: {citation}"

    def test_includes_nist_references(self) -> None:
        md = hipaa_attestation._render_markdown(_evidence())
        assert "NIST SP 800-66" in md
        assert "NIST SP 800-53" in md

    def test_includes_audit_stats(self) -> None:
        md = hipaa_attestation._render_markdown(_evidence(audit_row_count=42))
        assert "42" in md

    def test_reports_retention_locked_status(self) -> None:
        md_locked = hipaa_attestation._render_markdown(_evidence(bucket_retention_locked=True))
        assert "LOCKED" in md_locked
        md_unlocked = hipaa_attestation._render_markdown(_evidence(bucket_retention_locked=False))
        assert "not yet locked" in md_unlocked

    def test_handles_empty_bucket_gracefully(self) -> None:
        md = hipaa_attestation._render_markdown(
            _evidence(
                compliance_bucket=None,
                bucket_retention_days=None,
                bucket_retention_locked=None,
                last_daily_review=None,
                last_pentest=None,
                last_heartbeat=None,
            )
        )
        assert "(none)" in md
        assert "<unconfigured>" in md
        assert "not configured" in md

    def test_retention_flags_hipaa_6_year_floor(self) -> None:
        md = hipaa_attestation._render_markdown(_evidence(audit_retention_days=2555))
        assert "6 years" in md
        assert "2190" in md


class TestBucketInventory:
    def test_counts_blobs_within_window(self) -> None:
        now = datetime.now(UTC)
        blobs = [
            _fake_blob("heartbeat/a.txt", now - timedelta(days=5)),
            _fake_blob("heartbeat/b.txt", now - timedelta(days=20)),
            _fake_blob("heartbeat/c.txt", now - timedelta(days=45)),
        ]
        assert hipaa_attestation._count_since(blobs, now - timedelta(days=30)) == 2

    def test_latest_name_by_time_created(self) -> None:
        now = datetime.now(UTC)
        blobs = [
            _fake_blob("old.txt", now - timedelta(days=30)),
            _fake_blob("newer.txt", now - timedelta(days=2)),
            _fake_blob("newest.txt", now - timedelta(hours=1)),
        ]
        assert hipaa_attestation._latest_name(blobs) == "newest.txt"

    def test_latest_name_empty(self) -> None:
        assert hipaa_attestation._latest_name([]) is None


class _Bucket:
    """A bucket that lists the given names, or fails for the prefixes in ``broken``."""

    def __init__(self, names: list[str], broken: tuple[str, ...] = ()) -> None:
        self.names, self.broken = names, broken

    def list_blobs(self, prefix: str) -> list[MagicMock]:
        if prefix in self.broken:
            raise RuntimeError("listing refused")
        return [_fake_blob(n, NOW) for n in self.names if n.startswith(prefix)]


def _report_for(names: list[str], broken: tuple[str, ...] = ()) -> str:
    """The attestation an installation with these bucket objects gets."""
    client = MagicMock()
    client.bucket.return_value = _Bucket(names, broken)
    with patch("google.cloud.storage.Client", return_value=client):
        inventory = hipaa_attestation._bucket_inventory("b", NOW)
    return hipaa_attestation._render_markdown(
        _evidence(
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
        )
    )


def _written_by_the_review_job(
    monkeypatch: pytest.MonkeyPatch, mode: str, schema: str | None, when: datetime
) -> str:
    """The object name the review job itself gives a report written at ``when``."""

    class _At(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[no-untyped-def,override]
            return when.astimezone(tz)

    monkeypatch.setattr(hipaa_log_review, "datetime", _At)
    uri = hipaa_log_review._write_report("body", None, review_mode=mode, tenant_schema=schema)
    return uri.removeprefix("stdout://")


def _row(report: str, label: str) -> str:
    """The value cell of the table row whose label starts with ``label``."""
    [line] = [ln for ln in report.splitlines() if ln.startswith(f"| {label}")]
    return line.split("|")[2].strip()


class TestReviewCounts:
    def test_two_practices_over_three_days_are_three_days(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        days = [NOW - timedelta(days=n, hours=5) for n in (1, 2, 3)]
        names = [
            _written_by_the_review_job(monkeypatch, DAILY, schema, day)
            for day in days
            for schema in ("practice_a", "practice_b")
        ]
        capsys.readouterr()
        assert len(names) == 6

        report = _report_for(names)

        assert _row(report, "Days with a daily review") == "3 of 30"
        assert "2026-03-17 to 2026-04-15" in report
        assert _row(report, "Most recent daily review") == f"`{names[1]}`"

    def test_the_days_with_no_review_are_listed_by_date(self) -> None:
        reviewed = [NOW - timedelta(days=n) for n in range(1, 31) if n not in (4, 11)]
        names = [review_report_name(DAILY, day, "practice_a") for day in reviewed]

        report = _report_for(names)

        assert _row(report, "Days with a daily review") == "28 of 30"
        assert _row(report, "Days in that window with no daily review") == "2026-04-05, 2026-04-12"

    def test_no_gap_prints_none(self) -> None:
        names = [
            review_report_name(DAILY, NOW - timedelta(days=n), "practice_a") for n in range(1, 31)
        ]

        report = _report_for(names)

        assert _row(report, "Days with a daily review") == "30 of 30"
        assert _row(report, "Days in that window with no daily review") == "none"

    def test_the_day_is_the_utc_day_and_today_is_not_in_the_window(self) -> None:
        late_yesterday = datetime(2026, 4, 15, 23, 59, 59, tzinfo=UTC)
        early_today = datetime(2026, 4, 16, 0, 0, 1, tzinfo=UTC)
        names = [
            review_report_name(DAILY, late_yesterday, "practice_a"),
            review_report_name(DAILY, early_today, "practice_a"),
        ]

        report = _report_for(names)

        assert _row(report, "Days with a daily review") == "1 of 30"
        assert "2026-04-15" not in _row(report, "Days in that window with no daily review")

    def test_a_run_with_no_schema_still_counts(self) -> None:
        day = NOW - timedelta(days=2)
        flat = review_report_name(DAILY, day)
        assert flat == "hipaa-log-review/daily/2026-04-14T12-00-00Z.md"

        report = _report_for([flat, review_report_name(MONTHLY, day)])

        assert _row(report, "Days with a daily review") == "1 of 30"
        assert _row(report, "Months with a monthly rollup") == "1"

    def test_monthly_rollups_count_months_not_practices(self) -> None:
        names = [
            review_report_name(MONTHLY, datetime(2026, month, 1, 6, tzinfo=UTC), schema)
            for month in (2, 3, 4)
            for schema in ("practice_a", "practice_b")
        ] + [review_report_name(MONTHLY, datetime(2025, 3, 1, 6, tzinfo=UTC), "practice_a")]

        assert _row(_report_for(names), "Months with a monthly rollup") == "3"

    def test_run_records_and_invariant_reports_are_not_reviews(self) -> None:
        day = NOW - timedelta(days=1)
        names = [
            "hipaa-log-review/runs/2026-04-15T07-00-00Z.json",
            review_report_name("invariants", day),
            "hipaa-log-review/practice_a/daily/notes.md",
            "hipaa-log-review/practice_a/weekly/2026-04-15T07-00-00Z.md",
            "hipaa-log-review/practice_a/daily/extra/2026-04-15T07-00-00Z.md",
        ]

        report = _report_for(names)

        assert _row(report, "Days with a daily review") == "0 of 30"
        assert _row(report, "Months with a monthly rollup") == "0"
        assert _row(report, "Most recent daily review") == "`(none)`"

    def test_a_listing_that_fails_is_unread_not_zero(self) -> None:
        names = [review_report_name(DAILY, NOW - timedelta(days=1), "practice_a")]

        report = _report_for(names, broken=("hipaa-log-review/", "pentest/", "heartbeat/"))

        for label in (
            "Days with a daily review",
            "Days in that window with no daily review",
            "Months with a monthly rollup",
            "Most recent daily review",
            "Pentests in last 90 days",
            "Most recent pentest",
            "Most recent heartbeat file",
            "Heartbeat files in last 30 days",
        ):
            assert _row(report, label) == "could not be read", label

    def test_one_failed_listing_leaves_the_others_as_read(self) -> None:
        names = [review_report_name(DAILY, NOW - timedelta(days=1), "practice_a")]

        report = _report_for(names, broken=("pentest/",))

        assert _row(report, "Days with a daily review") == "1 of 30"
        assert _row(report, "Pentests in last 90 days") == "could not be read"

    def test_no_heartbeat_file_at_all_is_not_configured(self) -> None:
        report = _report_for([])

        assert _row(report, "Most recent heartbeat file") == "not configured"
        assert _row(report, "Heartbeat files in last 30 days") == "not configured"

    def test_a_heartbeat_file_is_reported(self) -> None:
        report = _report_for(["heartbeat/2026-04-13T09-00-00Z.txt"])

        assert _row(report, "Most recent heartbeat file") == "`heartbeat/2026-04-13T09-00-00Z.txt`"
        assert _row(report, "Heartbeat files in last 30 days") == "1"


class TestReviewReportNames:
    @pytest.mark.parametrize("schema", ["practice_a", None])
    @pytest.mark.parametrize("mode", [DAILY, MONTHLY])
    def test_a_built_name_reads_back(self, mode: str, schema: str | None) -> None:
        when = datetime(2026, 4, 15, 7, 0, 3, tzinfo=UTC)

        parsed = parse_review_report_name(review_report_name(mode, when, schema))

        assert parsed is not None
        assert (parsed.mode, parsed.schema, parsed.written_at) == (mode, schema, when)

    @pytest.mark.parametrize(
        "name",
        [
            "hipaa-log-review/runs/2026-04-15T07-00-00Z.json",
            "hipaa-log-review/invariants/2026-04-15T07-00-00Z.md",
            "hipaa-log-review//daily/2026-04-15T07-00-00Z.md",
            "hipaa-log-review/practice_a/daily/2026-04-15.md",
            "hipaa-log-review/practice_a/daily/2026-13-40T07-00-00Z.md",
            "pentest/daily/2026-04-15T07-00-00Z.md",
        ],
    )
    def test_anything_else_is_not_a_review(self, name: str) -> None:
        assert parse_review_report_name(name) is None


def _settings(**overrides: object) -> Settings:
    """Settings as a bare deployment has them, with ``overrides``."""
    fields: dict[str, object] = {"database_url": "postgresql://u:p@localhost/db", **overrides}
    return Settings(_env_file=None, **fields)  # type: ignore[arg-type]


def _switched_on(**overrides: object) -> list[str]:
    return [service.name for service in configured_services(_settings(**overrides))]


class TestOutsideServices:
    def test_a_bare_deployment_lists_what_its_defaults_reach(self) -> None:
        assert _switched_on() == [
            "AI models on Google Cloud Vertex AI",
            "Text recognition by Google Document AI",
            "File storage on Google Cloud Storage",
            "Claims clearinghouse, once the deployment or a practice connects an account",
        ]

    @pytest.mark.parametrize(
        ("overrides", "service"),
        [
            ({"ai_fallbacks": {"note_generation": "bedrock:some-model"}}, "Amazon Bedrock"),
            ({"ai_models": {"chat": "anthropic-direct:some-model"}}, "Anthropic's API"),
            ({"transcription_enabled": True}, "Transcription by AssemblyAI"),
            ({"file_storage_provider": "s3"}, "Amazon S3"),
            ({"email_backend": "smtp"}, "Email through an SMTP server"),
            ({"portal_invite_delivery": "smtp"}, "Email through an SMTP server"),
            ({"stripe_patient_billing_publishable_key": "pk"}, "Card payments by Stripe"),
            ({"google_calendar_client_id": "id"}, "Google Calendar"),
            ({"google_drive_client_id": "id"}, "Google Drive"),
            ({"telehealth_providers_enabled": "manual,zoom"}, "Video meetings"),
            ({"note_generation_base_url": "http://stand-in"}, "A stand-in origin"),
        ],
    )
    def test_a_service_appears_when_its_setting_is_on(
        self, overrides: dict[str, object], service: str
    ) -> None:
        assert not [name for name in _switched_on() if service in name]
        assert [name for name in _switched_on(**overrides) if service in name]

    def test_no_row_waits_for_a_key_the_job_is_not_given(self) -> None:
        """A job carries no vendor secrets, so a secret's absence must hide nothing."""
        settings = _settings(
            ai_models={"chat": "anthropic-direct:some-model"},
            transcription_enabled=True,
            stripe_patient_billing_publishable_key="pk",
        )
        assert not [key for key in CREDENTIALS if getattr(settings, key)]

        names = [service.name for service in configured_services(settings)]

        for service in ("Anthropic's API", "AssemblyAI", "Stripe", "Claims clearinghouse"):
            assert [name for name in names if service in name], service
        for row in SERVICES:
            assert not set(row.reads) & set(CREDENTIALS), row.name

    def test_self_hosted_transcription_sends_nothing_out(self) -> None:
        names = _switched_on(transcription_enabled=True, transcription_provider="whisper")
        assert "Transcription by AssemblyAI" not in names

    def test_switching_text_recognition_off_removes_it(self) -> None:
        assert "Text recognition by Google Document AI" not in _switched_on(
            allow_document_ai_ocr=False
        )

    def test_a_model_prefix_nobody_knows_is_called_out(self) -> None:
        settings = _settings(ai_fallbacks={"chat": "elsewhere:model-a, google:model-b"})
        assert other_model_prefixes(settings) == ["elsewhere"]
        report = hipaa_attestation._render_markdown(_evidence(other_model_prefixes=["elsewhere"]))
        assert "`elsewhere`" in report
        assert "not in the table" in report

    def test_every_provider_setting_has_a_row_or_a_reason(self) -> None:
        """A new integration cannot ship without a line in the report."""
        read = {name for service in SERVICES for name in service.reads}
        shaped = {name for name in Settings.model_fields if provider_shaped(name)}

        assert shaped - read - set(CREDENTIALS) - set(NOT_A_RECIPIENT) == set()

    def test_no_row_or_reason_names_a_setting_that_is_gone(self) -> None:
        read = {name for service in SERVICES for name in service.reads}

        listed = read | set(NOT_A_RECIPIENT) | set(CREDENTIALS)
        assert listed - set(Settings.model_fields) == set()
        assert read & set(NOT_A_RECIPIENT) == set()
        assert set(CREDENTIALS) & (read | set(NOT_A_RECIPIENT)) == set()
        rows = [service.name for service in SERVICES]
        for key, unlocks in CREDENTIALS.items():
            assert [name for name in rows if name.startswith(unlocks)], key

    def test_the_table_names_what_each_row_read(self) -> None:
        report = hipaa_attestation._render_markdown(
            _evidence(
                outside_services=[
                    ("Email through an SMTP server", "Messages", ("email_backend",)),
                    ("Claims clearinghouse", "Claims and eligibility", ()),
                ]
            )
        )
        assert "| Service | May receive | How it is known |" in report
        assert "| Email through an SMTP server | Messages | `EMAIL_BACKEND` |" in report
        assert "| Claims clearinghouse | Claims and eligibility | always listed |" in report
        assert "Sign a BAA with each provider named above" in report

    def test_nothing_switched_on_says_so(self) -> None:
        report = hipaa_attestation._render_markdown(_evidence(outside_services=[]))
        assert "None configured." in report
        assert "| Service | May receive |" not in report

    def test_a_job_without_the_services_settings_says_so_and_builds_no_table(self) -> None:
        report = hipaa_attestation._render_markdown(
            _evidence(service_settings_given=False, outside_services=[])
        )

        assert report.count(hipaa_attestation.NOT_GIVEN) == 2
        assert "| Service | May receive |" not in report
        assert "None configured." not in report
        assert "A second factor is required" not in report
        assert (
            "- GAP: this job was not given the service's settings, so the outside services "
            "and the second-factor setting could not be checked."
        ) in _summary_lines(report)
        assert len(_summary_lines(report)) <= 10

    def test_the_job_reads_the_services_only_when_it_says_it_has_them(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(hipaa_attestation, "_audit_stats", lambda: (0, 0, None, None))
        monkeypatch.delenv(hipaa_attestation.SETTINGS_GIVEN_ENV, raising=False)
        monkeypatch.delenv(hipaa_attestation.NAMED_SERVICES_ENV, raising=False)

        without = hipaa_attestation._gather_evidence(gcs_bucket=None, project_id="p")

        assert without.service_settings_given is False
        assert without.outside_services == []
        assert hipaa_attestation.NOT_GIVEN in hipaa_attestation._render_markdown(without)

        monkeypatch.setenv(hipaa_attestation.SETTINGS_GIVEN_ENV, "true")
        monkeypatch.setenv(
            hipaa_attestation.NAMED_SERVICES_ENV, '[{"name": "A mail gateway", "receives": "Mail"}]'
        )
        given = hipaa_attestation._gather_evidence(gcs_bucket=None, project_id="p")

        assert given.service_settings_given is True
        assert "AI models on Google Cloud Vertex AI" in [n for n, _, _ in given.outside_services]
        assert given.named_services == [("A mail gateway", "Mail")]

    def test_services_the_deployment_names_are_printed_as_named(self) -> None:
        named = named_services(
            '[{"name": "A mail gateway", "receives": "Addresses and\\n message text | more"}]'
        )
        assert named == [("A mail gateway", "Addresses and message text / more")]

        evidence = _evidence(named_services=named)
        report = hipaa_attestation._render_markdown(evidence)

        assert (
            "| A mail gateway | Addresses and message text / more | "
            "named by the deployment, not detected |" in report
        )
        total = len(evidence.outside_services) + 1
        assert f"Outside services that may receive client data: {total}," in report

    def test_named_services_still_print_when_the_settings_were_not_given(self) -> None:
        report = hipaa_attestation._render_markdown(
            _evidence(
                service_settings_given=False,
                outside_services=[],
                named_services=[("A mail gateway", "Addresses")],
            )
        )

        assert "| A mail gateway | Addresses | named by the deployment, not detected |" in report
        assert "- Outside services named by the deployment: 1." in report

    @pytest.mark.parametrize(
        "raw",
        [
            "not json",
            '{"name": "x", "receives": "y"}',
            '[{"name": "x"}]',
            '[{"name": "", "receives": "y"}]',
            '["x"]',
            '[{"name": "x", "receives": 3}]',
        ],
    )
    def test_a_malformed_list_is_a_gap_and_never_breaks_the_run(self, raw: str) -> None:
        assert named_services(raw) is None

        report = hipaa_attestation._render_markdown(_evidence(named_services=None))

        assert "could not be read:** `ATTESTATION_NAMED_SERVICES`" in report
        assert "- GAP: the deployment's own list of outside services could not be read." in (
            _summary_lines(report)
        )
        assert "None configured." not in report

    def test_no_named_services_is_an_empty_list(self) -> None:
        assert named_services("") == []
        assert named_services("  ") == []
        assert named_services("[]") == []

    def test_both_gaps_together_still_fit_the_summary(self) -> None:
        report = hipaa_attestation._render_markdown(
            _evidence(service_settings_given=False, outside_services=[], named_services=None)
        )

        assert len(_summary_lines(report)) == 10


def _summary_lines(report: str) -> list[str]:
    body = report.split("## In plain words")[1].split("## How to read this", maxsplit=1)[0]
    return [line for line in body.splitlines() if line.strip()]


class TestPlainSummary:
    def test_it_is_ten_lines_at_most_and_says_what_it_does_not_cover(self) -> None:
        lines = _summary_lines(hipaa_attestation._render_markdown(_evidence()))

        assert len(lines) <= 10
        assert any("does not say whether the reviews found anything" in line for line in lines)
        assert any("It is not an audit" in line for line in lines)

    def test_missing_days_and_no_pentest_are_gaps(self) -> None:
        report = hipaa_attestation._render_markdown(
            _evidence(
                daily_review_days=28,
                daily_review_missing=["2026-04-05", "2026-04-12"],
                pentest_count_90d=0,
            )
        )
        gaps = [line for line in _summary_lines(report) if "GAP" in line]

        assert gaps == [
            "- GAP: 2 of the last 30 days had no daily log review (2026-04-05, 2026-04-12).",
            "- GAP: no security test report in the last 90 days.",
        ]

    def test_many_missing_days_are_counted_and_listed_below(self) -> None:
        missing = [f"2026-04-{day:02d}" for day in range(1, 9)]
        report = hipaa_attestation._render_markdown(
            _evidence(daily_review_days=22, daily_review_missing=missing)
        )

        assert "- GAP: 8 of the last 30 days had no daily log review (listed below)." in report
        assert ", ".join(missing) in report

    def test_no_gap_says_every_day_had_a_review(self) -> None:
        report = hipaa_attestation._render_markdown(
            _evidence(daily_review_days=30, daily_review_missing=[])
        )

        assert not [line for line in _summary_lines(report) if "GAP" in line]
        assert "- A daily log review ran on each of the last 30 days." in report

    def test_an_unread_folder_is_not_reported_as_all_clear(self) -> None:
        report = hipaa_attestation._render_markdown(
            _evidence(daily_review_days=None, daily_review_missing=None, pentest_count_90d=None)
        )
        lines = _summary_lines(report)

        assert any("Daily log reviews could not be read" in line for line in lines)
        assert any("Security tests could not be read" in line for line in lines)


class TestSectionMarkers:
    def test_every_section_says_whether_this_run_measured_it(self) -> None:
        report = hipaa_attestation._render_markdown(_evidence())
        sections = [*report.split("\n### ")[1:], report.split("## Pipeline health")[1]]

        assert len(sections) == 10
        for section in sections:
            title = section.splitlines()[0]
            first = next(line for line in section.splitlines()[1:] if line.strip())
            assert first in (hipaa_attestation.MEASURED, hipaa_attestation.STATED), title

    def test_the_second_factor_rows_come_from_settings(self) -> None:
        report = hipaa_attestation._render_markdown(
            _evidence(require_mfa=False, mfa_skipped_in_development=True, mfa_exempt_accounts=2)
        )

        assert _row(report, "A second factor is required") == "no"
        assert _row(report, "The check is skipped") == "yes"
        assert _row(report, "Accounts exempt from it") == "2"

    def test_retention_below_six_years_is_said(self) -> None:
        report = hipaa_attestation._render_markdown(_evidence(audit_retention_days=365))

        assert "Retention of 365 days is BELOW the HIPAA minimum" in report

    def test_claims_the_job_cannot_check_are_gone(self) -> None:
        report = hipaa_attestation._render_markdown(_evidence())

        for claim in ("api.anthropic.com", "no separate AI-vendor BAA", "future work", "30 hours"):
            assert claim not in report


class TestWriteReport:
    def test_stdout_when_no_bucket(self, capsys) -> None:  # type: ignore[no-untyped-def]
        uri = hipaa_attestation._write_report("# body\n", gcs_bucket=None)
        assert uri.startswith("stdout://")
        assert "# body" in capsys.readouterr().out

    def test_gcs_upload_when_bucket_set(self) -> None:
        mock_client = MagicMock()
        mock_blob = MagicMock()
        mock_client.bucket.return_value.blob.return_value = mock_blob
        with patch("google.cloud.storage.Client", return_value=mock_client):
            uri = hipaa_attestation._write_report("body", gcs_bucket="b")
        assert uri.startswith("gs://b/attestations/")
        mock_blob.upload_from_string.assert_called_once_with("body", content_type="text/markdown")


def _fake_blob(name: str, time_created: datetime) -> MagicMock:
    blob = MagicMock()
    blob.name = name
    blob.time_created = time_created
    return blob
