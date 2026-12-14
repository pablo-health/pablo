# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The merge's move arm: it reaches exactly its two clients, and only while moving.

A merge updates rows other clinicians own, which their own policies refuse to
anyone else. The arm opens that for one ``client_merges`` row with ``moving``
set, inside the transaction that set it. These tests run as the suite's
non-superuser role against a schema built from the tenant template, which is
where the policies live.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Connection, Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

_OWNER, _A, _B, _COTREATER = (str(uuid.uuid4()) for _ in range(4))
_START = datetime(2026, 12, 1, 15, tzinfo=UTC)


class _Practice:
    def __init__(self, schema: str, x: str, y: str, z: str, sessions: dict[str, str]) -> None:
        self.schema = schema
        #: X and Y are the pair being merged; Z is a third client of A's.
        self.x, self.y, self.z = x, y, z
        self.sessions = sessions


def _as(conn: Connection, schema: str, user_id: str, merge_id: str = "") -> None:
    conn.execute(text(f"SET LOCAL search_path = {schema}, platform, public"))
    conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": user_id})
    conn.execute(text("SELECT set_config('app.client_merge_id', :m, true)"), {"m": merge_id})


def _client(conn: Connection, schema: str, primary: str, name: str) -> str:
    pid = str(uuid.uuid4())
    _as(conn, schema, primary)
    conn.execute(
        text(
            "INSERT INTO patients (id, first_name, last_name, first_name_lower, last_name_lower,"
            " status, session_count, created_at, updated_at) VALUES (CAST(:p AS uuid), :n, 'Doe',"
            " lower(:n), 'doe', 'active', 0, now(), now())"
        ),
        {"p": pid, "n": name},
    )
    conn.execute(
        text(
            "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role)"
            " VALUES (CAST(:p AS uuid), :u, :u, 'primary')"
        ),
        {"p": pid, "u": primary},
    )
    return pid


def _session(conn: Connection, schema: str, user_id: str, patient_id: str) -> str:
    sid = str(uuid.uuid4())
    _as(conn, schema, user_id)
    conn.execute(
        text(
            "INSERT INTO therapy_sessions (id, user_id, patient_id, session_date, session_number,"
            " status, transcript, created_at) VALUES (CAST(:s AS uuid), CAST(:u AS uuid),"
            " CAST(:p AS uuid), :start, 1, 'pending_review', CAST('{}' AS jsonb), now())"
        ),
        {"s": sid, "u": user_id, "p": patient_id, "start": _START},
    )
    return sid


@pytest.fixture(scope="module")
def practice(engine: Engine) -> Iterator[_Practice]:
    from app.db.provisioning import create_practice_schema

    schema = f"practice_test_merge_rls_{uuid.uuid4().hex[:8]}"
    create_practice_schema(engine, schema)
    practice_id = f"test-practice-{uuid.uuid4().hex[:8]}"
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO platform.practices (id, name, schema_name, owner_email,"
                " owner_user_id, product, status, is_active, created_at)"
                " VALUES (:id, 'Merge Practice', :schema, 'owner@example.com',"
                " CAST(:owner AS uuid), 'pablo', 'active', TRUE, now())"
            ),
            {"id": practice_id, "schema": schema, "owner": _OWNER},
        )
        x = _client(conn, schema, _A, "Xan")
        y = _client(conn, schema, _B, "Yan")
        z = _client(conn, schema, _A, "Zan")
        for pid in (x, y):
            _as(conn, schema, _COTREATER)
            conn.execute(
                text(
                    "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role)"
                    " VALUES (CAST(:p AS uuid), :u, :u, 'co_treating')"
                ),
                {"p": pid, "u": _COTREATER},
            )
        sessions = {
            "x": _session(conn, schema, _A, x),
            "y": _session(conn, schema, _B, y),
            "z": _session(conn, schema, _A, z),
        }
    yield _Practice(schema, x, y, z, sessions)
    with engine.begin() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        conn.execute(text("DELETE FROM platform.practices WHERE id = :id"), {"id": practice_id})


def _open_merge(
    conn: Connection, p: _Practice, by: str, *, moving: bool = True, merged: str = ""
) -> str:
    merge_id = str(uuid.uuid4())
    _as(conn, p.schema, by)
    conn.execute(
        text(
            "INSERT INTO client_merges (id, survivor_id, merged_id, merged_by, merged_at,"
            " survivor_before, merged_before, state, moving) VALUES (CAST(:m AS uuid),"
            " CAST(:s AS uuid), CAST(:d AS uuid), CAST(:by AS uuid), now(), '{}', '{}',"
            " 'done', :moving)"
        ),
        {"m": merge_id, "s": p.x, "d": merged or p.y, "by": by, "moving": moving},
    )
    return merge_id


