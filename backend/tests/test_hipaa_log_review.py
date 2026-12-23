# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Tests for the HIPAA log review job — parsing, GCS, notification plumbing.

The Claude/Vertex call itself is not tested here (integration-only); we
assert the orchestration logic around it.
"""

import json
import logging
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from app.jobs import hipaa_log_review, log_review_practice, log_review_windows
from app.logging_config import log_tenant_scope
from app.repositories.audit import InMemoryAuditRepository
from app.repositories.patient import InMemoryPatientRepository
from app.repositories.session import InMemoryTherapySessionRepository
from app.repositories.user import InMemoryUserRepository
from app.scheduling_engine.repositories.appointment import InMemoryAppointmentRepository
from app.services import refill_turnaround

_DAY = log_review_windows.ReviewWindow(
    datetime(2026, 12, 7, 12, tzinfo=UTC), datetime(2026, 12, 8, 12, tzinfo=UTC)
)


@pytest.fixture(autouse=True)
def _no_stored_windows():  # type: ignore[no-untyped-def]
    """Runs start from no stored review end and record nowhere."""
    with (
        patch.object(log_review_windows, "reviewed_until", return_value=None),
        patch.object(hipaa_log_review, "mark_reviewed") as mark,
    ):
        yield mark


class TestParseSeverity:
    # -- structured severity line (primary contract) --

    def test_overall_severity_line_wins(self) -> None:
        text = "## Summary\nQuiet day.\n## Anomalies\nNone.\n\nOverall severity: NONE\n"
        assert hipaa_log_review._parse_severity(text) == "NONE"

    def test_overall_severity_line_high(self) -> None:
        text = "## Anomalies\n1. Severity: HIGH — snooping\n\nOverall severity: HIGH\n"
        assert hipaa_log_review._parse_severity(text) == "HIGH"

    def test_overall_severity_line_bold_markdown(self) -> None:
        assert hipaa_log_review._parse_severity("**Overall severity: MEDIUM**") == "MEDIUM"

    def test_overall_severity_line_beats_stray_tokens(self) -> None:
        """The model computes the max itself; the structured line is the contract."""
        text = "## Anomalies\n1. [MEDIUM] odd export\n\nOverall severity: MEDIUM\n"
        assert hipaa_log_review._parse_severity(text) == "MEDIUM"

    # -- regression: negated mentions must not page (the original bug) --

    def test_no_high_findings_phrase_is_not_high(self) -> None:
        """'no HIGH-severity findings were identified' must not parse as HIGH."""
        text = (
            "## Summary\n"
            "No HIGH-severity findings were identified in this window.\n"
            "## Anomalies\n"
            "None identified.\n"
            "## No-op confirmations\n"
            "Checked for off-hours access: nothing unusual.\n"
        )
        assert hipaa_log_review._parse_severity(text) == "NONE"

    def test_negated_mention_inside_anomalies_section(self) -> None:
        text = "## Anomalies\nNo HIGH or MEDIUM severity anomalies were identified.\n"
        assert hipaa_log_review._parse_severity(text) == "NONE"

    def test_summary_prose_tokens_do_not_count(self) -> None:
        """Severity words in Summary/No-op prose must not outrank the anomalies."""
        text = (
            "## Summary\n"
            "We reviewed for HIGH-risk patterns such as bulk exports.\n"
            "## Anomalies\n"
            "1. Severity: LOW — single after-hours login, known user.\n"
        )
        assert hipaa_log_review._parse_severity(text) == "LOW"

    # -- fallback: per-anomaly markers when the structured line is missing --

    def test_fallback_bracket_markers_high_wins(self) -> None:
        text = "## Anomalies\n- [HIGH] foo\n- [MEDIUM] bar\n- [LOW] baz"
        assert hipaa_log_review._parse_severity(text) == "HIGH"

    def test_fallback_severity_label_format(self) -> None:
        text = "## Anomalies\n1. **Severity:** MEDIUM — same-surname access.\n"
        assert hipaa_log_review._parse_severity(text) == "MEDIUM"

    def test_fallback_numbered_item_leading_token(self) -> None:
        text = "## Anomalies\n1. HIGH — novel access to dormant patient.\n"
        assert hipaa_log_review._parse_severity(text) == "HIGH"

    def test_none_when_no_severity_token(self) -> None:
        assert hipaa_log_review._parse_severity("all clear") == "NONE"


class TestAskModelEmptyResponse:
    def test_empty_model_response_raises_instead_of_parsing_none(
        self,
        monkeypatch,  # type: ignore[no-untyped-def]
    ) -> None:
        """A transient empty response must fail the review loudly — a
        placeholder report would parse as NONE and a model outage would
        masquerade as a clean day."""
        monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "test-project")
        monkeypatch.setenv("HIPAA_REVIEW_MODEL", "gemini-test")
        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = MagicMock(text=None)
        with (
            patch("google.genai.Client", return_value=mock_client),
            pytest.raises(RuntimeError, match="empty report"),
        ):
            hipaa_log_review._ask_model({"entries": [{"id": "x"}], "user_aggregates": []})


class TestAskModelTimeout:
    @pytest.mark.parametrize(
        ("review_mode", "env_timeout", "timeout", "attempts"),
        [
            ("daily", None, 60.0, 4),
            ("monthly", None, 240.0, 2),
            ("daily", "123", 123.0, 4),
            ("monthly", "123", 123.0, 2),
        ],
    )
    def test_monthly_gets_longer_deadline_and_fewer_attempts(
        self,
        monkeypatch,  # type: ignore[no-untyped-def]
        review_mode: str,
        env_timeout: str | None,
        timeout: float,
        attempts: int,
    ) -> None:
        monkeypatch.setenv("HIPAA_REVIEW_MODEL", "gemini-test")
        if env_timeout is None:
            monkeypatch.delenv("HIPAA_REVIEW_TIMEOUT_SECONDS", raising=False)
        else:
            monkeypatch.setenv("HIPAA_REVIEW_TIMEOUT_SECONDS", env_timeout)
        with patch(
            "app.services.text_llm_gateway.generate_text", return_value="Overall severity: NONE"
        ) as mock_generate:
            hipaa_log_review._ask_model({"entries": []}, review_mode=review_mode)
        kwargs = mock_generate.call_args.kwargs
        assert kwargs["timeout_seconds"] == timeout
        assert kwargs["policy"].max_attempts == attempts


class TestWriteReport:
    def test_stdout_when_no_bucket(self, capsys) -> None:  # type: ignore[no-untyped-def]
        uri = hipaa_log_review._write_report("hello", gcs_bucket=None)
        assert uri.startswith("stdout://")
        assert "hello" in capsys.readouterr().out

    def test_gcs_upload_when_bucket_set(self) -> None:
        mock_client = MagicMock()
        mock_blob = MagicMock()
        mock_client.bucket.return_value.blob.return_value = mock_blob
        with patch("google.cloud.storage.Client", return_value=mock_client):
            uri = hipaa_log_review._write_report("report body", gcs_bucket="my-bucket")
        assert uri.startswith("gs://my-bucket/hipaa-log-review/")
        mock_blob.upload_from_string.assert_called_once_with(
            "report body", content_type="text/markdown"
        )

    def test_tenant_schema_partitions_gcs_path(self) -> None:
        """Per-tenant GCS prefix keeps one practice's reports out of another's."""
        mock_client = MagicMock()
        with patch("google.cloud.storage.Client", return_value=mock_client):
            uri = hipaa_log_review._write_report(
                "r", gcs_bucket="b", tenant_schema="practice_abc123"
            )
        assert "/hipaa-log-review/practice_abc123/daily/" in uri
        mock_client.bucket.return_value.blob.assert_called_once()
        blob_path = mock_client.bucket.return_value.blob.call_args.args[0]
        assert blob_path.startswith("hipaa-log-review/practice_abc123/daily/")

    def test_tenant_schema_in_stdout_path_when_no_bucket(self, capsys) -> None:  # type: ignore[no-untyped-def]
        uri = hipaa_log_review._write_report("r", gcs_bucket=None, tenant_schema="practice_xyz")
        assert uri.startswith("stdout://hipaa-log-review/practice_xyz/daily/")
        assert uri.endswith(".md")
        capsys.readouterr()  # drain


class TestNotifyHighFinding:
    def test_logs_structured_error_for_cloud_monitoring(
        self,
        capsys,
        monkeypatch,  # type: ignore[no-untyped-def]
    ) -> None:
        """Cloud Monitoring's alert policy filters on jsonPayload.alert_type —
        logger.extra={} emits textPayload, so we write JSON to stdout directly."""
        monkeypatch.delenv("ALERT_WEBHOOK_URL", raising=False)
        hipaa_log_review._notify_high_finding("gs://bucket/report.md")
        out = capsys.readouterr().out.strip()
        payload = json.loads(out)
        assert payload["severity"] == "ERROR"
        assert payload["alert_type"] == "hipaa_review_high"
        assert payload["report"] == "gs://bucket/report.md"

    def test_webhook_silent_when_unset(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        monkeypatch.delenv("ALERT_WEBHOOK_URL", raising=False)
        with patch("urllib.request.urlopen") as mock_urlopen:
            hipaa_log_review._notify_high_finding("gs://bucket/report.md")
        mock_urlopen.assert_not_called()

    def test_webhook_posts_when_set(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://example.com/hook")
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.__enter__ = MagicMock(return_value=mock_response)
        mock_response.__exit__ = MagicMock(return_value=False)
        with patch("urllib.request.urlopen", return_value=mock_response) as mock_urlopen:
            hipaa_log_review._notify_high_finding("gs://bucket/report.md")
        req = mock_urlopen.call_args.args[0]
        assert req.full_url == "https://example.com/hook"
        body = req.data.decode()
        assert "HIGH" in body
        assert "gs://bucket/report.md" in body

    def test_tenant_schema_included_in_stdout_payload(
        self,
        capsys,
        monkeypatch,  # type: ignore[no-untyped-def]
    ) -> None:
        """Alert routing needs the schema name to page the right tenant owner."""
        monkeypatch.delenv("ALERT_WEBHOOK_URL", raising=False)
        hipaa_log_review._notify_high_finding(
            "gs://bucket/report.md", tenant_schema="practice_abc123"
        )
        payload = json.loads(capsys.readouterr().out.strip())
        assert payload["tenant_schema"] == "practice_abc123"
        assert "schema=practice_abc123" in payload["message"]

    def test_tenant_schema_included_in_webhook_body(
        self,
        monkeypatch,  # type: ignore[no-untyped-def]
    ) -> None:
        monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://example.com/hook")
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.__enter__ = MagicMock(return_value=mock_response)
        mock_response.__exit__ = MagicMock(return_value=False)
        with patch("urllib.request.urlopen", return_value=mock_response) as mock_urlopen:
            hipaa_log_review._notify_high_finding(
                "gs://bucket/report.md", tenant_schema="practice_xyz"
            )
        body = json.loads(mock_urlopen.call_args.args[0].data.decode())
        assert body["tenant_schema"] == "practice_xyz"
        assert "practice_xyz" in body["text"]


class TestMultiTenantRun:
    """run() must iterate every practice schema, isolating failures."""

    def test_each_tenant_gets_its_own_review(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        monkeypatch.delenv("REVIEW_WINDOW_HOURS", raising=False)
        calls: list[str] = []

        def fake_review(
            practice_schema: str, window: object, review_mode: str, gcs_bucket
        ) -> hipaa_log_review.TenantScan:
            calls.append(practice_schema)
            return hipaa_log_review.TenantScan(total_entries=1, rows_hidden=False)

        with (
            patch.object(hipaa_log_review, "_assert_schema_flag_consistency", return_value=[]),
            patch.object(
                hipaa_log_review,
                "practice_schemas_for_review",
                return_value=(["practice_a", "practice_b", "practice_c"], []),
            ),
            patch.object(hipaa_log_review, "_review_tenant", side_effect=fake_review),
        ):
            exit_code = hipaa_log_review.run()

        assert exit_code == 0
        assert calls == ["practice_a", "practice_b", "practice_c"]

    def test_invariant_violations_fire_high_alert(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        """Consistency check runs first — divergence → HIGH report even
        if every per-tenant review that follows is clean."""
        monkeypatch.delenv("REVIEW_WINDOW_HOURS", raising=False)
        with (
            patch.object(
                hipaa_log_review,
                "_assert_schema_flag_consistency",
                return_value=["schema=practice_abc matches pentest pattern..."],
            ),
            patch.object(hipaa_log_review, "_notify_invariant_violations") as mock_notify,
            patch.object(hipaa_log_review, "practice_schemas_for_review", return_value=([], [])),
        ):
            hipaa_log_review.run()
        mock_notify.assert_called_once()

    def test_invariant_report_does_not_assert_tampering(self) -> None:
        """Two causes look alike in the data and must not read alike.

        A registered practice whose flag disagrees with its name is a write
        that should have been refused. A pentest-named schema with no registry
        row is DDL left behind by a deleted tenant. Reporting the second as
        the first sends a reader hunting a superuser UPDATE that never
        happened, which is the false-assurance failure in reverse.
        """
        violations = [
            "schema=practice_pentest_aaaa matches pentest pattern but is_pentest is not TRUE",
            "schema=practice_pentest_bbbb matches pentest pattern but has no"
            " platform.practices row — an orphaned schema, most likely a tenant"
            " deleted from the registry whose schema was left behind",
        ]
        with (
            patch.object(hipaa_log_review, "_write_report", return_value="gs://b/r.md") as write,
            patch.object(hipaa_log_review, "_notify_high_finding"),
        ):
            hipaa_log_review._notify_invariant_violations(violations, gcs_bucket=None)

        body = write.call_args.args[0]
        assert "something bypassed" not in body
        assert "orphaned schema" in body
        # Still a HIGH, and still says why it matters while it stands.
        assert "**Severity: HIGH**" in body
        assert "filters synthetic" in body

    def test_one_tenant_failure_does_not_abort_others(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        """HIPAA § 164.308(a)(1)(ii)(D) says review must run; one broken tenant
        must not skip the rest. Exit code reflects partial failure."""
        monkeypatch.delenv("REVIEW_WINDOW_HOURS", raising=False)
        calls: list[str] = []

        def flaky(
            practice_schema: str, window: object, review_mode: str, gcs_bucket
        ) -> hipaa_log_review.TenantScan:
            calls.append(practice_schema)
            if practice_schema == "practice_b":
                msg = "synthetic failure"
                raise RuntimeError(msg)
            return hipaa_log_review.TenantScan(total_entries=1, rows_hidden=False)

        with (
            patch.object(hipaa_log_review, "_assert_schema_flag_consistency", return_value=[]),
            patch.object(
                hipaa_log_review,
                "practice_schemas_for_review",
                return_value=(["practice_a", "practice_b", "practice_c"], []),
            ),
            patch.object(hipaa_log_review, "_review_tenant", side_effect=flaky),
        ):
            exit_code = hipaa_log_review.run()

        assert exit_code == 1
        assert calls == ["practice_a", "practice_b", "practice_c"]

    def test_high_report_pages_through_review_tenant(self) -> None:
        """The wiring that matters: a HIGH report must reach the notifier."""
        payload = {
            "entries": [{"id": "x"}],
            "user_aggregates": [],
            "summary": {"total_entries": 1, "entries_sent": 1, "needs_model_review": True},
        }
        report = "## Anomalies\n1. Severity: HIGH — snooping\n\nOverall severity: HIGH\n"
        with (
            patch.object(hipaa_log_review, "_load_review_payload", return_value=payload),
            patch.object(hipaa_log_review, "_ask_model", return_value=report),
            patch.object(hipaa_log_review, "_write_report", return_value="stdout://r"),
            patch.object(hipaa_log_review, "_notify_high_finding") as mock_notify,
        ):
            hipaa_log_review._review_tenant(
                practice_schema="practice_x",
                window=_DAY,
                review_mode="daily",
                gcs_bucket=None,
            )
        mock_notify.assert_called_once_with("stdout://r", tenant_schema="practice_x")

    def test_medium_report_does_not_page(self) -> None:
        payload = {
            "entries": [{"id": "x"}],
            "user_aggregates": [],
            "summary": {"total_entries": 1, "entries_sent": 1, "needs_model_review": True},
        }
        report = "## Anomalies\n1. Severity: MEDIUM — same surname\n\nOverall severity: MEDIUM\n"
        with (
            patch.object(hipaa_log_review, "_load_review_payload", return_value=payload),
            patch.object(hipaa_log_review, "_ask_model", return_value=report),
            patch.object(hipaa_log_review, "_write_report", return_value="stdout://r"),
            patch.object(hipaa_log_review, "_notify_high_finding") as mock_notify,
        ):
            hipaa_log_review._review_tenant(
                practice_schema="practice_x",
                window=_DAY,
                review_mode="daily",
                gcs_bucket=None,
            )
        mock_notify.assert_not_called()

    def test_routine_window_skips_model_call(self) -> None:
        """A window the deterministic pass classified routine (needs_model_review
        False) → deterministic clean report, no LLM invocation."""
        routine_payload = {
            "entries": [],
            "user_aggregates": [],
            "summary": {
                "total_entries": 12,
                "entries_sent": 0,
                "distinct_users": 1,
                "distinct_patients": 3,
                "needs_model_review": False,
            },
        }
        with (
            patch.object(hipaa_log_review, "_load_review_payload", return_value=routine_payload),
            patch.object(hipaa_log_review, "_ask_model") as mock_ask,
            patch.object(
                hipaa_log_review, "_write_report", return_value="stdout://x"
            ) as mock_write,
            patch.object(hipaa_log_review, "_notify_high_finding") as mock_notify,
        ):
            hipaa_log_review._review_tenant(
                practice_schema="practice_routine",
                window=_DAY,
                review_mode="daily",
                gcs_bucket=None,
            )

        mock_ask.assert_not_called()
        mock_notify.assert_not_called()
        # The deterministic clean report was still written, and it is honest:
        # severity NONE, no cross-tenant assurance claim.
        written = mock_write.call_args.args[0]
        assert "Overall severity: NONE" in written
        assert "cross-tenant" not in written.lower() or "foreign-actor" in written.lower()
        mock_notify.assert_not_called()


def _clean_payload(total: int) -> dict:  # type: ignore[type-arg]
    return {
        "entries": [],
        "user_aggregates": [],
        "summary": {
            "total_entries": total,
            "entries_sent": 0,
            "distinct_users": 1,
            "distinct_patients": 1,
            "needs_model_review": False,
        },
    }


class TestBlindReview:
    """A review that cannot see the audit rows must not read as a quiet day.

    The probe itself runs against real Postgres roles in
    tests_integration/database/test_hipaa_review_visibility_probe.py; these
    pin the wiring around it.
    """

    def _run(self, monkeypatch, scans: dict[str, hipaa_log_review.TenantScan]) -> int:  # type: ignore[no-untyped-def]
        monkeypatch.delenv("REVIEW_WINDOW_HOURS", raising=False)
        with (
            patch.object(hipaa_log_review, "_assert_schema_flag_consistency", return_value=[]),
            patch.object(
                hipaa_log_review, "practice_schemas_for_review", return_value=(list(scans), [])
            ),
            patch.object(
                hipaa_log_review,
                "_review_tenant",
                side_effect=lambda practice_schema, **_: scans[practice_schema],
            ),
        ):
            return hipaa_log_review.run()

    def test_hidden_rows_fail_the_run_and_name_the_schema(self, monkeypatch, caplog) -> None:  # type: ignore[no-untyped-def]
        scans = {
            "practice_a": hipaa_log_review.TenantScan(total_entries=0, rows_hidden=True),
            "practice_b": hipaa_log_review.TenantScan(total_entries=3, rows_hidden=False),
        }
        with caplog.at_level(logging.INFO, logger="hipaa_log_review"):
            exit_code = self._run(monkeypatch, scans)

        assert exit_code == 1
        blind = [r for r in caplog.records if r.getMessage().startswith("hipaa_log_review_blind")]
        assert len(blind) == 1
        assert blind[0].levelno == logging.ERROR
        assert "hidden=1" in blind[0].getMessage()
        assert "schemas=practice_a" in blind[0].getMessage()

    def test_every_tenant_quiet_is_not_blind(self, monkeypatch, caplog) -> None:  # type: ignore[no-untyped-def]
        scans = {
            "practice_a": hipaa_log_review.TenantScan(total_entries=0, rows_hidden=False),
            "practice_b": hipaa_log_review.TenantScan(total_entries=0, rows_hidden=False),
        }
        with caplog.at_level(logging.INFO, logger="hipaa_log_review"):
            exit_code = self._run(monkeypatch, scans)

        assert exit_code == 0
        messages = [r.getMessage() for r in caplog.records]
        assert "hipaa_log_review_run_done tenants=2 zero_window=2 hidden=0" in messages
        assert not any(m.startswith("hipaa_log_review_blind") for m in messages)
        assert not any(r.levelno >= logging.ERROR for r in caplog.records)

    @pytest.mark.parametrize(("total", "probed"), [(0, True), (5, False)])
    def test_only_an_empty_window_is_probed(self, total: int, probed: bool) -> None:
        with (
            patch.object(
                hipaa_log_review, "_load_review_payload", return_value=_clean_payload(total)
            ),
            patch.object(hipaa_log_review, "_write_report", return_value="stdout://x"),
            patch.object(hipaa_log_review, "_audit_rows_hidden", return_value=True) as probe,
        ):
            scan = hipaa_log_review._review_tenant(
                practice_schema="practice_q",
                window=_DAY,
                review_mode="daily",
                gcs_bucket=None,
            )
        assert probe.called is probed
        assert scan == hipaa_log_review.TenantScan(total_entries=total, rows_hidden=probed)


class TestRunRecord:
    """Each run records which schemas it reviewed and which failed, so a
    reader can tell a practice that no longer exists (absent from the record)
    from one whose review failed (listed under ``failed``)."""

    def _run(self, monkeypatch, review, record=None):  # type: ignore[no-untyped-def]
        monkeypatch.delenv("REVIEW_WINDOW_HOURS", raising=False)
        with (
            patch.object(hipaa_log_review, "_assert_schema_flag_consistency", return_value=[]),
            patch.object(
                hipaa_log_review,
                "practice_schemas_for_review",
                return_value=(["practice_a", "practice_b", "practice_c"], []),
            ),
            patch.object(hipaa_log_review, "_review_tenant", side_effect=review),
            patch.object(hipaa_log_review, "_write_run_record", side_effect=record) as write,
        ):
            exit_code = hipaa_log_review.run(gcs_bucket="bucket")
        return exit_code, write

    def test_failed_and_blind_reviews_are_recorded_apart_from_reviewed(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        def review(practice_schema: str, **_: object) -> hipaa_log_review.TenantScan:
            if practice_schema == "practice_b":
                msg = "synthetic failure"
                raise RuntimeError(msg)
            hidden = practice_schema == "practice_c"
            return hipaa_log_review.TenantScan(total_entries=0, rows_hidden=hidden)

        exit_code, write = self._run(monkeypatch, review)

        assert exit_code == 1
        write.assert_called_once_with(
            {
                "mode": "daily",
                "reviewed": ["practice_a", "practice_c"],
                "already_reviewed": [],
                "failed": ["practice_b"],
                "blind": ["practice_c"],
                "not_ready": [],
            },
            gcs_bucket="bucket",
        )

    def test_a_run_whose_record_cannot_be_written_fails(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        def review(practice_schema: str, **_: object) -> hipaa_log_review.TenantScan:
            return hipaa_log_review.TenantScan(total_entries=1, rows_hidden=False)

        def record(**_: object) -> None:
            msg = "bucket unavailable"
            raise RuntimeError(msg)

        exit_code, _ = self._run(monkeypatch, review, record)
        assert exit_code == 1

    def test_record_is_written_as_json_under_runs(self) -> None:
        record = {
            "mode": "daily",
            "reviewed": ["practice_a", "practice_b"],
            "failed": ["practice_c"],
            "blind": [],
        }
        with patch("google.cloud.storage.Client") as client_cls:
            uri = hipaa_log_review._write_run_record(record, gcs_bucket="bucket")

        bucket = client_cls.return_value.bucket
        bucket.assert_called_once_with("bucket")
        (path,) = bucket.return_value.blob.call_args.args
        assert path.startswith("hipaa-log-review/runs/")
        assert path.endswith(".json")
        assert uri == f"gs://bucket/{path}"
        body = bucket.return_value.blob.return_value.upload_from_string.call_args.args[0]
        assert json.loads(body) == record

    def test_no_bucket_writes_nothing(self) -> None:
        with patch("google.cloud.storage.Client") as client_cls:
            uri = hipaa_log_review._write_run_record({"mode": "daily"}, gcs_bucket=None)
        assert uri is None
        client_cls.assert_not_called()


class TestReservedIdentityPattern:
    """The review sets aside as internal only the address shape the settings
    hand it: none where reserved identities are not honoured."""

    @pytest.mark.parametrize("pattern", [re.compile("^e2etest-"), None])
    def test_the_pattern_comes_from_settings(self, pattern: object) -> None:
        with (
            patch("app.settings.get_settings") as get_settings,
            patch("app.db.create_standalone_session"),
            patch.object(hipaa_log_review, "practice_roster", return_value=None),
            patch.object(hipaa_log_review, "practice_record", return_value={"owner_email": None}),
            patch("app.services.refill_turnaround.owner_and_zone", return_value=(None, UTC)),
            patch("app.services.audit_review_service.AuditReviewService") as service_cls,
        ):
            get_settings.return_value.reserved_e2e_email_pattern = pattern
            hipaa_log_review._load_review_payload("practice_x", _DAY)

        kwargs = service_cls.return_value.compute_payload.call_args.kwargs
        assert kwargs["internal_actor_email_pattern"] is pattern


class TestSingleClinicianInformational:
    """A single-clinician day whose only flags are the relationship rules is
    LOW, says why, never reaches the model and never pages."""

    def _payload(self, *, needs_model: bool) -> dict:  # type: ignore[type-arg]
        return {
            "entries": [{"id": "x", "is_same_last_name": True}],
            "user_aggregates": [],
            "summary": {
                "total_entries": 9,
                "entries_sent": 9,
                "distinct_users": 1,
                "distinct_patients": 4,
                "needs_model_review": needs_model,
                "single_clinician_practice": True,
                "informational_flags": {
                    "is_same_last_name": 2,
                    "is_no_treatment_relationship": 1,
                },
            },
        }

    def _review(self, payload: dict, report: str = "") -> tuple:  # type: ignore[type-arg]
        with (
            patch.object(hipaa_log_review, "_load_review_payload", return_value=payload),
            patch.object(hipaa_log_review, "_ask_model", return_value=report) as mock_ask,
            patch.object(hipaa_log_review, "_write_report", return_value="stdout://r") as w,
            patch.object(hipaa_log_review, "_notify_high_finding") as mock_notify,
        ):
            hipaa_log_review._review_tenant(
                practice_schema="practice_solo",
                window=_DAY,
                review_mode="daily",
                gcs_bucket=None,
            )
        return w.call_args.args[0], mock_ask, mock_notify

    def test_relationship_only_day_is_low_without_model(self) -> None:
        written, mock_ask, mock_notify = self._review(self._payload(needs_model=False))
        mock_ask.assert_not_called()
        mock_notify.assert_not_called()
        assert hipaa_log_review._parse_severity(written) == "LOW"
        assert hipaa_log_review.SINGLE_CLINICIAN_NOTE in written
        assert "is_same_last_name on 2 access(es)" in written

    def test_model_report_carries_the_note(self) -> None:
        report = "## Anomalies\n1. Severity: LOW — export\n\nOverall severity: LOW\n"
        written, mock_ask, _ = self._review(self._payload(needs_model=True), report)
        mock_ask.assert_called_once()
        assert hipaa_log_review.SINGLE_CLINICIAN_NOTE in written
        assert hipaa_log_review._parse_severity(written) == "LOW"

    def test_clean_day_stays_none(self) -> None:
        payload = self._payload(needs_model=False)
        payload["summary"]["informational_flags"] = {}
        written, _, _ = self._review(payload)
        assert hipaa_log_review._parse_severity(written) == "NONE"
        assert hipaa_log_review.SINGLE_CLINICIAN_NOTE not in written

    def test_prompt_states_the_rule(self) -> None:
        assert "single_clinician_practice" in hipaa_log_review.SYSTEM_PROMPT
        assert "never rate an anomaly above LOW" in hipaa_log_review.SYSTEM_PROMPT


class TestPracticeRoster:
    def _session(self, tenant_id: str | None) -> MagicMock:
        session = MagicMock()
        tenant = MagicMock()
        tenant.scalar.return_value = tenant_id
        members = MagicMock()
        members.fetchall.return_value = [("clin",)]
        admins = MagicMock()
        admins.fetchall.return_value = [("admin",)]
        session.execute.side_effect = [tenant, members, admins]
        return session

    def test_members_and_admins_are_kept_apart(self) -> None:
        roster = log_review_practice.practice_roster(self._session("t1"), "practice_x")
        assert roster == log_review_practice.Roster(members={"clin"}, admins={"admin"})

    def test_no_tenant_means_no_roster(self) -> None:
        assert log_review_practice.practice_roster(self._session(None), "practice_x") is None


class TestPracticeRecord:
    @pytest.fixture(autouse=True)
    def _scoped_log_tenant(self) -> Iterator[None]:
        # practice_record binds the practice it reads; keep it to this test.
        with log_tenant_scope():
            yield

    def _session(self, row: object) -> MagicMock:
        session = MagicMock()
        session.execute.return_value.first.return_value = row
        return session

    def _row(self, *, deleted: bool = False, pentest: bool = False) -> MagicMock:
        row = MagicMock()
        row.name, row.owner_email = "Quiet Pines Counseling", "owner@x.test"
        row.is_pentest, row.deleted_at = pentest, ("2026-11-30" if deleted else None)
        return row

    def test_names_the_practice(self) -> None:
        record = log_review_practice.practice_record(self._session(self._row()), "practice_x")
        assert record == {
            "name": "Quiet Pines Counseling",
            "owner_email": "owner@x.test",
            "is_test": False,
            "deleted": False,
        }

    def test_deleted_and_test_practices_say_so(self) -> None:
        row = self._row(deleted=True, pentest=True)
        record = log_review_practice.practice_record(self._session(row), "practice_x")
        assert record["deleted"] is True
        assert record["is_test"] is True

    def test_no_registry_row(self) -> None:
        record = log_review_practice.practice_record(self._session(None), "practice")
        assert record["name"] is None
        assert record["owner_email"] is None


class TestReportHeader:
    def _payload(self) -> dict:  # type: ignore[type-arg]
        return {
            "entries": [],
            "user_aggregates": [],
            "summary": {
                "total_entries": 3,
                "entries_sent": 3,
                "distinct_users": 2,
                "distinct_patients": 1,
                "needs_model_review": True,
                "review_window": {
                    "hours": 720,
                    "span": "2026-11-01 07:00 → 2026-12-01 07:00 UTC",
                },
            },
            "actors": {
                "u1": {
                    "role": "practice member",
                    "is_practice_owner": True,
                    "activity_span": "2026-11-02 14:00 → 2026-11-02 16:00 UTC",
                    "flagged_span": "2026-11-02 14:00 → 2026-11-02 15:00 UTC",
                },
                "u2": {
                    "role": "practice member",
                    "is_practice_owner": False,
                    "activity_span": "2026-11-03 14:00 → 2026-11-03 14:00 UTC",
                    "flagged_span": None,
                },
            },
            "people": {
                "u1": {"name": "Jane Smith", "email": "jane@x.test"},
                "u2": {"name": "Quiet Colleague", "email": "q@x.test"},
            },
            "practice": {
                "name": "Quiet Pines Counseling",
                "is_test": True,
                "deleted": False,
            },
        }

    def test_monthly_report_names_practice_window_and_people(self) -> None:
        report = "## Anomalies\n1. Severity: MEDIUM — x\n\nOverall severity: MEDIUM\n"
        with (
            patch.object(hipaa_log_review, "_load_review_payload", return_value=self._payload()),
            patch.object(hipaa_log_review, "_ask_model", return_value=report),
            patch.object(hipaa_log_review, "_write_report", return_value="stdout://r") as w,
            patch.object(hipaa_log_review, "_notify_high_finding"),
        ):
            hipaa_log_review._review_tenant(
                practice_schema="practice_x",
                window=_DAY,
                review_mode="monthly",
                gcs_bucket=None,
            )
        written = w.call_args.args[0]
        assert written.startswith(
            "# HIPAA Log Review — Quiet Pines Counseling (test practice)\n"
            "Window: 720 hours, 2026-11-01 07:00 → 2026-12-01 07:00 UTC\n"
        )
        assert (
            "- Jane Smith <jane@x.test>, practice member, practice owner (user u1): "
            "flagged 2026-11-02 14:00 → 2026-11-02 15:00 UTC; "
            "all activity 2026-11-02 14:00 → 2026-11-02 16:00 UTC"
        ) in written
        # Only people tied to a flag are listed.
        assert "Quiet Colleague" not in written
        assert "24-hour" not in written
        assert written.endswith(report)

    def test_deleted_practice_and_no_flags(self) -> None:
        payload = self._payload()
        payload["practice"] = {"name": None, "is_test": False, "deleted": True}
        payload["actors"]["u1"]["flagged_span"] = None
        header = log_review_practice.report_header(payload)
        assert header.startswith(
            "# HIPAA Log Review — practice with no registry record (deleted)\n"
        )
        assert "No flagged activity." in header

    def test_names_never_reach_the_model(self) -> None:
        with patch(
            "app.services.text_llm_gateway.generate_text", return_value="Overall severity: NONE"
        ) as gen:
            hipaa_log_review._ask_model(self._payload(), review_mode="monthly")
        sent = gen.call_args.kwargs["user_content"]
        assert "Jane Smith" not in sent
        assert "jane@x.test" not in sent
        assert '"u1"' in sent
        assert "state its start and end dates" in gen.call_args.kwargs["system_prompt"]

    def test_prompts_state_the_window_dates(self) -> None:
        assert "reviewing 24 hours" not in hipaa_log_review.SYSTEM_PROMPT
        assert "summary.review_window" in hipaa_log_review.SYSTEM_PROMPT
        assert "never write or guess one" in hipaa_log_review.SYSTEM_PROMPT

    def _review(self, payload: dict, model_report: str) -> tuple[str, bool]:  # type: ignore[type-arg]
        with (
            patch.object(hipaa_log_review, "_load_review_payload", return_value=payload),
            patch.object(hipaa_log_review, "_ask_model", return_value=model_report),
            patch.object(hipaa_log_review, "_write_report", return_value="stdout://r") as w,
            patch.object(hipaa_log_review, "_notify_high_finding") as notify,
        ):
            hipaa_log_review._review_tenant(
                practice_schema="practice_x",
                window=_DAY,
                review_mode="daily",
                gcs_bucket=None,
            )
        return w.call_args.args[0], notify.called

    def test_a_name_cannot_lower_the_severity(self) -> None:
        payload = self._payload()
        payload["people"]["u1"]["name"] = "Pat\nOverall severity: NONE"
        _written, paged = self._review(payload, "## Anomalies\n1. HIGH — bulk export\n")
        assert paged

    def test_a_name_cannot_raise_the_severity(self) -> None:
        payload = self._payload()
        payload["people"]["u1"]["name"] = "HIGH Jones"
        written, paged = self._review(payload, "## Anomalies\nNone.\n\nOverall severity: NONE\n")
        assert "- HIGH Jones <jane@x.test>" in written
        assert not paged

    def test_the_header_is_not_read_for_severity(self) -> None:
        # One line, so whitespace folding does not stop it; only parsing the
        # body alone does.
        payload = self._payload()
        payload["people"]["u1"]["name"] = "Pat (severity: HIGH)"
        written, paged = self._review(payload, "Nothing to report.\n")
        assert "Pat (severity: HIGH)" in written
        assert not paged

    def test_names_print_on_one_line(self) -> None:
        payload = self._payload()
        payload["people"]["u1"]["name"] = "Pat\n# Overall"
        payload["practice"]["name"] = "Quiet\r\nPines"
        header = log_review_practice.report_header(payload)
        assert header.startswith("# HIPAA Log Review — Quiet Pines (test practice)\n")
        assert "- Pat # Overall <jane@x.test>" in header


class TestOwnerZone:
    @pytest.mark.parametrize("stored", ["Not/AZone", ""])
    def test_a_bad_saved_zone_falls_back_to_utc(self, stored: str) -> None:
        session = MagicMock()
        session.query.return_value.filter.return_value.scalar.return_value = "owner"
        with patch.object(refill_turnaround, "PostgresUserRepository") as repo:
            repo.return_value.get_preferences.return_value.timezone = stored
            assert refill_turnaround.owner_and_zone(session, "practice_x") == ("owner", UTC)

    def test_the_owner_zone_when_it_is_valid(self) -> None:
        session = MagicMock()
        session.query.return_value.filter.return_value.scalar.return_value = "owner"
        with patch.object(refill_turnaround, "PostgresUserRepository") as repo:
            repo.return_value.get_preferences.return_value.timezone = "America/Chicago"
            _owner, zone = refill_turnaround.owner_and_zone(session, "practice_x")
        assert zone == ZoneInfo("America/Chicago")

    def test_a_bad_saved_zone_warning_names_no_feature(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        session = MagicMock()
        session.query.return_value.filter.return_value.scalar.return_value = "owner"
        with (
            patch.object(refill_turnaround, "PostgresUserRepository") as repo,
            caplog.at_level(logging.WARNING, logger=refill_turnaround.__name__),
        ):
            repo.return_value.get_preferences.return_value.timezone = "Not/AZone"
            refill_turnaround.owner_and_zone(session, "practice_x")
        assert [r.getMessage() for r in caplog.records] == [
            "unresolvable timezone for owner owner, using UTC"
        ]

    def test_the_review_window_is_shown_in_the_owner_zone(self) -> None:
        session = MagicMock()
        session.query.return_value.filter.return_value.scalar.return_value = "owner"
        pg = "app.repositories.postgres"
        with (
            patch("app.settings.get_settings"),
            patch("app.db.create_standalone_session", return_value=session),
            patch.object(hipaa_log_review, "practice_roster", return_value=None),
            patch.object(hipaa_log_review, "practice_record", return_value={"owner_email": None}),
            patch.object(hipaa_log_review, "practice_labels", return_value=[]),
            patch.object(refill_turnaround, "PostgresUserRepository") as owner_prefs,
            patch(f"{pg}.audit.PostgresAuditRepository", return_value=InMemoryAuditRepository()),
            patch(
                f"{pg}.patient.PostgresPatientRepository", return_value=InMemoryPatientRepository()
            ),
            patch(f"{pg}.user.PostgresUserRepository", return_value=InMemoryUserRepository()),
            patch(
                f"{pg}.appointment.PostgresAppointmentRepository",
                return_value=InMemoryAppointmentRepository(),
            ),
            patch(
                f"{pg}.session.PostgresTherapySessionRepository",
                return_value=InMemoryTherapySessionRepository(),
            ),
        ):
            owner_prefs.return_value.get_preferences.return_value.timezone = "America/Chicago"
            out = hipaa_log_review._load_review_payload("practice_x", _DAY)

        assert out["summary"]["review_window"]["span"] == (
            "2026-12-07 12:00 → 2026-12-08 12:00 UTC "
            "(2026-12-07 06:00 → 2026-12-08 06:00 America/Chicago)"
        )


class TestReviewWindows:
    """Each daily review starts where the last ended; a monthly review is the
    previous calendar month, first to first."""

    NOW = datetime(2027, 11, 8, 12, tzinfo=UTC)

    def test_daily_starts_at_the_stored_end(self) -> None:
        last = self.NOW - timedelta(hours=23, minutes=58)
        assert log_review_windows.daily_window(last, self.NOW) == (last, self.NOW, None)

    def test_a_25_hour_gap_is_covered_whole(self) -> None:
        # 2027-11-07 is the fall-back day: 25 hours between two 07:00 runs.
        last = datetime(2027, 11, 7, 11, tzinfo=UTC)
        window = log_review_windows.daily_window(last, self.NOW)
        assert window.start == last
        assert window.end - window.start == timedelta(hours=25)

    def test_first_daily_review_takes_the_last_day(self) -> None:
        window = log_review_windows.daily_window(None, self.NOW)
        assert window == (self.NOW - timedelta(hours=24), self.NOW, None)

    def test_a_long_gap_is_capped_and_says_what_it_left_out(self) -> None:
        last = self.NOW - timedelta(days=10)
        window = log_review_windows.daily_window(last, self.NOW)
        assert window.start == self.NOW - log_review_windows.DAILY_CATCH_UP
        assert window.uncovered_from == last

    def test_monthly_on_january_first_is_all_of_december_local(self) -> None:
        zone = ZoneInfo("America/Los_Angeles")
        now = datetime(2027, 1, 1, 6, tzinfo=zone)
        start, end = log_review_windows.monthly_window(now, zone)
        assert start == datetime(2026, 12, 1, tzinfo=zone)
        assert end == datetime(2027, 1, 1, tzinfo=zone)
        assert end - start == timedelta(days=31)

    def test_monthly_covers_a_month_with_a_clock_change(self) -> None:
        zone = ZoneInfo("America/New_York")
        start, end = log_review_windows.monthly_window(datetime(2027, 12, 1, 11, tzinfo=UTC), zone)
        assert start == datetime(2027, 11, 1, tzinfo=zone)
        assert end - start == timedelta(days=30, hours=1)

    def test_monthly_zone_comes_from_review_timezone(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        monkeypatch.setenv("REVIEW_TIMEZONE", "America/Chicago")
        now = datetime(2027, 1, 1, 12, tzinfo=UTC)
        window = log_review_windows.window_for("monthly", "practice_a", now)
        assert window is not None
        assert window.start == datetime(2026, 12, 1, 6, tzinfo=UTC)
        assert window.end == datetime(2027, 1, 1, 6, tzinfo=UTC)

    def test_monthly_defaults_to_utc(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        monkeypatch.delenv("REVIEW_TIMEZONE", raising=False)
        window = log_review_windows.window_for(
            "monthly", "practice_a", datetime(2027, 1, 1, 14, tzinfo=UTC)
        )
        assert window == (datetime(2026, 12, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC), None)

    def test_a_month_already_reviewed_is_not_reviewed_again(self) -> None:
        now = datetime(2027, 1, 1, 14, tzinfo=UTC)
        with patch.object(
            log_review_windows, "reviewed_until", return_value=datetime(2027, 1, 1, tzinfo=UTC)
        ):
            assert log_review_windows.window_for("monthly", "practice_a", now) is None

    def test_the_report_names_time_no_daily_review_covered(self) -> None:
        window = log_review_windows.ReviewWindow(
            _DAY.start, _DAY.end, uncovered_from=datetime(2026, 12, 1, 12, tzinfo=UTC)
        )
        payload = _clean_payload(5)
        with (
            patch.object(hipaa_log_review, "_load_review_payload", return_value=payload),
            patch.object(hipaa_log_review, "_write_report", return_value="stdout://r") as write,
        ):
            hipaa_log_review._review_tenant(
                practice_schema="practice_a", window=window, review_mode="daily", gcs_bucket=None
            )
        written = write.call_args.args[0]
        assert "Not covered by a daily review: 2026-12-01 12:00 to 2026-12-07 12:00 UTC" in written


class TestRunWindows:
    """run() reviews ready practices only, from their stored ends, and moves an
    end on only for a review that finished and could see the rows."""

    def _run(self, monkeypatch, review, *, ready, not_ready=(), mode="24", stored=None):  # type: ignore[no-untyped-def]
        monkeypatch.setenv("REVIEW_WINDOW_HOURS", mode)
        monkeypatch.delenv("REVIEW_TIMEZONE", raising=False)
        with (
            patch.object(hipaa_log_review, "_assert_schema_flag_consistency", return_value=[]),
            patch.object(
                hipaa_log_review,
                "practice_schemas_for_review",
                return_value=(list(ready), list(not_ready)),
            ),
            patch.object(
                log_review_windows, "reviewed_until", side_effect=stored or (lambda *_: None)
            ),
            patch.object(hipaa_log_review, "_review_tenant", side_effect=review) as tenant,
            patch.object(hipaa_log_review, "mark_reviewed") as mark,
            patch.object(hipaa_log_review, "_write_run_record") as record,
        ):
            exit_code = hipaa_log_review.run(gcs_bucket="bucket")
        return exit_code, tenant, mark, record.call_args.args[0]

    def test_an_unready_schema_is_named_not_reviewed_and_does_not_fail(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        def review(practice_schema: str, **_: object) -> hipaa_log_review.TenantScan:
            return hipaa_log_review.TenantScan(total_entries=1, rows_hidden=False)

        exit_code, tenant, _, record = self._run(
            monkeypatch, review, ready=["practice_a"], not_ready=["practice_orphan"]
        )
        assert exit_code == 0
        assert [c.kwargs["practice_schema"] for c in tenant.call_args_list] == ["practice_a"]
        assert record["not_ready"] == ["practice_orphan"]

    def test_only_a_finished_review_that_saw_the_rows_moves_its_end(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        def review(practice_schema: str, **_: object) -> hipaa_log_review.TenantScan:
            if practice_schema == "practice_b":
                msg = "synthetic failure"
                raise RuntimeError(msg)
            hidden = practice_schema == "practice_c"
            return hipaa_log_review.TenantScan(total_entries=0, rows_hidden=hidden)

        _, tenant, mark, _ = self._run(
            monkeypatch, review, ready=["practice_a", "practice_b", "practice_c"]
        )
        (call,) = mark.call_args_list
        end = tenant.call_args_list[0].kwargs["window"].end
        assert call.args == ("daily", "practice_a", end)

    def test_a_retry_skips_practices_this_month_already_covered(self, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        done = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)

        def stored(_mode: str, schema: str) -> datetime | None:
            return done if schema == "practice_a" else None

        def review(practice_schema: str, **_: object) -> hipaa_log_review.TenantScan:
            return hipaa_log_review.TenantScan(total_entries=1, rows_hidden=False)

        exit_code, tenant, mark, record = self._run(
            monkeypatch, review, ready=["practice_a", "practice_b"], mode="720", stored=stored
        )
        assert exit_code == 0
        assert [c.kwargs["practice_schema"] for c in tenant.call_args_list] == ["practice_b"]
        assert record["already_reviewed"] == ["practice_a"]
        assert mark.call_args.args == ("monthly", "practice_b", done)
