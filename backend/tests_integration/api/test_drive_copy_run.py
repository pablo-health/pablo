# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The weekly Drive copy, run against real rows and a fake Drive.

The practice and charts are the cross-clinician export module's: Avery holds
Xavier's chart with a visit, a claim and a handed-in form. Avery connected the
Drive and is a practice admin, not a platform admin. The run's file is compared with what the manual
export route sends Avery for the same rows and clock, byte for byte, and every
call to Google checks that no database connection is held while it waits.

Run: ``make test-integration``.
"""

from __future__ import annotations

import base64
import io
import os
import threading
import time
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from sqlalchemy import text
from tests.drive_fakes import BASE, FakeDrive

from tests_integration.api.test_cross_clinician_export_routes import (  # noqa: F401 — fixtures, used by name
    _AVERY,
    _TENANT_EMAIL,
    _arming_here_stays_here,
    _Caller,
    _encryption_key,
    _truncate_audit,
    _user,
    caller,
    client,
    seed,
    tenant_schema,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    import httpx
    from app.drive_copy.run import RunOutcome
    from app.services.email_sender import InMemoryEmailSender
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_AVERY_EMAIL = "avery-drive-copy@example.com"
_OWNER_EMAIL = _TENANT_EMAIL
_TOLD = 2
"""Emails one telling sends: Avery and the owner."""
_PRACTICE_ID = "test-tenant"  # what the export module's tenant context names
_T = datetime(2026, 12, 14, 7, 0, tzinfo=UTC)


class _FixedDatetime(datetime):
    """The chart export's own clock, pinned; reportlab's ``invariant`` pins the PDF's."""

    @classmethod
    def now(cls, tz: Any = None) -> _FixedDatetime:  # type: ignore[override]
        return cls.fromtimestamp(_T.timestamp(), tz)


@pytest.fixture(scope="module")
def avery_is_admin(engine: Engine, tenant_schema: str) -> Iterator[None]:  # noqa: F811
    """Avery as a clinician of the practice whom the owner made a practice admin."""
    from app.db.platform_models import EmailTenantMappingRow, PlatformUserRow, PracticeRow
    from sqlalchemy.orm import Session as OrmSession

    now = datetime.now(UTC)
    with OrmSession(engine) as session:
        practice = session.query(PracticeRow).filter_by(schema_name=tenant_schema).one()
        session.add(
            PlatformUserRow(
                id=_AVERY,
                email=_AVERY_EMAIL,
                name="Avery Ames",
                created_at=now,
            )
        )
        session.add(
            EmailTenantMappingRow(
                email=_AVERY_EMAIL, tenant_id=practice.id, practice_id=practice.id, created_at=now
            )
        )
        session.commit()
    _make_admin(engine, tenant_schema)
    yield
    with engine.begin() as conn:
        conn.execute(text(f"DELETE FROM {tenant_schema}.practice_admins"))  # noqa: S608 — the fixture's own schema
    with OrmSession(engine) as session:
        session.query(EmailTenantMappingRow).filter_by(email=_AVERY_EMAIL).delete()
        session.query(PlatformUserRow).filter_by(id=_AVERY).delete()
        session.commit()


#: Small enough that the test archive goes up in several chunks while it is built.
_SMALL_CHUNK = 4096


@pytest.fixture(autouse=True)
def _drive_key(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from app.settings import get_settings

    monkeypatch.setenv("GOOGLE_DRIVE_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _set_token(engine: Engine, schema: str, sealed: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(f"UPDATE {schema}.practice_drive_copy SET refresh_token = :t"),  # noqa: S608 — the fixture's own schema
            {"t": sealed},
        )


def _make_admin(engine: Engine, schema: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                f"INSERT INTO {schema}.practice_admins (user_id, granted_by, granted_at) "  # noqa: S608 — the fixture's own schema
                "VALUES (CAST(:u AS uuid), CAST(:u AS uuid), now())"
            ),
            {"u": _AVERY},
        )


def _set_platform_admin(engine: Engine, value: bool) -> None:
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE platform.users SET is_platform_admin = :v WHERE id = :id"),
            {"v": value, "id": _AVERY},
        )


