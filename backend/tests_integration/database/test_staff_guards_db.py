# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The database keeps a staff member from acting as a clinician, races included.

Runs as the NOBYPASSRLS ``pablo`` role on a schema built by the real
``create_practice_schema``. The kind change is always made by ADMIN, who holds
no grant on anybody's client: the ``practice_staff`` guard must see the
member's grants and visits even so, which a plain trigger under the caller's
row policies would not.

What each test would catch: a guarded column left without its trigger; a
guard that reads under the caller's policies; an unarmed write let through;
an update that makes a staff member's old visit or grant live again; a
guard that checks before it waits for the member's lock (the interleavings);
a transfer that locks its two members in the order it writes them.
"""

from __future__ import annotations

import contextlib
import os
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests_integration.database.test_group_sessions_rls import _as
from tests_integration.database.test_practice_membership import _waits_on

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from sqlalchemy.engine import Connection, Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_OWNER, _ADMIN, _B, _C = (str(uuid.uuid4()) for _ in range(4))
_STAFF = "STAFF_CANNOT_ACT_AS_CLINICIAN"
_HOLDS = "HOLDS_CLIENTS"


@pytest.fixture(scope="module")
def schema(engine: Engine) -> Iterator[str]:
    from app.db.provisioning import create_practice_schema

    name = f"practice_test_staff_{uuid.uuid4().hex[:8]}"
    create_practice_schema(engine, name)
    practice_id = f"test-practice-{uuid.uuid4().hex[:8]}"
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO platform.practices (id, name, schema_name, owner_email,"
                " owner_user_id, product, status, is_active, created_at)"
                " VALUES (:id, 'Staff Practice', :schema, 'owner@example.com',"
                " CAST(:owner AS uuid), 'pablo', 'active', TRUE, now())"
            ),
            {"id": practice_id, "schema": name, "owner": _OWNER},
        )
        _as(conn, name, _OWNER)
        conn.execute(
            text(
                "INSERT INTO practice_admins (user_id, granted_by, granted_at)"
                " VALUES (:a, :o, now())"
            ),
            {"a": _ADMIN, "o": _OWNER},
        )
    yield name
    with engine.begin() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{name}" CASCADE'))
        conn.execute(text("DELETE FROM platform.practices WHERE id = :id"), {"id": practice_id})


def _grant(
    conn: Connection, schema: str, user_id: str, pid: str, role: str = "co_treating"
) -> None:
    _as(conn, schema, user_id)
    conn.execute(
        text(
            "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role)"
            " VALUES (CAST(:p AS uuid), :u, :u, :role)"
        ),
        {"p": pid, "u": user_id, "role": role},
    )


def _client(engine: Engine, schema: str, holder: str, role: str = "primary") -> str:
    """A new client with *holder* granted *role* on it."""
    pid = str(uuid.uuid4())
    with engine.begin() as conn:
        _as(conn, schema, holder)
        conn.execute(
            text(
                "INSERT INTO patients (id, first_name, last_name, first_name_lower,"
                " last_name_lower, status, session_count, created_at, updated_at)"
                " VALUES (CAST(:p AS uuid), 'Sam', 'Client', 'sam', 'client', 'active', 0,"
                " now(), now())"
            ),
            {"p": pid},
        )
        _grant(conn, schema, holder, pid, role)
    return pid


def _book(conn: Connection, schema: str, user_id: str, pid: str, start: datetime) -> None:
    _as(conn, schema, user_id)
    conn.execute(
        text(
            "INSERT INTO appointments (id, user_id, patient_id, title, start_at, end_at,"
            " duration_minutes, status, session_type, is_exception, reminder_24h_sent,"
            " reminder_1h_sent, created_at) VALUES (gen_random_uuid(), CAST(:u AS uuid),"
            " CAST(:p AS uuid), 'Session', :s, :e, 50, 'confirmed', 'individual', false,"
            " false, false, now())"
        ),
        {"u": user_id, "p": pid, "s": start, "e": start + timedelta(minutes=50)},
    )


def _make_staff(conn: Connection, schema: str, member: str, *, armed_as: str = _ADMIN) -> None:
    _as(conn, schema, armed_as)
    conn.execute(
        text("INSERT INTO practice_staff (user_id, made_by, made_at) VALUES (:m, :b, now())"),
        {"m": member, "b": _ADMIN},
    )


def _future(days: int = 3) -> datetime:
    return (datetime.now(UTC) + timedelta(days=days)).replace(microsecond=0)


def _is_staff(engine: Engine, schema: str, member: str) -> bool:
    with engine.begin() as conn:
        _as(conn, schema, _ADMIN)
        return bool(
            conn.execute(
                text("SELECT count(*) FROM practice_staff WHERE user_id = :m"), {"m": member}
            ).scalar_one()
        )


def _holds_anything(engine: Engine, schema: str, member: str) -> bool:
    """A live grant or a future visit, read as the member, who sees their own rows."""
    with engine.begin() as conn:
        _as(conn, schema, member)
        grants = conn.execute(
            text(
                "SELECT count(*) FROM patient_clinicians WHERE user_id = :m"
                " AND (expires_at IS NULL OR expires_at > now())"
            ),
            {"m": member},
        ).scalar_one()
        visits = conn.execute(
            text(
                "SELECT count(*) FROM appointments WHERE user_id = :m"
                " AND start_at > now() AND status <> 'cancelled'"
            ),
            {"m": member},
        ).scalar_one()
    return bool(grants or visits)


def _end_everything(engine: Engine, schema: str, member: str) -> None:
    """End the member's grants and cancel their future visits, as the member."""
    with engine.begin() as conn:
        _as(conn, schema, member)
        conn.execute(
            text(
                "UPDATE appointments SET status = 'cancelled'"
                " WHERE start_at > now() AND user_id = :m"
            ),
            {"m": member},
        )
        conn.execute(
            text("UPDATE patient_clinicians SET expires_at = now() WHERE user_id = :m"),
            {"m": member},
        )