def _move(conn: Connection, p: _Practice, frm: str, to: str, merge_id: str = "") -> int:
    _as(conn, p.schema, _OWNER, merge_id)
    return conn.execute(
        text(
            "UPDATE therapy_sessions SET patient_id = CAST(:to AS uuid)"
            " WHERE patient_id = CAST(:frm AS uuid)"
        ),
        {"to": to, "frm": frm},
    ).rowcount


def test_unarmed_the_owner_cannot_move_a_colleagues_row(engine: Engine, practice: _Practice):
    with engine.connect() as conn, conn.begin():
        assert _move(conn, practice, practice.y, practice.x) == 0
        conn.rollback()


def test_armed_the_merge_moves_only_its_two_clients(engine: Engine, practice: _Practice):
    with engine.connect() as conn:
        trans = conn.begin()
        merge_id = _open_merge(conn, practice, _OWNER)
        assert _move(conn, practice, practice.y, practice.x, merge_id) == 1
        assert _move(conn, practice, practice.z, practice.x, merge_id) == 0
        trans.rollback()


def test_armed_a_row_cannot_be_moved_to_a_third_client(engine: Engine, practice: _Practice):
    with engine.connect() as conn:
        trans = conn.begin()
        merge_id = _open_merge(conn, practice, _OWNER)
        with pytest.raises(DBAPIError, match="row-level security"):
            _move(conn, practice, practice.y, practice.z, merge_id)
        trans.rollback()


def test_a_merge_that_is_not_moving_arms_nothing(engine: Engine, practice: _Practice):
    with engine.connect() as conn:
        trans = conn.begin()
        merge_id = _open_merge(conn, practice, _OWNER, moving=False)
        assert _move(conn, practice, practice.y, practice.x, merge_id) == 0
        assert _move(conn, practice, practice.y, practice.x, str(uuid.uuid4())) == 0
        trans.rollback()


def test_another_transaction_never_sees_the_merge_armed(engine: Engine, practice: _Practice):
    with engine.connect() as merging, engine.connect() as other:
        trans = merging.begin()
        merge_id = _open_merge(merging, practice, _OWNER)
        with other.begin():
            assert _move(other, practice, practice.y, practice.x, merge_id) == 0
        trans.rollback()


@pytest.mark.parametrize(
    ("who", "merged", "allowed"),
    [
        ("owner", "y", True),
        ("primary_on_both", "z", True),
        ("primary_on_one", "y", False),
        ("cotreater", "y", False),
    ],
)
def test_who_may_open_a_merge(
    engine: Engine, practice: _Practice, who: str, merged: str, allowed: bool
) -> None:
    by = {"owner": _OWNER, "primary_on_both": _A, "primary_on_one": _A, "cotreater": _COTREATER}
    merged_id = {"y": practice.y, "z": practice.z}[merged]
    with engine.connect() as conn:
        trans = conn.begin()
        if allowed:
            _open_merge(conn, practice, by[who], merged=merged_id)
        else:
            with pytest.raises(DBAPIError, match="row-level security"):
                _open_merge(conn, practice, by[who], merged=merged_id)
        trans.rollback()


def test_a_merge_cannot_be_opened_in_someone_elses_name(engine: Engine, practice: _Practice):
    with engine.connect() as conn:
        trans = conn.begin()
        _as(conn, practice.schema, _A)
        with pytest.raises(DBAPIError, match="row-level security"):
            conn.execute(
                text(
                    "INSERT INTO client_merges (id, survivor_id, merged_id, merged_by, merged_at,"
                    " survivor_before, merged_before, state) VALUES (gen_random_uuid(),"
                    " CAST(:s AS uuid), CAST(:d AS uuid), CAST(:by AS uuid), now(), '{}', '{}',"
                    " 'done')"
                ),
                {"s": practice.x, "d": practice.z, "by": _OWNER},
            )
        trans.rollback()


def _update_merge(conn: Connection, schema: str, user_id: str, merge_id: str, sets: str) -> None:
    _as(conn, schema, user_id)
    conn.execute(
        text(f"UPDATE client_merges SET {sets} WHERE id = CAST(:m AS uuid)"),  # noqa: S608
        {"m": merge_id},
    )