def _set_status(engine: Engine, status: str) -> str:
    """Set Avery's account status; return the one it replaced."""
    with engine.begin() as conn:
        return str(
            conn.execute(
                text(
                    "UPDATE platform.users u SET status = :s FROM platform.users old "
                    "WHERE u.id = :id AND old.id = u.id RETURNING old.status"
                ),
                {"s": status, "id": _AVERY},
            ).scalar_one()
        )


@pytest.fixture
def drive() -> FakeDrive:
    return FakeDrive(chunk_multiple=_SMALL_CHUNK)


@pytest.fixture
def connected(
    engine: Engine,
    tenant_schema: str,  # noqa: F811
    seed: Any,  # noqa: F811
    avery_is_admin: None,
) -> Iterator[None]:
    from app.drive_copy.token_crypto import drive_token_key
    from app.services.token_encryption import encrypt_tokens

    _truncate_audit(engine, tenant_schema)
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {tenant_schema}, platform, public"))
        conn.execute(
            text(
                "INSERT INTO practice_drive_copy (id, connected_by_user_id, account_email, "
                "hosted_domain, refresh_token, folder_id, attestation_version, attested_at) "
                "VALUES (CAST(:id AS uuid), CAST(:u AS uuid), 'office@clinic.example', "
                "'clinic.example', :token, 'folder-1', 'v1', now())"
            ),
            {
                "id": str(uuid.uuid4()),
                "u": _AVERY,
                "token": encrypt_tokens({"refresh_token": "1//refresh"}, key=drive_token_key()),
            },
        )
    yield
    with engine.begin() as conn:
        conn.execute(text(f"DELETE FROM {tenant_schema}.practice_drive_copy"))  # noqa: S608 — the fixture's own schema
    _truncate_audit(engine, tenant_schema)


def _held_connections() -> list[str]:
    from app.db import bound_db_sessions, get_engine, get_nested_engine

    held = []
    for name, engine in (("main", get_engine()), ("nested", get_nested_engine())):
        if engine.pool.checkedout():  # type: ignore[attr-defined]
            held.append(f"{name} pool")
    held += ["bound session" for s in bound_db_sessions() if s.in_transaction()]
    return held


class _Run:
    """Runs the copy with the fake Drive, noting any connection held during a Google call."""

    def __init__(self, schema: str, drive: FakeDrive) -> None:
        from app.drive_copy.google_drive import GoogleDriveClient
        from app.services.email_sender import InMemoryEmailSender

        self.schema = schema
        self.drive = drive
        self.email: InMemoryEmailSender = InMemoryEmailSender()
        self.calls = 0
        self.held: list[str] = []
        drive.before_call = self._check
        self.client = GoogleDriveClient(
            client_id="drive-client",
            client_secret="secret",  # noqa: S106 — a fake
            base_url=BASE,
            transport=drive.transport(),
        )

    def _check(self, _request: httpx.Request) -> None:
        self.calls += 1
        self.held += _held_connections()

    def __call__(self) -> RunOutcome:
        from app.drive_copy.run import run_drive_copy

        with (
            patch("app.drive_copy.run.utc_now", return_value=_T),
            patch("app.drive_copy.upload.CHUNK_BYTES", _SMALL_CHUNK),
            patch("app.services.export_service.datetime", _FixedDatetime),
            patch("reportlab.rl_config.invariant", 1),
        ):
            return run_drive_copy(
                self.schema,
                _PRACTICE_ID,
                client=self.client,
                email_sender=self.email,
                sleep=lambda _s: None,
            )


@pytest.fixture
def run(tenant_schema: str, drive: FakeDrive, connected: None) -> _Run:  # noqa: F811
    return _Run(tenant_schema, drive)


def _row(engine: Engine, schema: str) -> dict[str, Any]:
    with engine.connect() as conn:
        return dict(
            conn.execute(text(f"SELECT * FROM {schema}.practice_drive_copy")).mappings().one()  # noqa: S608 — the fixture's own schema
        )


def _a_week_later(engine: Engine, schema: str) -> None:
    """Move the last run back, as the next weekly run would find it."""
    with engine.begin() as conn:
        conn.execute(
            text(
                f"UPDATE {schema}.practice_drive_copy "  # noqa: S608 — the fixture's own schema
                "SET last_run_at = last_run_at - interval '7 days'"
            )
        )


def _audit(engine: Engine, schema: str) -> list[dict[str, Any]]:
    with engine.begin() as conn:
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": _AVERY})
        rows = conn.execute(
            text(f'SELECT action, user_id, changes FROM {schema}.audit_logs ORDER BY "timestamp"')  # noqa: S608 — the fixture's own schema
        )
        return [dict(r) for r in rows.mappings()]