class TestTheGuardFunction:
    def test_is_a_volatile_definer_owned_by_the_directory_role_with_a_pinned_path(
        self, engine: Engine, schema: str
    ) -> None:
        with engine.begin() as conn:
            row = conn.execute(
                text(
                    "SELECT provolatile, prosecdef, pg_get_userbyid(proowner), proconfig"
                    " FROM pg_proc WHERE oid = to_regprocedure(:fn)"
                ),
                {"fn": f"{schema}.practice_staff_guard()"},
            ).one()
        assert row[0] == "v"
        assert row[1] is True
        assert row[2] == "pablo_practice_directory"
        assert row[3] == [f"search_path=pg_catalog, {schema}, pg_temp"]

    @pytest.mark.parametrize(
        ("table", "column"),
        [
            ("patient_clinicians", "user_id"),
            ("appointments", "user_id"),
            ("therapy_sessions", "user_id"),
            ("notes", "author_user_id"),
            ("note_signatures", "signed_by"),
            ("session_dictations", "author_user_id"),
        ],
    )
    def test_every_column_naming_the_clinician_carries_the_trigger(
        self, engine: Engine, schema: str, table: str, column: str
    ) -> None:
        with engine.begin() as conn:
            args = conn.execute(
                text(
                    "SELECT encode(tgargs, 'escape') FROM pg_trigger"
                    " WHERE tgrelid = to_regclass(:t) AND tgname = :n"
                ),
                {"t": f"{schema}.{table}", "n": f"{table}_staff_guard"},
            ).scalar_one()
        assert args.split("\\000")[0] == column

    @pytest.mark.parametrize(
        ("table", "watched"),
        [
            ("appointments", ["user_id", "start_at", "status"]),
            ("patient_clinicians", ["user_id", "starts_at", "expires_at"]),
            ("notes", ["author_user_id"]),
        ],
    )
    def test_the_trigger_watches_the_columns_that_make_a_row_live(
        self, engine: Engine, schema: str, table: str, watched: list[str]
    ) -> None:
        with engine.begin() as conn:
            columns = conn.execute(
                text(
                    "SELECT a.attname FROM pg_trigger t"
                    " JOIN pg_attribute a ON a.attrelid = t.tgrelid AND a.attnum = ANY(t.tgattr)"
                    " WHERE t.tgrelid = to_regclass(:t) AND t.tgname = :n"
                ),
                {"t": f"{schema}.{table}", "n": f"{table}_staff_guard"},
            ).scalars()
            assert sorted(columns) == sorted(watched)


