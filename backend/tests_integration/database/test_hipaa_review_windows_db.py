# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The log review's windows and practice list, against real Postgres.

Which schemas a run reviews, where each review's stored end lives, and that a
window's rows run from its start up to (not including) its end.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Engine

    from .conftest import AuditReviewHarness

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)


@pytest.fixture
def on_engine(audit_review_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Engine:
    monkeypatch.setattr("app.db.get_engine", lambda: audit_review_engine)
    return audit_review_engine


@pytest.fixture
def practices(on_engine: Engine) -> Iterator[dict[str, str]]:
    """One schema per case the practice list must tell apart."""
    tag = uuid.uuid4().hex[:8]
    schemas = {
        case: f"practice_rv{tag}_{case}" for case in ("ready", "building", "deleted", "orphan")
    }
    schemas["pentest"] = f"practice_pentest_rv{tag}"
    rows = {
        "ready": ("ready", None, False),
        "building": ("in_progress", None, False),
        "deleted": ("ready", datetime.now(UTC), False),
        "pentest": ("ready", None, True),
    }
    with on_engine.begin() as conn:
        for schema in schemas.values():
            conn.execute(text(f"CREATE SCHEMA {schema}"))
        for case, (status, deleted_at, pentest) in rows.items():
            conn.execute(
                text(
                    "INSERT INTO platform.practices (id, name, schema_name, owner_email,"
                    " product, status, is_active, created_at, provisioning_status,"
                    " deleted_at, is_pentest)"
                    " VALUES (:i, 'Review test', :s, 'owner@example.test', 'pablo', 'active',"
                    " true, now(), :status, :deleted_at, :pentest)"
                ),
                {
                    "i": f"rv{tag}{case}",
                    "s": schemas[case],
                    "status": status,
                    "deleted_at": deleted_at,
                    "pentest": pentest,
                },
            )
    yield schemas
    with on_engine.begin() as conn:
        conn.execute(text("DELETE FROM platform.practices WHERE id LIKE :p"), {"p": f"rv{tag}%"})
        conn.execute(text("DELETE FROM platform.system_config WHERE key LIKE 'hipaa_log_review.%'"))
        for schema in schemas.values():
            conn.execute(text(f"DROP SCHEMA {schema}"))


def test_only_ready_practices_are_reviewed_and_the_rest_are_named(
    practices: dict[str, str],
) -> None:
    from app.jobs.hipaa_log_review import _practice_schemas_for_review

    mine = set(practices.values())
    ready, not_ready = _practice_schemas_for_review()

    assert [s for s in ready if s in mine] == [practices["ready"]]
    assert [s for s in not_ready if s in mine] == sorted(
        practices[c] for c in ("building", "deleted", "orphan")
    )


def test_an_orphan_schema_is_reported_and_does_not_fail_the_run(
    practices: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import patch

    from app.jobs import hipaa_log_review

    monkeypatch.delenv("REVIEW_WINDOW_HOURS", raising=False)
    scan = hipaa_log_review.TenantScan(total_entries=1, rows_hidden=False)
    with (
        patch.object(hipaa_log_review, "_assert_schema_flag_consistency", return_value=[]),
        patch.object(hipaa_log_review, "_review_tenant", return_value=scan) as review,
        patch.object(hipaa_log_review, "_write_run_record") as record,
    ):
        exit_code = hipaa_log_review.run(gcs_bucket="bucket")

    assert exit_code == 0
    reviewed = {c.kwargs["practice_schema"] for c in review.call_args_list}
    assert practices["ready"] in reviewed
    assert practices["orphan"] not in reviewed
    assert practices["orphan"] in record.call_args.args[0]["not_ready"]


def test_a_review_end_is_stored_and_replaced(practices: dict[str, str]) -> None:
    from app.jobs.hipaa_log_review import _mark_reviewed, _reviewed_until

    schema = practices["ready"]
    first = datetime(2027, 1, 1, tzinfo=UTC)
    assert _reviewed_until("daily", schema) is None

    _mark_reviewed("daily", schema, first)
    _mark_reviewed("daily", schema, first + timedelta(hours=25))

    assert _reviewed_until("daily", schema) == first + timedelta(hours=25)
    assert _reviewed_until("monthly", schema) is None


def test_the_window_runs_from_since_up_to_until(audit_review: AuditReviewHarness) -> None:
    from app.models.audit import AuditLogEntry

    until = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=1)
    since = until - timedelta(hours=25)
    user = audit_review.seed_user()
    for action, ts in (
        ("before", since - timedelta(seconds=1)),
        ("at_since", since),
        ("last", until - timedelta(seconds=1)),
        ("at_until", until),
    ):
        audit_review.audit_repo.append(
            AuditLogEntry(
                user_id=user,
                action=action,
                resource_type="admin",
                resource_id="admin-resource",
                timestamp=ts.isoformat(),
            )
        )
    audit_review.session.flush()

    rows = audit_review.audit_repo.metadata_for_review(since=since, until=until)

    assert [r["action"] for r in rows] == ["at_since", "last"]