def test_the_copy_is_the_manual_export_byte_for_byte(
    run: _Run,
    client: TestClient,  # noqa: F811
    caller: _Caller,  # noqa: F811
    engine: Engine,
    tenant_schema: str,  # noqa: F811
    fastapi_app: Any,
) -> None:
    from app.routes.practice_export_admin import require_practice_export_admin

    outcome = run()

    assert outcome.status == "copied", outcome
    (file_id,) = run.drive.files
    name, parent, copy = run.drive.files[file_id]
    assert (name, parent) == ("Pablo practice copy 2026-12-14.zip", "folder-1")
    assert len(run.drive.chunk_sizes) >= 2, "chunks went up while the archive was built"
    assert run.held == []

    audit = _audit(engine, tenant_schema)
    exported = [r for r in audit if r["action"] == "tenant_exported"]
    assert len(exported) == 1
    assert str(exported[0]["user_id"]) == _AVERY
    changes = exported[0]["changes"]
    assert changes["destination"] == "google_drive"
    assert changes["file_id"] == file_id
    assert changes["size_bytes"] == len(copy)
    assert changes["patients"] == 1
    assert [r["action"] for r in audit].count("patient_exported") == 1

    # The manual export, by Avery, from the same rows and clock and an empty audit log.
    _truncate_audit(engine, tenant_schema)
    caller.user = _user(_AVERY)
    fastapi_app.dependency_overrides[require_practice_export_admin] = lambda: caller.user
    with (
        patch("app.routes.admin.utc_now", return_value=_T),
        patch("app.services.export_service.datetime", _FixedDatetime),
        patch("reportlab.rl_config.invariant", 1),
    ):
        response = client.post("/api/admin/tenant-export", json={})
    assert response.status_code == 200, response.text

    with zipfile.ZipFile(io.BytesIO(copy)) as ours:
        names = ours.namelist()
    assert any(n.startswith("patients/") for n in names), names
    assert copy == response.content

    row = _row(engine, tenant_schema)
    assert row["kept_file_ids"] == [file_id]
    assert row["consecutive_failures"] == 0
    assert row["last_error_code"] is None
    assert row["last_success_at"] == _T


def test_a_fifth_run_deletes_the_oldest_with_no_connection_held(
    run: _Run,
    engine: Engine,
    tenant_schema: str,  # noqa: F811
) -> None:
    ids = []
    for _ in range(5):
        assert run().status == "copied"
        ids.append(_row(engine, tenant_schema)["kept_file_ids"][0])

    assert run.drive.deleted == [ids[0]]
    assert sorted(run.drive.files) == sorted(ids[1:])
    assert _row(engine, tenant_schema)["kept_file_ids"] == list(reversed(ids[1:]))
    assert run.held == []
    assert run.email.sent == []


def test_a_refused_delete_stays_listed_and_the_next_run_deletes_it(
    run: _Run,
    engine: Engine,
    tenant_schema: str,  # noqa: F811
) -> None:
    ids = []
    for _ in range(4):
        assert run().status == "copied"
        ids.append(_row(engine, tenant_schema)["kept_file_ids"][0])

    run.drive.delete_status[ids[0]] = 403
    assert run().status == "copied"
    fifth = _row(engine, tenant_schema)["kept_file_ids"]
    assert fifth[1:] == list(reversed(ids))
    assert ids[0] in run.drive.files

    del run.drive.delete_status[ids[0]]
    assert run().status == "copied"
    assert run.drive.deleted == [ids[1], ids[0]]
    sixth = _row(engine, tenant_schema)["kept_file_ids"]
    assert sixth[1:] == fifth[:3]
    assert sorted(run.drive.files) == sorted(sixth)