class TestMakingStaff:
    def test_refused_while_the_member_holds_a_client_the_admin_cannot_see(
        self, engine: Engine, schema: str
    ) -> None:
        member = str(uuid.uuid4())
        _client(engine, schema, member)
        with engine.begin() as conn, pytest.raises(DBAPIError, match=_HOLDS):
            _make_staff(conn, schema, member)
        assert not _is_staff(engine, schema, member)

    def test_refused_while_the_member_has_a_future_visit(self, engine: Engine, schema: str) -> None:
        member = str(uuid.uuid4())
        pid = _client(engine, schema, member)
        with engine.begin() as conn:
            _book(conn, schema, member, pid, _future())
            conn.execute(
                text("UPDATE patient_clinicians SET expires_at = now() WHERE user_id = :m"),
                {"m": member},
            )
        with engine.begin() as conn, pytest.raises(DBAPIError, match=_HOLDS):
            _make_staff(conn, schema, member)

    def test_allowed_once_grants_ended_and_visits_are_past_or_cancelled(
        self, engine: Engine, schema: str
    ) -> None:
        member = str(uuid.uuid4())
        pid = _client(engine, schema, member)
        with engine.begin() as conn:
            _book(conn, schema, member, pid, _future(-3))
            _book(conn, schema, member, pid, _future(5))
        _end_everything(engine, schema, member)
        with engine.begin() as conn:
            _make_staff(conn, schema, member)
        assert _is_staff(engine, schema, member)

    def test_an_unarmed_write_is_refused(self, engine: Engine, schema: str) -> None:
        member = str(uuid.uuid4())
        _client(engine, schema, member)
        with engine.begin() as conn, pytest.raises(DBAPIError, match="no user is armed"):
            _make_staff(conn, schema, member, armed_as="")
        assert not _is_staff(engine, schema, member)


class TestAStaffMember:
    @pytest.fixture
    def staff(self, engine: Engine, schema: str) -> str:
        member = str(uuid.uuid4())
        with engine.begin() as conn:
            _make_staff(conn, schema, member)
        return member

    @pytest.mark.parametrize("role", ["primary", "co_treating", "supervisor", "covering"])
    def test_cannot_be_granted_a_client(
        self, engine: Engine, schema: str, staff: str, role: str
    ) -> None:
        pid = _client(engine, schema, _B)
        with engine.begin() as conn, pytest.raises(DBAPIError, match=_STAFF):
            _grant(conn, schema, staff, pid, role)

    def test_cannot_be_booked(self, engine: Engine, schema: str, staff: str) -> None:
        pid = _client(engine, schema, _B)
        with engine.begin() as conn, pytest.raises(DBAPIError, match=_STAFF):
            _book(conn, schema, staff, pid, _future())

    def test_cannot_record_a_session(self, engine: Engine, schema: str, staff: str) -> None:
        pid = _client(engine, schema, _B)
        with engine.begin() as conn:
            _as(conn, schema, staff)
            with pytest.raises(DBAPIError, match=_STAFF):
                conn.execute(
                    text(
                        "INSERT INTO therapy_sessions (id, user_id, patient_id, session_date,"
                        " session_number, status, transcript, created_at, updated_at)"
                        " VALUES (gen_random_uuid(), CAST(:u AS uuid), CAST(:p AS uuid), now(),"
                        " 1, 'pending_review', '{}'::jsonb, now(), now())"
                    ),
                    {"u": staff, "p": pid},
                )

    def test_cannot_author_a_note_even_on_a_colleagues_client(
        self, engine: Engine, schema: str, staff: str
    ) -> None:
        pid = _client(engine, schema, _B)
        with engine.begin() as conn:
            _as(conn, schema, _B)
            with pytest.raises(DBAPIError, match=_STAFF):
                conn.execute(
                    text(
                        "INSERT INTO notes (id, patient_id, author_user_id, created_at,"
                        " updated_at) VALUES (gen_random_uuid(), CAST(:p AS uuid),"
                        " CAST(:u AS uuid), now(), now())"
                    ),
                    {"u": staff, "p": pid},
                )

    def test_a_clinician_is_unaffected(self, engine: Engine, schema: str) -> None:
        pid = _client(engine, schema, _B)
        with engine.begin() as conn:
            _book(conn, schema, _B, pid, _future(9))


