# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Tests for HIPAA attestation document generator."""

from unittest.mock import MagicMock, patch

import pytest
from app.jobs import hipaa_attestation
from app.jobs.attestation_services import (
    CREDENTIALS,
    NOT_A_RECIPIENT,
    SERVICES,
    configured_services,
    named_services,
    other_model_prefixes,
    provider_shaped,
)
from app.settings import Settings

from tests.attestation_fakes import evidence as _evidence
from tests.attestation_fakes import row as _row
from tests.attestation_fakes import summary_lines as _summary_lines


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
            (
                {"malware_scanner": "http", "malware_scanner_url": "https://scanner.example"},
                "Malware scanning of uploaded files",
            ),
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
        """A setting named like a provider, a key or an address needs a row or a reason.

        This is a check on names. It cannot see an integration whose setting is
        named some other way; the next test pins the shapes it does see.
        """
        read = {name for service in SERVICES for name in service.reads}
        shaped = {name for name in Settings.model_fields if provider_shaped(name)}

        assert shaped - read - set(CREDENTIALS) - set(NOT_A_RECIPIENT) == set()

    @pytest.mark.parametrize(
        "name",
        [
            "malware_scanner",
            "malware_scanner_url",
            "some_new_vendor_url",
            "some_new_callback_uri",
            "some_new_vendor_host",
            "some_new_vendor_endpoint",
            "some_new_vendor_api_key",
            "some_new_provider",
        ],
    )
    def test_a_setting_that_holds_an_address_is_one_the_guard_sees(self, name: str) -> None:
        assert provider_shaped(name)

    def test_the_scanner_with_no_address_sends_nothing(self) -> None:
        assert "Malware scanning of uploaded files" not in _switched_on()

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
            "- GAP: 2 of the last 30 days had no daily log review of every practice "
            "(2026-04-05, 2026-04-12).",
            "- GAP: no security test report in the last 90 days.",
        ]

    def test_many_missing_days_are_counted_and_listed_below(self) -> None:
        missing = [f"2026-04-{day:02d}" for day in range(1, 9)]
        report = hipaa_attestation._render_markdown(
            _evidence(daily_review_days=22, daily_review_missing=missing)
        )

        assert (
            "- GAP: 8 of the last 30 days had no daily log review of every practice "
            "(listed below)." in report
        )
        assert ", ".join(missing) in report

    def test_no_gap_says_every_day_had_a_review(self) -> None:
        report = hipaa_attestation._render_markdown(
            _evidence(daily_review_days=30, daily_review_missing=[])
        )

        assert not [line for line in _summary_lines(report) if "GAP" in line]
        assert "- A daily log review covered every practice on each of the last 30 days." in report

    def test_a_day_one_practice_was_not_covered_is_a_gap(self) -> None:
        report = hipaa_attestation._render_markdown(
            _evidence(
                daily_review_days=29,
                daily_review_missing=[],
                daily_review_incomplete=[("2026-04-05", "the review failed for 1 practice")],
            )
        )

        assert (
            "- GAP: 1 of the last 30 days had no daily log review of every practice (2026-04-05)."
            in _summary_lines(report)
        )
        assert (
            _row(report, "Days a review ran and did not cover every practice")
            == "2026-04-05 (the review failed for 1 practice)"
        )

    def test_a_day_that_cannot_be_confirmed_is_neither_reviewed_nor_a_gap(self) -> None:
        unconfirmed = [("2026-04-05", "no run record"), ("2026-04-06", "no run record")]
        report = hipaa_attestation._render_markdown(
            _evidence(
                daily_review_days=28, daily_review_missing=[], daily_review_unconfirmed=unconfirmed
            )
        )
        [line] = [ln for ln in _summary_lines(report) if "daily log review" in ln]

        assert "GAP" not in line
        assert "covered every practice on each" not in line
        assert line == (
            "- A daily log review ran on each of the last 30 days, but on 2 of them this run "
            "cannot confirm every practice was covered (no run record)."
        )
        assert _row(report, "Days with a daily review of every practice") == "28 of 30"
        assert (
            _row(report, "Days a review ran that cannot be confirmed to cover every practice")
            == "2026-04-05, 2026-04-06 (no run record)"
        )

    def test_gaps_and_unconfirmed_days_share_one_line(self) -> None:
        report = hipaa_attestation._render_markdown(
            _evidence(
                daily_review_days=27,
                daily_review_missing=["2026-04-02"],
                daily_review_incomplete=[("2026-04-05", "the review failed for 1 practice")],
                daily_review_unconfirmed=[("2026-04-06", "run record could not be read")],
                monthly_review_partial=[("2026-03", "no run record")],
                service_settings_given=False,
                named_services=None,
            )
        )
        lines = _summary_lines(report)

        assert len(lines) == 10
        assert (
            "- GAP: 2 of the last 30 days had no daily log review of every practice "
            "(2026-04-02, 2026-04-05). On 1 more, a review ran but this run cannot confirm "
            "every practice was covered (run record could not be read)." in lines
        )
        assert (
            "- Months in the last year with a monthly log review of every practice: 6. "
            "1 more are not shown complete (listed below)." in lines
        )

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