def test_an_access_token_that_runs_out_mid_upload_does_not_fail_the_copy(
    run: _Run,
    engine: Engine,
    tenant_schema: str,  # noqa: F811
) -> None:
    ids = []
    for _ in range(4):
        assert run().status == "copied"
        ids.append(_row(engine, tenant_schema)["kept_file_ids"][0])
    check = run.drive.before_call
    assert check is not None
    puts, refreshes = len(run.drive.puts), run.drive.refreshes

    def expire_on_the_second_put(request: httpx.Request) -> None:
        check(request)
        if (
            request.method == "PUT"
            and len(run.drive.puts) == puts + 1
            and run.drive.refreshes == refreshes + 1
        ):
            run.drive.expire_token()  # this PUT is the first the old token cannot make

    run.drive.before_call = expire_on_the_second_put

    assert run().status == "copied"

    assert run.drive.refreshes == refreshes + 2
    assert run.drive.deleted == [ids[0]], "the delete uses the refreshed token"
    row = _row(engine, tenant_schema)
    assert (row["last_error_code"], row["consecutive_failures"]) == (None, 0)
    assert run.email.sent == []
    assert run.held == []


def test_a_refused_client_secret_is_not_a_withdrawn_grant(
    run: _Run,
    engine: Engine,
    tenant_schema: str,  # noqa: F811
) -> None:
    run.drive.token_refusal = (401, "invalid_client")

    assert run().code == "GOOGLE_REFUSED"

    assert _row(engine, tenant_schema)["last_error_code"] == "GOOGLE_REFUSED"
    assert run.email.sent == [], "a deployment fault: no reconnect email to every practice"


def test_a_withdrawn_grant_needs_a_reconnect_and_tells_the_admins_once(
    run: _Run,
    engine: Engine,
    tenant_schema: str,  # noqa: F811
) -> None:
    run.drive.revoked = True

    assert run().code == "TOKEN_REVOKED"
    assert len(run.email.sent) == _TOLD, "at once, not at the second failure"
    _a_week_later(engine, tenant_schema)
    assert run().code == "TOKEN_REVOKED"

    row = _row(engine, tenant_schema)
    assert row["last_error_code"] == "TOKEN_REVOKED"
    assert row["consecutive_failures"] == 2
    assert sorted(m.to for m in run.email.sent) == sorted([_AVERY_EMAIL, _OWNER_EMAIL])
    assert "Settings > Export" in run.email.sent[0].text
    assert not run.drive.files
    assert [r for r in _audit(engine, tenant_schema) if r["action"] == "tenant_exported"] == []


def test_a_token_sealed_under_another_key_needs_a_reconnect(
    run: _Run,
    engine: Engine,
    tenant_schema: str,  # noqa: F811
) -> None:
    from app.services.token_encryption import encrypt_tokens

    _set_token(engine, tenant_schema, encrypt_tokens({"refresh_token": "1//refresh"}))

    assert run().code == "TOKEN_UNREADABLE"

    row = _row(engine, tenant_schema)
    assert row["last_error_code"] == "TOKEN_UNREADABLE"
    assert sorted(m.to for m in run.email.sent) == sorted([_AVERY_EMAIL, _OWNER_EMAIL])
    assert run.calls == 0, "nothing is asked of Google without a token"
    assert not run.drive.files


def test_other_failures_tell_the_admins_at_the_second_and_not_the_third(
    run: _Run,
    engine: Engine,
    tenant_schema: str,  # noqa: F811
) -> None:
    sent = []
    for _ in range(3):
        run.drive.fail = [(503, 0)] * 10
        outcome = run()
        assert outcome.code == "UPLOAD_FAILED"
        sent.append(len(run.email.sent))
        _a_week_later(engine, tenant_schema)

    assert sent == [0, _TOLD, _TOLD]
    assert _row(engine, tenant_schema)["consecutive_failures"] == 3
    assert [r for r in _audit(engine, tenant_schema) if r["action"] == "tenant_exported"] == []

    assert run().status == "copied"
    row = _row(engine, tenant_schema)
    assert (row["consecutive_failures"], row["last_error_code"]) == (0, None)


@pytest.mark.parametrize("platform_admin", [False, True])
def test_a_connector_who_is_no_longer_a_practice_admin_stops_the_copy(
    run: _Run,
    engine: Engine,
    tenant_schema: str,  # noqa: F811
    platform_admin: bool,
) -> None:
    """Revoked by the owner; being the deployment's platform admin does not stand in."""
    with engine.begin() as conn:
        conn.execute(text(f"DELETE FROM {tenant_schema}.practice_admins"))  # noqa: S608 — the fixture's own schema
    _set_platform_admin(engine, platform_admin)
    try:
        outcome = run()
    finally:
        _set_platform_admin(engine, False)
        _make_admin(engine, tenant_schema)

    assert outcome.code == "CONNECTOR_NOT_ADMIN"
    assert run.calls == 0, "not even a token refresh"
    assert _row(engine, tenant_schema)["last_error_code"] == "CONNECTOR_NOT_ADMIN"
    assert [m.to for m in run.email.sent] == [_OWNER_EMAIL], "the owner hears; Avery no longer"