class TestUpdatingAStaffMembersOldRows:
    """A staff member keeps past visits, cancelled visits and ended grants.

    An update that leaves such a row past, cancelled or ended is allowed; one
    that makes it live again is refused, whichever columns its SET names.
    """

    @pytest.fixture
    def rows(self, engine: Engine, schema: str) -> dict[str, str]:
        member = str(uuid.uuid4())
        pid = _client(engine, schema, member)
        with engine.begin() as conn:
            _book(conn, schema, member, pid, _future(-3))
            _book(conn, schema, member, pid, _future(5))
        _end_everything(engine, schema, member)
        with engine.begin() as conn:
            _make_staff(conn, schema, member)
            _as(conn, schema, member)
            past, cancelled = (
                str(i)
                for i in conn.execute(
                    text("SELECT id FROM appointments WHERE user_id = :m ORDER BY start_at"),
                    {"m": member},
                ).scalars()
            )
        return {"member": member, "patient": pid, "past": past, "cancelled": cancelled}

    def _update(self, engine: Engine, schema: str, rows: dict[str, str], sql: str) -> None:
        with engine.begin() as conn:
            _as(conn, schema, rows["member"])
            result = conn.execute(text(sql), rows)
            assert result.rowcount == 1

    @pytest.mark.parametrize(
        "sql",
        [
            # restore_appointment's write: the SET does not name user_id.
            "UPDATE appointments SET status = 'confirmed', cancelled_at = NULL"
            " WHERE id = CAST(:cancelled AS uuid)",
            "UPDATE appointments SET start_at = start_at + interval '10 days',"
            " end_at = end_at + interval '10 days' WHERE id = CAST(:past AS uuid)",
            "UPDATE patient_clinicians SET expires_at = NULL"
            " WHERE user_id = :member AND patient_id = CAST(:patient AS uuid)",
        ],
        ids=["restore-cancelled", "move-past-to-future", "unexpire-grant"],
    )
    def test_making_a_row_live_again_is_refused(
        self, engine: Engine, schema: str, rows: dict[str, str], sql: str
    ) -> None:
        with pytest.raises(DBAPIError, match=_STAFF):
            self._update(engine, schema, rows, sql)
        assert not _holds_anything(engine, schema, rows["member"])

    def test_handing_a_colleagues_past_visit_to_them_is_refused(
        self, engine: Engine, schema: str, rows: dict[str, str]
    ) -> None:
        pid = _client(engine, schema, _B)
        with engine.begin() as conn:
            _book(conn, schema, _B, pid, _future(-4))
        with engine.begin() as conn:
            _as(conn, schema, _B)
            with pytest.raises(DBAPIError, match=_STAFF):
                conn.execute(
                    text(
                        "UPDATE appointments SET user_id = CAST(:m AS uuid)"
                        " WHERE user_id = CAST(:b AS uuid) AND patient_id = CAST(:p AS uuid)"
                    ),
                    {"m": rows["member"], "b": _B, "p": pid},
                )

    @pytest.mark.parametrize(
        "sql",
        [
            "UPDATE appointments SET status = 'cancelled', cancelled_at = now()"
            " WHERE id = CAST(:cancelled AS uuid)",
            "UPDATE appointments SET status = 'no_show' WHERE id = CAST(:past AS uuid)",
            "UPDATE patient_clinicians SET expires_at = now() - interval '1 day'"
            " WHERE user_id = :member AND patient_id = CAST(:patient AS uuid)",
            "UPDATE appointments SET start_at = start_at + interval '1 day',"
            " end_at = end_at + interval '1 day', user_id = user_id"
            " WHERE id = CAST(:cancelled AS uuid)",
        ],
        ids=["cancel-again", "past-no-show", "expire-grant", "edit-cancelled"],
    )
    def test_keeping_a_row_past_cancelled_or_ended_is_allowed(
        self, engine: Engine, schema: str, rows: dict[str, str], sql: str
    ) -> None:
        self._update(engine, schema, rows, sql)
        assert not _holds_anything(engine, schema, rows["member"])


def _interleave(
    engine: Engine, first: Callable[[Connection], None], second: Callable[[Connection], None]
) -> tuple[bool, Exception | None]:
    """Run *second* while *first* is written and uncommitted; commit *first*, then let it finish.

    Returns whether *second* waited for *first*, and what *second* raised.
    """
    outcome: list[Exception | None] = []

    def run() -> None:
        try:
            with engine.begin() as conn:
                second(conn)
            outcome.append(None)
        except Exception as exc:  # the caller asserts on it
            outcome.append(exc)

    racer = threading.Thread(target=run, daemon=True)
    with engine.connect() as held:
        pid = int(held.execute(text("SELECT pg_backend_pid()")).scalar_one())
        first(held)
        racer.start()
        waited = _waits_on(engine, pid)
        held.commit()
    racer.join(timeout=30)
    assert not racer.is_alive(), "the second write never finished"
    return waited, outcome[0]


