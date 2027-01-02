# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What the attestation counts in the compliance bucket, and what it refuses to count."""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from app.jobs import attestation_inventory, hipaa_log_review, pentest_ledger, pentest_runner
from app.jobs.attestation_inventory import INCOMPLETE, NO_REVIEW, REVIEWED, UNCONFIRMED, coverage
from app.jobs.pentest_report_paths import parse_pentest_report_name, pentest_report_name
from app.jobs.review_report_paths import (
    DAILY,
    MONTHLY,
    parse_review_report_name,
    parse_run_record_name,
    review_report_name,
    run_record_name,
)

from tests.attestation_fakes import (
    NOW,
    Bucket,
    fake_blob,
    inventory_for,
    report_for,
    reviewed_report,
    row,
    run_records_for,
    summary_lines,
)

DAYS_WITH = "Days with a daily review of every practice"
NO_DAILY = "Days in that window with no daily review"
NOT_EVERY = "Days a review ran and did not cover every practice"
UNCONFIRMED_DAYS = "Days a review ran that cannot be confirmed to cover every practice"
MONTHS_WITH = "Months with a monthly rollup of every practice"
MONTHS_PARTIAL = "Months a rollup ran and is not shown to cover every practice"


def _at(monkeypatch: pytest.MonkeyPatch, module: object, when: datetime) -> None:
    """Make ``module`` read ``when`` as the present."""

    class _At(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[no-untyped-def,override]
            return when.astimezone(tz)

    monkeypatch.setattr(module, "datetime", _At)


def _written_by_the_review_job(
    monkeypatch: pytest.MonkeyPatch, mode: str, schema: str | None, when: datetime
) -> str:
    """The object name the review job itself gives a report written at ``when``."""
    _at(monkeypatch, hipaa_log_review, when)
    uri = hipaa_log_review._write_report("body", None, review_mode=mode, tenant_schema=schema)
    return uri.removeprefix("stdout://")


def _daily(days_ago: range | list[int], *schemas: str) -> list[str]:
    return [
        review_report_name(DAILY, NOW - timedelta(days=n), schema)
        for n in days_ago
        for schema in schemas
    ]


class TestHeartbeat:
    def test_counts_blobs_within_window(self) -> None:
        now = datetime.now(UTC)
        blobs = [
            fake_blob("heartbeat/a.txt", now - timedelta(days=5)),
            fake_blob("heartbeat/b.txt", now - timedelta(days=20)),
            fake_blob("heartbeat/c.txt", now - timedelta(days=45)),
        ]
        assert attestation_inventory.count_since(blobs, now - timedelta(days=30)) == 2

    def test_latest_name_by_time_created(self) -> None:
        now = datetime.now(UTC)
        blobs = [
            fake_blob("old.txt", now - timedelta(days=30)),
            fake_blob("newer.txt", now - timedelta(days=2)),
            fake_blob("newest.txt", now - timedelta(hours=1)),
        ]
        assert attestation_inventory.latest_name(blobs) == "newest.txt"
        assert attestation_inventory.latest_name([]) is None

    def test_no_heartbeat_file_at_all_is_not_configured(self) -> None:
        report = report_for([])

        assert row(report, "Most recent heartbeat file") == "not configured"
        assert row(report, "Heartbeat files in last 30 days") == "not configured"

    def test_a_heartbeat_file_is_reported(self) -> None:
        report = report_for(["heartbeat/2026-04-13T09-00-00Z.txt"])

        assert row(report, "Most recent heartbeat file") == "`heartbeat/2026-04-13T09-00-00Z.txt`"
        assert row(report, "Heartbeat files in last 30 days") == "1"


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

        report = reviewed_report(names)

        assert row(report, DAYS_WITH) == "3 of 30"
        assert "2026-03-17 to 2026-04-15" in report
        assert row(report, "Most recent daily review") == f"`{names[1]}`"

    def test_the_days_with_no_review_are_listed_by_date(self) -> None:
        report = reviewed_report(_daily([n for n in range(1, 31) if n not in (4, 11)], "a"))

        assert row(report, DAYS_WITH) == "28 of 30"
        assert row(report, NO_DAILY) == "2026-04-05, 2026-04-12"

    def test_no_gap_prints_none(self) -> None:
        report = reviewed_report(_daily(range(1, 31), "practice_a"))

        assert row(report, DAYS_WITH) == "30 of 30"
        for label in (NO_DAILY, NOT_EVERY, UNCONFIRMED_DAYS):
            assert row(report, label) == "none"
        assert (
            "- A daily log review covered every practice on each of the last 30 days."
            in summary_lines(report)
        )

    def test_the_day_is_the_utc_day_and_today_is_not_in_the_window(self) -> None:
        late_yesterday = datetime(2026, 4, 15, 23, 59, 59, tzinfo=UTC)
        early_today = datetime(2026, 4, 16, 0, 0, 1, tzinfo=UTC)
        names = [
            review_report_name(DAILY, late_yesterday, "practice_a"),
            review_report_name(DAILY, early_today, "practice_a"),
        ]

        report = reviewed_report(names)

        assert row(report, DAYS_WITH) == "1 of 30"
        assert "2026-04-15" not in row(report, NO_DAILY)

    def test_a_run_with_no_schema_still_counts(self) -> None:
        day = NOW - timedelta(days=2)
        flat = review_report_name(DAILY, day)
        assert flat == "hipaa-log-review/daily/2026-04-14T12-00-00Z.md"

        report = reviewed_report([flat, review_report_name(MONTHLY, day + timedelta(hours=1))])

        assert row(report, DAYS_WITH) == "1 of 30"
        assert row(report, MONTHS_WITH) == "1"

    def test_monthly_rollups_count_months_not_practices(self) -> None:
        names = [
            review_report_name(MONTHLY, datetime(2026, month, 1, 6, tzinfo=UTC), schema)
            for month in (2, 3, 4)
            for schema in ("practice_a", "practice_b")
        ] + [review_report_name(MONTHLY, datetime(2025, 3, 1, 6, tzinfo=UTC), "practice_a")]

        assert row(reviewed_report(names), MONTHS_WITH) == "3"

    def test_run_records_and_invariant_reports_are_not_reviews(self) -> None:
        day = NOW - timedelta(days=1)
        names = [
            review_report_name("invariants", day),
            "hipaa-log-review/practice_a/daily/notes.md",
            "hipaa-log-review/practice_a/weekly/2026-04-15T07-00-00Z.md",
            "hipaa-log-review/practice_a/daily/extra/2026-04-15T07-00-00Z.md",
        ]
        nothing_reviewed = {
            run_record_name(day): {"mode": DAILY, "reviewed": [], "failed": [], "blind": []}
        }

        report = report_for(names, records=nothing_reviewed)

        assert row(report, DAYS_WITH) == "0 of 30"
        assert "2026-04-15" in row(report, NO_DAILY)
        assert row(report, MONTHS_WITH) == "0"
        assert row(report, "Most recent daily review") == "`(none)`"

    def test_a_listing_that_fails_is_unread_not_zero(self) -> None:
        report = reviewed_report(
            _daily([1], "practice_a"), broken=("hipaa-log-review/", "pentest/", "heartbeat/")
        )

        for label in (
            DAYS_WITH,
            NO_DAILY,
            NOT_EVERY,
            UNCONFIRMED_DAYS,
            MONTHS_WITH,
            MONTHS_PARTIAL,
            "Most recent daily review",
            "Pentest reports in last 90 days",
            "Most recent pentest",
            "Most recent heartbeat file",
            "Heartbeat files in last 30 days",
        ):
            assert row(report, label) == "could not be read", label

    def test_one_failed_listing_leaves_the_others_as_read(self) -> None:
        report = reviewed_report(_daily([1], "practice_a"), broken=("pentest/",))

        assert row(report, DAYS_WITH) == "1 of 30"
        assert row(report, "Pentest reports in last 90 days") == "could not be read"


class TestEveryPracticeCovered:
    """A day counts only when its run records show no practice left out."""

    def test_one_practice_never_reviewed_is_not_thirty_of_thirty(self) -> None:
        """One practice reviewed every day, the other failing every day."""
        names = _daily(range(1, 31), "practice_a")

        report = report_for(names, records=run_records_for(names, failed=["practice_b"]))

        assert row(report, DAYS_WITH) == "0 of 30"
        assert row(report, NO_DAILY) == "none"
        assert row(report, NOT_EVERY).endswith("(the review failed for 1 practice)")
        assert row(report, NOT_EVERY).count("2026-") == 30
        [line] = [ln for ln in summary_lines(report) if "daily log review" in ln]
        assert line.startswith("- GAP: 30 of the last 30 days had no daily log review of every")

    def test_a_practice_missing_one_day_makes_that_day_a_gap(self) -> None:
        both = _daily([n for n in range(1, 31) if n != 4], "practice_a", "practice_b")
        only_a = _daily([4], "practice_a")
        records = run_records_for(both) | run_records_for(only_a, failed=["practice_b"])

        report = report_for([*both, *only_a], records=records)

        assert row(report, DAYS_WITH) == "29 of 30"
        assert row(report, NOT_EVERY) == "2026-04-12 (the review failed for 1 practice)"
        assert (
            "- GAP: 1 of the last 30 days had no daily log review of every practice (2026-04-12)."
            in summary_lines(report)
        )

    def test_a_review_that_could_not_read_a_log_did_not_cover_it(self) -> None:
        """The review job lists such a practice as reviewed and as blind, and writes its report."""
        names = _daily([1], "practice_a", "practice_b")

        report = report_for(names, records=run_records_for(names, blind=["practice_b"]))

        assert row(report, DAYS_WITH) == "0 of 30"
        assert row(report, NOT_EVERY) == (
            "2026-04-15 (the review could not read the log of 1 practice)"
        )

    def test_a_second_run_the_same_day_that_covers_the_practice_settles_it(self) -> None:
        first, second = NOW - timedelta(days=1, hours=5), NOW - timedelta(days=1, hours=3)
        names = [
            review_report_name(DAILY, first, "practice_a"),
            review_report_name(DAILY, second, "practice_b"),
        ]
        records = {
            run_record_name(first): {
                "mode": DAILY,
                "reviewed": ["practice_a"],
                "failed": ["practice_b"],
                "blind": [],
            },
            run_record_name(second): {
                "mode": DAILY,
                "reviewed": ["practice_b"],
                "already_reviewed": ["practice_a"],
                "failed": [],
                "blind": [],
            },
        }

        report = report_for(names, records=records)

        assert row(report, DAYS_WITH) == "1 of 30"
        assert row(report, NOT_EVERY) == "none"

    def test_reports_with_no_run_record_are_unconfirmed_not_reviewed_not_failed(self) -> None:
        """What a review by a version from before run records leaves behind."""
        report = report_for(_daily(range(1, 31), "practice_a"))

        assert row(report, DAYS_WITH) == "0 of 30"
        assert row(report, NO_DAILY) == "none"
        assert row(report, NOT_EVERY) == "none"
        assert row(report, UNCONFIRMED_DAYS).endswith("(no run record)")
        [line] = [ln for ln in summary_lines(report) if "daily log review" in ln]
        assert "GAP" not in line
        assert "cannot confirm every practice was covered (no run record)" in line

    @pytest.mark.parametrize(
        "content",
        [
            RuntimeError("read refused"),
            "not json",
            "[]",
            {"mode": DAILY, "failed": [], "blind": []},
            {"mode": DAILY, "reviewed": "practice_a", "failed": [], "blind": []},
            {"mode": "weekly", "reviewed": ["practice_a"], "failed": [], "blind": []},
        ],
    )
    def test_a_run_record_that_cannot_be_read_leaves_the_day_unconfirmed(
        self, content: dict[str, object] | Exception | str
    ) -> None:
        names = _daily([1], "practice_a")
        record = run_record_name(NOW - timedelta(days=1))

        report = report_for(names, records={record: content})

        assert row(report, DAYS_WITH) == "0 of 30"
        assert row(report, UNCONFIRMED_DAYS) == "2026-04-15 (run record could not be read)"
        assert "2026-04-15" not in row(report, NOT_EVERY)

    def test_an_unreadable_record_with_no_report_is_a_day_with_no_review(self) -> None:
        """Every day fully reviewed but one, which holds only a record that cannot be read.

        The record may be a monthly rollup's, or a daily run that reviewed
        nobody. Either way no daily review of any practice is shown, so the
        day is a gap, exactly as it is when the record is not there at all.
        """
        names = _daily([n for n in range(1, 31) if n != 15], "practice_a", "practice_b")
        lone = run_record_name(NOW - timedelta(days=15))
        with_record = report_for(names, records=run_records_for(names) | {lone: "not json"})
        without_it = report_for(names, records=run_records_for(names))

        for report in (with_record, without_it):
            assert row(report, DAYS_WITH) == "29 of 30"
            assert row(report, NO_DAILY) == "2026-04-01"
            assert row(report, UNCONFIRMED_DAYS) == "none"
            assert (
                "- GAP: 1 of the last 30 days had no daily log review of every practice "
                "(2026-04-01)." in summary_lines(report)
            )

    def test_an_unreadable_record_does_not_hide_a_failure_the_others_show(self) -> None:
        day = NOW - timedelta(days=1)
        names = _daily([1], "practice_a")
        records = run_records_for(names, failed=["practice_b"]) | {
            run_record_name(day + timedelta(hours=1)): "not json"
        }

        report = report_for(names, records=records)

        assert row(report, NOT_EVERY) == "2026-04-15 (the review failed for 1 practice)"

    def test_a_monthly_run_record_says_nothing_about_the_daily_review(self) -> None:
        day = NOW - timedelta(days=1)
        names = [review_report_name(DAILY, day, "a"), review_report_name(MONTHLY, day, "a")]
        records = run_records_for(names[:1]) | {
            run_record_name(day + timedelta(hours=1)): {
                "mode": MONTHLY,
                "reviewed": ["a"],
                "failed": ["b"],
                "blind": [],
            }
        }

        report = report_for(names, records=records)

        assert row(report, DAYS_WITH) == "1 of 30"
        assert row(report, MONTHS_WITH) == "0"
        assert row(report, MONTHS_PARTIAL) == "2026-04 (the review failed for 1 practice)"

    def test_a_rollup_from_before_run_records_is_unconfirmed(self) -> None:
        old = review_report_name(MONTHLY, datetime(2025, 9, 1, 6, tzinfo=UTC), "practice_a")
        new = review_report_name(MONTHLY, datetime(2026, 4, 1, 6, tzinfo=UTC), "practice_a")

        report = report_for([old, new], records=run_records_for([new]))

        assert row(report, MONTHS_WITH) == "1"
        assert row(report, MONTHS_PARTIAL) == "2025-09 (no run record)"

    def test_only_the_run_records_the_counts_need_are_read(self) -> None:
        rollup = review_report_name(MONTHLY, datetime(2026, 1, 1, 6, tzinfo=UTC), "practice_a")
        old_daily = review_report_name(DAILY, datetime(2026, 1, 20, 7, tzinfo=UTC), "practice_a")
        recent = _daily([1], "practice_a")
        names = [rollup, old_daily, *recent]
        bucket = Bucket(names, records=run_records_for(names))

        inventory_for(bucket)

        assert sorted(bucket.downloads) == sorted(run_records_for([rollup, *recent]))

    @pytest.mark.parametrize(
        ("has_reports", "records", "answer"),
        [
            (False, [], NO_REVIEW),
            (True, [], UNCONFIRMED),
            (True, [None], UNCONFIRMED),
            (False, [None], NO_REVIEW),
            (False, [None, {"reviewed": [], "failed": [], "blind": []}], NO_REVIEW),
            (False, [None, {"reviewed": [], "already_reviewed": ["a"], "failed": []}], UNCONFIRMED),
            (False, [{"reviewed": [], "failed": [], "blind": []}], NO_REVIEW),
            (True, [{"reviewed": ["a"], "failed": [], "blind": []}], REVIEWED),
            (False, [{"reviewed": [], "already_reviewed": ["a"], "failed": []}], REVIEWED),
            (True, [{"reviewed": ["a"], "failed": ["b"], "blind": []}], INCOMPLETE),
            (True, [{"reviewed": ["a"], "failed": [], "blind": ["a"]}], INCOMPLETE),
            (True, [None, {"reviewed": ["a"], "failed": ["b"]}], INCOMPLETE),
        ],
    )
    def test_each_answer(
        self, has_reports: bool, records: list[dict[str, object] | None], answer: str
    ) -> None:
        assert coverage(has_reports, records)[0] == answer


class TestRunRecordNames:
    def test_the_review_job_writes_a_name_the_attestation_reads(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        when = datetime(2026, 4, 15, 7, 0, 3, tzinfo=UTC)
        _at(monkeypatch, hipaa_log_review, when)
        written: list[str] = []
        client = MagicMock()
        client.bucket.return_value = _Recording(written)
        monkeypatch.setattr("google.cloud.storage.Client", lambda: client)

        uri = hipaa_log_review._write_run_record({"mode": DAILY}, gcs_bucket="b")

        assert uri == "gs://b/hipaa-log-review/runs/2026-04-15T07-00-03Z.json"
        assert written == ["hipaa-log-review/runs/2026-04-15T07-00-03Z.json"]
        assert parse_run_record_name(written[0]) == when
        assert parse_review_report_name(written[0]) is None

    @pytest.mark.parametrize(
        "name",
        [
            "hipaa-log-review/runs/2026-04-15.json",
            "hipaa-log-review/runs/2026-04-15T07-00-03Z.md",
            "hipaa-log-review/practice_a/daily/2026-04-15T07-00-03Z.md",
            "pentest/runs/2026-04-15T07-00-03Z.json",
        ],
    )
    def test_anything_else_is_not_a_run_record(self, name: str) -> None:
        assert parse_run_record_name(name) is None


class _Recording:
    def __init__(self, written: list[str]) -> None:
        self.written = written

    def blob(self, name: str) -> "_Recording":
        self.written.append(name)
        return self

    def upload_from_string(self, _body: str, content_type: str) -> None:
        assert content_type == "application/json"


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


class TestPentestReports:
    def _report_written_by_the_runner(
        self, monkeypatch: pytest.MonkeyPatch, when: datetime, run_id: str
    ) -> str:
        _at(monkeypatch, pentest_runner, when)
        return pentest_runner._write_report("body", None, run_id).removeprefix("stdout://")

    def test_one_run_with_the_ledger_beside_it_is_one_report(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The runner rewrites the ledger on a run, so the ledger is as new as the report."""
        ran = NOW - timedelta(days=3)
        report_name = self._report_written_by_the_runner(monkeypatch, ran, "0a1b2c3d")
        capsys.readouterr()
        assert pentest_ledger.LEDGER_BLOB_NAME.startswith("pentest/")

        report = report_for([report_name, pentest_ledger.LEDGER_BLOB_NAME])

        assert row(report, "Pentest reports in last 90 days") == "1"
        assert row(report, "Most recent pentest") == f"`{report_name}`"
        assert "- Security test reports in the last 90 days: 1." in summary_lines(report)

    def test_only_the_ledger_is_no_report(self) -> None:
        report = report_for([pentest_ledger.LEDGER_BLOB_NAME])

        assert row(report, "Pentest reports in last 90 days") == "0"
        assert row(report, "Most recent pentest") == "`(none)`"
        assert "- GAP: no security test report in the last 90 days." in summary_lines(report)

    def test_the_count_and_the_most_recent_use_the_time_in_the_name(self) -> None:
        """Every object in the fake bucket was created today; two reports are older than 90 days."""
        names = [
            pentest_report_name(NOW - timedelta(days=n), f"run{n}") for n in (3, 40, 89, 91, 200)
        ]

        report = report_for(names)

        assert row(report, "Pentest reports in last 90 days") == "3"
        assert row(report, "Most recent pentest") == f"`{names[0]}`"

    def test_a_report_older_than_the_window_is_still_the_most_recent(self) -> None:
        old = pentest_report_name(NOW - timedelta(days=120), "run120")

        report = report_for([old])

        assert row(report, "Pentest reports in last 90 days") == "0"
        assert row(report, "Most recent pentest") == f"`{old}`"

    def test_a_built_name_reads_back(self) -> None:
        when = datetime(2026, 4, 13, 2, 0, 7, tzinfo=UTC)

        assert parse_pentest_report_name(pentest_report_name(when, "0a1b2c3d")) == when
        assert parse_pentest_report_name("pentest/2026-04-13T02-00-07Z.md") == when

    @pytest.mark.parametrize(
        "name",
        [
            "pentest/hypothesis-ledger.jsonl",
            "pentest/hypothesis-ledger.md",
            "pentest/2026-04-13T02-00-07Z-0a1b2c3d.json",
            "pentest/2026-04-13T02-00-07Z-.md",
            "pentest/2026-04-13T02-00-07Zx.md",
            "pentest/bundles/2026-04-13T02-00-07Z-0a1b2c3d.md",
            "pentest/2026-13-40T02-00-07Z-0a1b2c3d.md",
            "heartbeat/2026-04-13T02-00-07Z-0a1b2c3d.md",
        ],
    )
    def test_anything_else_is_not_a_report(self, name: str) -> None:
        assert parse_pentest_report_name(name) is None


def test_run_record_fixture_matches_what_the_review_job_writes() -> None:
    """The fake run records carry the keys the review job's own record does."""
    [record] = run_records_for(_daily([1], "practice_a")).values()

    source = json.dumps(sorted(record))
    for key in ("mode", "reviewed", "already_reviewed", "failed", "blind", "not_ready"):
        assert key in source