def test_a_disabled_connector_stops_the_copy(
    run: _Run,
    engine: Engine,
    tenant_schema: str,  # noqa: F811
) -> None:
    """Still a practice admin on paper, but the account is disabled."""
    was = _set_status(engine, "disabled")
    assert was != "disabled"
    try:
        outcome = run()
    finally:
        _set_status(engine, was)

    assert outcome.code == "CONNECTOR_NOT_ADMIN"
    assert run.calls == 0
    assert [m.to for m in run.email.sent] == [_OWNER_EMAIL], "the owner hears; Avery no longer"


def test_a_connector_who_left_the_practice_stops_the_copy(
    run: _Run,
    engine: Engine,
    tenant_schema: str,  # noqa: F811
) -> None:
    from app.db.platform_models import EmailTenantMappingRow, PracticeRow
    from sqlalchemy.orm import Session as OrmSession

    with OrmSession(engine) as session:
        practice = session.query(PracticeRow).filter_by(schema_name=tenant_schema).one()
        assert str(practice.owner_user_id) != _AVERY, "the owner is always a clinician"
        practice_id = practice.id
        session.query(EmailTenantMappingRow).filter_by(email=_AVERY_EMAIL).delete()
        session.commit()
    try:
        outcome = run()
    finally:
        with OrmSession(engine) as session:
            session.add(
                EmailTenantMappingRow(
                    email=_AVERY_EMAIL,
                    tenant_id=practice_id,
                    practice_id=practice_id,
                    created_at=datetime.now(UTC),
                )
            )
            session.commit()

    assert outcome.code == "CONNECTOR_NOT_ADMIN"
    assert run.calls == 0


def test_a_run_waits_for_one_claiming_the_row_and_then_skips(
    run: _Run,
    engine: Engine,
    tenant_schema: str,  # noqa: F811
) -> None:
    outcomes: list[RunOutcome] = []
    with engine.connect() as other:
        other.execute(
            text(f"SELECT 1 FROM {tenant_schema}.practice_drive_copy FOR UPDATE")  # noqa: S608 — the fixture's own schema
        )
        other.execute(
            text(f"UPDATE {tenant_schema}.practice_drive_copy SET last_run_at = :t"),  # noqa: S608 — the fixture's own schema
            {"t": _T - timedelta(minutes=1)},
        )
        racer = threading.Thread(target=lambda: outcomes.append(run()))
        racer.start()
        waited = _until_a_backend_waits_on_a_lock(engine)
        other.commit()
        racer.join(timeout=60)

    assert waited, "the second run never waited on the row lock"
    assert [o.status for o in outcomes] == ["skipped"]
    assert run.calls == 0


def _until_a_backend_waits_on_a_lock(engine: Engine) -> bool:
    """Polled from its own connection: pg_stat_activity is a snapshot within a transaction."""
    deadline = time.monotonic() + 2  # inside the run's lock_timeout
    while time.monotonic() < deadline:
        with engine.connect() as conn:
            waiting = conn.execute(
                text("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'")
            ).scalar_one()
        if waiting:
            return True
        time.sleep(0.02)
    return False


def test_a_run_in_progress_holds_the_practice(
    run: _Run,
    engine: Engine,
    tenant_schema: str,  # noqa: F811
) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(f"UPDATE {tenant_schema}.practice_drive_copy SET last_run_at = :t"),  # noqa: S608 — the fixture's own schema
            {"t": _T - timedelta(minutes=20)},
        )

    assert run().status == "skipped"
    assert run.calls == 0

    _a_week_later(engine, tenant_schema)
    assert run().status == "copied"


def test_a_folder_deleted_in_drive_is_made_again(
    run: _Run,
    engine: Engine,
    tenant_schema: str,  # noqa: F811
) -> None:
    run.drive.folders.clear()

    assert run().status == "copied"

    (folder,) = run.drive.folders
    assert folder != "folder-1"
    (file_id,) = run.drive.files
    assert run.drive.files[file_id][1] == folder
    assert _row(engine, tenant_schema)["folder_id"] == folder