_CLOSE = "undo_closed_at = now(), undo_closed_reason = 'claim_submitted'"


def test_a_merge_row_never_changes_which_clients_it_joined(engine: Engine, practice: _Practice):
    # The co-treater may close undo on X; repointing the merge at Z would arm it over Z's rows.
    with engine.connect() as conn:
        trans = conn.begin()
        merge_id = _open_merge(conn, practice, _OWNER, moving=False)
        with pytest.raises(DBAPIError, match="never changes"):
            _update_merge(
                conn, practice.schema, _COTREATER, merge_id,
                f"moving = true, merged_id = CAST('{practice.z}' AS uuid), {_CLOSE}",
            )  # fmt: skip
        trans.rollback()


def _hand_z_to_b(conn: Connection, practice: _Practice) -> None:
    _as(conn, practice.schema, _A)
    conn.execute(
        text(
            "UPDATE patient_clinicians SET expires_at = now()"
            " WHERE patient_id = CAST(:z AS uuid) AND user_id = :a"
        ),
        {"z": practice.z, "a": _A},
    )
    _as(conn, practice.schema, _B)
    conn.execute(
        text(
            "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role)"
            " VALUES (CAST(:z AS uuid), :b, :b, 'primary')"
        ),
        {"z": practice.z, "b": _B},
    )


@pytest.mark.parametrize(
    ("merger", "arming", "case", "allowed"),
    [
        ("owner", "owner", "", True),
        ("a", "a", "", True),
        ("owner", "cotreater", "", False),
        ("a", "a", "demoted", False),
        # Undone, Z went to B; re-arming would let A read and move B's rows on Z.
        ("a", "a", "undone", False),
    ],
)
def test_who_may_arm_a_merge_made_earlier(
    engine: Engine, practice: _Practice, merger: str, arming: str, case: str, allowed: bool
) -> None:
    who = {"owner": _OWNER, "a": _A, "cotreater": _COTREATER}
    with engine.connect() as conn:
        trans = conn.begin()
        merge_id = _open_merge(
            conn, practice, who[merger], moving=case == "undone", merged=practice.z
        )
        if case == "demoted":
            _as(conn, practice.schema, _A)
            conn.execute(
                text(
                    "UPDATE patient_clinicians SET role = 'co_treating'"
                    " WHERE patient_id = CAST(:x AS uuid) AND user_id = :a"
                ),
                {"x": practice.x, "a": _A},
            )
        if case == "undone":
            _update_merge(conn, practice.schema, _A, merge_id, "state = 'undone', moving = false")
            _hand_z_to_b(conn, practice)
            _session(conn, practice.schema, _B, practice.z)
        sets = "moving = true" + ("" if arming != "cotreater" else f", {_CLOSE}")
        if allowed:
            _update_merge(conn, practice.schema, who[arming], merge_id, sets)
        else:
            with pytest.raises(DBAPIError, match="only the owner"):
                _update_merge(conn, practice.schema, who[arming], merge_id, sets)
        trans.rollback()


def test_an_undone_or_closed_merge_stays_so(engine: Engine, practice: _Practice):
    with engine.connect() as conn:
        trans = conn.begin()
        merge_id = _open_merge(conn, practice, _OWNER, moving=True)
        _update_merge(conn, practice.schema, _OWNER, merge_id, "state = 'undone', moving = false")
        with pytest.raises(DBAPIError, match="only a moving merge"):
            _update_merge(conn, practice.schema, _OWNER, merge_id, "state = 'done'")
        trans.rollback()
    with engine.connect() as conn:
        trans = conn.begin()
        merge_id = _open_merge(conn, practice, _OWNER, moving=True)
        _update_merge(conn, practice.schema, _OWNER, merge_id, "state = 'undone'")
        with pytest.raises(DBAPIError, match="undone merge stays undone"):
            _update_merge(conn, practice.schema, _OWNER, merge_id, "state = 'done'")
        trans.rollback()
    with engine.connect() as conn:
        trans = conn.begin()
        merge_id = _open_merge(conn, practice, _OWNER, moving=False)
        _update_merge(conn, practice.schema, _COTREATER, merge_id, _CLOSE)
        with pytest.raises(DBAPIError, match="closed undo stays closed"):
            _update_merge(conn, practice.schema, _OWNER, merge_id, "undo_closed_at = NULL")
        trans.rollback()