class TestRaces:
    def test_a_grant_made_while_the_kind_changes_is_refused(
        self, engine: Engine, schema: str
    ) -> None:
        member = str(uuid.uuid4())
        pid = _client(engine, schema, _B)

        waited, raised = _interleave(
            engine,
            lambda conn: _make_staff(conn, schema, member),
            lambda conn: _grant(conn, schema, member, pid),
        )

        assert waited
        assert _STAFF in str(raised)
        assert _is_staff(engine, schema, member)
        assert not _holds_anything(engine, schema, member)

    def test_a_kind_change_made_while_a_grant_is_written_is_refused(
        self, engine: Engine, schema: str
    ) -> None:
        member = str(uuid.uuid4())
        pid = _client(engine, schema, _B)

        waited, raised = _interleave(
            engine,
            lambda conn: _grant(conn, schema, member, pid),
            lambda conn: _make_staff(conn, schema, member),
        )

        assert waited
        assert _HOLDS in str(raised)
        assert not _is_staff(engine, schema, member)

    def test_a_booking_made_while_the_kind_changes_is_refused(
        self, engine: Engine, schema: str
    ) -> None:
        member = str(uuid.uuid4())
        pid = _client(engine, schema, _B)

        waited, raised = _interleave(
            engine,
            lambda conn: _make_staff(conn, schema, member),
            lambda conn: _book(conn, schema, member, pid, _future()),
        )

        assert waited
        assert _STAFF in str(raised)
        assert not _holds_anything(engine, schema, member)

    def test_a_kind_change_made_while_a_booking_is_written_is_refused(
        self, engine: Engine, schema: str
    ) -> None:
        member = str(uuid.uuid4())
        pid = _client(engine, schema, _B)

        waited, raised = _interleave(
            engine,
            lambda conn: _book(conn, schema, member, pid, _future(4)),
            lambda conn: _make_staff(conn, schema, member),
        )

        assert waited
        assert _HOLDS in str(raised)
        assert not _is_staff(engine, schema, member)


def test_two_opposite_transfers_at_once_both_commit(
    engine: Engine, schema: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """X goes from B to C while Y goes from C to B, each keeping the old primary on.

    Each thread pauses after its first grant until the other has made one too,
    or two seconds pass. Locking in write order, that pause is a deadlock;
    locking both members up front, the second transfer waits for the first.
    """
    from app.routes import patient_clinicians as route

    x, y = _client(engine, schema, _B), _client(engine, schema, _C)
    after_first_grant = threading.Barrier(2)
    real_grant = route.grant
    calls = threading.local()

    def pausing_grant(*args: object, **kwargs: object) -> list[str]:
        written = real_grant(*args, **kwargs)  # type: ignore[arg-type]
        if not getattr(calls, "paused", False):
            calls.paused = True
            with contextlib.suppress(threading.BrokenBarrierError):
                after_first_grant.wait(timeout=2)
        return written

    monkeypatch.setattr(route, "grant", pausing_grant)
    raised: list[Exception] = []

    def transfer(pid: str, previous: str, receiver: str) -> None:
        try:
            with Session(engine) as session:
                _as(session, schema, _OWNER)  # type: ignore[arg-type]
                route.write_transfer(
                    session, schema, pid, previous, receiver, keep_previous=True, by=_OWNER
                )
                session.commit()
        except Exception as exc:  # the assertion below names it
            raised.append(exc)

    threads = [
        threading.Thread(target=transfer, args=(x, _B, _C)),
        threading.Thread(target=transfer, args=(y, _C, _B)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert raised == []
    with engine.begin() as conn:
        _as(conn, schema, _C)
        roles = dict(
            conn.execute(
                text(
                    "SELECT patient_id::text, role FROM patient_clinicians"
                    " WHERE user_id = :u AND expires_at IS NULL"
                ),
                {"u": _C},
            ).all()
        )
    assert roles == {x: "primary", y: "co_treating"}
