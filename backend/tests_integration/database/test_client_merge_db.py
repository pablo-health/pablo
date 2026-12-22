# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Merging two client records moves every row, and undo puts every row back.

Two charts held by different clinicians, each with a row in every table the
merge registry names, are merged by the practice owner (who holds no grant on
either) and then unmerged. The before and after pictures are read as the
superuser, so a row the merge failed to reach shows up instead of hiding
behind row security.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests_integration.database.patient_rows import seed_patient_row
from tests_integration.database.rls_row_synth import Owner, Synthesizer, load_catalog

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.patients.merge_undo import UndoResult
    from sqlalchemy.engine import Engine

_db_url = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _db_url or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

#: Columns a merge or undo changes on purpose and does not put back.
_NOT_COMPARED = {
    "patients": {"updated_at"},
    "companion_sessions": {"revoked_at"},
    "companion_auth_challenges": {"consumed"},
    "portal_known_browsers": {"revoked_at", "revoked_by"},
}


class World:
    def __init__(self, schema: str, owner: str, a: str, b: str, x: str, y: str) -> None:
        self.schema, self.owner, self.a, self.b = schema, owner, a, b
        #: X is the older chart (A's), Y the newer one (B's).
        self.x, self.y = x, y


@pytest.fixture(scope="module")
def superuser() -> Iterator[Engine]:
    url = os.environ.get("INTEGRATION_SUPERUSER_DATABASE_URL")
    if not url:
        pytest.skip("INTEGRATION_SUPERUSER_DATABASE_URL is not set")
    eng = create_engine(url)
    yield eng
    eng.dispose()


def _session_as(engine: Engine, schema: str, user: str) -> Session:
    from app.db import arm_current_user_id, set_tenant_schema

    session = Session(engine)
    set_tenant_schema(session, schema)
    arm_current_user_id(session, user)
    return session


def _registry_tables() -> list[str]:
    from app.patients.merge_registry import client_columns

    return sorted({c.table for c in client_columns()})


def _seed_everything(
    engine: Engine, schema: str, user: str, *, created: datetime, shared: dict[str, dict]
) -> str:
    """A chart held by *user* with one row in every registry table; returns its id.

    Parent rows that name no client go in *shared* and are reused by the next
    chart, so both charts hang off the same groups, packets and runs.
    """
    with _session_as(engine, schema, user) as s:
        pid = seed_patient_row(s, user)
        s.execute(
            text("UPDATE patients SET created_at = :c WHERE id = CAST(:p AS uuid)"),
            {"c": created, "p": pid},
        )
        catalog = load_catalog(s, schema)
        synth = Synthesizer(s, schema, Owner(user_id=user, patient_id=pid), catalog)
        for parent, key in (("patients", "id"), ("patient_clinicians", "patient_id")):
            existing = f'SELECT * FROM "{schema}"."{parent}" WHERE "{key}" = :p'  # noqa: S608
            synth.rows[parent] = dict(s.execute(text(existing), {"p": pid}).mappings().one())
        synth.rows.update(shared)
        failed = []
        for table in _registry_tables():
            savepoint = s.begin_nested()
            try:
                synth.row_for(table)
                savepoint.commit()
            except Exception as exc:
                savepoint.rollback()
                failed.append(f"{table}: {str(exc).splitlines()[0]}")
        assert not failed, "could not seed:\n  " + "\n  ".join(failed)
        s.commit()
        for table, row in synth.rows.items():
            if "patient_id" not in row and table != "patients":
                shared.setdefault(table, row)
    return pid


@pytest.fixture(scope="module")
def world(engine: Engine) -> Iterator[World]:
    from app.db.provisioning import create_practice_schema

    schema = f"practice_merge_db_{uuid.uuid4().hex[:8]}"
    create_practice_schema(engine, schema)
    practice_id = f"merge-db-{uuid.uuid4().hex[:8]}"
    owner, a, b = (str(uuid.uuid4()) for _ in range(3))
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO platform.practices (id, name, schema_name, owner_email,"
                " owner_user_id, product, status, is_active, created_at)"
                " VALUES (:id, 'Merge DB', :schema, :email, CAST(:owner AS uuid), 'pablo',"
                " 'active', TRUE, now())"
            ),
            {"id": practice_id, "schema": schema, "owner": owner, "email": f"{owner}@example.com"},
        )
        for user in (a, b):
            conn.execute(
                text(
                    "INSERT INTO platform.users (id, email, name, created_at, status,"
                    " is_platform_admin, chat_quality_review_opt_in,"
                    " session_notes_quality_review_opt_in, inbox_quality_review_opt_in)"
                    " VALUES (CAST(:i AS uuid), :e, 'Clinician', now(), 'approved', false,"
                    " false, false, false)"
                ),
                {"i": user, "e": f"{user}@example.com"},
            )
            conn.execute(
                text(
                    "INSERT INTO platform.email_tenant_mappings"
                    " (email, tenant_id, practice_id, created_at) VALUES (:e, 't', :p, now())"
                ),
                {"e": f"{user}@example.com", "p": practice_id},
            )
    shared: dict[str, dict] = {}
    x = _seed_everything(engine, schema, a, created=datetime(2025, 1, 1, tzinfo=UTC), shared=shared)
    y = _seed_everything(engine, schema, b, created=datetime(2026, 6, 1, tzinfo=UTC), shared=shared)
    yield World(schema, owner, a, b, x, y)
    with engine.begin() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        conn.execute(
            text("DELETE FROM platform.email_tenant_mappings WHERE practice_id = :p"),
            {"p": practice_id},
        )
        conn.execute(
            text("DELETE FROM platform.users WHERE id IN (CAST(:a AS uuid), CAST(:b AS uuid))"),
            {"a": a, "b": b},
        )
        conn.execute(text("DELETE FROM platform.practices WHERE id = :id"), {"id": practice_id})


def _snapshot(superuser: Engine, schema: str) -> dict[str, list[str]]:
    """Every row of every table the merge touches, as sorted JSON text."""
    picture: dict[str, list[str]] = {}
    with superuser.connect() as conn:
        for table in [*_registry_tables(), "patients"]:
            drop = sorted(_NOT_COMPARED.get(table, ()))
            rows = conn.execute(
                text(
                    "SELECT (to_jsonb(t) - CAST(:drop AS text[]))::text"  # noqa: S608
                    f' FROM "{schema}"."{table}" t'
                ),
                {"drop": drop},
            ).scalars()
            picture[table] = sorted(rows)
    return picture


def _on(superuser: Engine, schema: str, patient_id: str) -> dict[str, int]:
    from app.patients.merge_registry import client_columns

    found: dict[str, int] = {}
    with superuser.connect() as conn:
        for entry in client_columns():
            n = conn.execute(
                text(
                    f'SELECT count(*) FROM "{schema}"."{entry.table}"'  # noqa: S608
                    f" WHERE {entry.column} = CAST(:p AS uuid)"
                ),
                {"p": patient_id},
            ).scalar_one()
            if n:
                found[f"{entry.table}.{entry.column}"] = int(n)
    return found


def _patient(superuser: Engine, schema: str, patient_id: str) -> dict[str, Any]:
    with superuser.connect() as conn:
        return dict(
            conn.execute(
                text(f'SELECT * FROM "{schema}".patients WHERE id = CAST(:p AS uuid)'),  # noqa: S608
                {"p": patient_id},
            )
            .mappings()
            .one()
        )


def test_merge_moves_every_row_and_undo_puts_every_row_back(
    engine: Engine, superuser: Engine, world: World
) -> None:
    from app.patients.merge import MergeChoices, merge_clients
    from app.patients.merge_undo import move_stragglers, undo_merge

    with superuser.begin() as conn:
        conn.execute(
            text(
                f"UPDATE \"{world.schema}\".patients SET allergy_status = 'recorded',"  # noqa: S608
                " allergies = CAST(:al AS jsonb), email = :e, phi_email_consent = :c,"
                " phi_email_consent_source = :src WHERE id = CAST(:p AS uuid)"
            ),
            [
                {
                    "p": world.x,
                    "al": '["penicillin"]',
                    "e": "old@example.com",
                    "c": False,
                    "src": "staff",
                },
                {
                    "p": world.y,
                    "al": '["latex"]',
                    "e": "new@example.com",
                    "c": True,
                    "src": "portal",
                },
            ],
        )
    before = _snapshot(superuser, world.schema)
    assert _on(superuser, world.schema, world.y), "the seed put nothing on the newer chart"

    with _session_as(engine, world.schema, world.owner) as s:
        result = merge_clients(
            s, caller_id=world.owner, first_id=world.y, second_id=world.x, choices=MergeChoices()
        )
        s.commit()
        move_stragglers(s, result.merge_id)
        s.commit()
    assert (result.survivor_id, result.merged_id) == (world.x, world.y)
    assert _on(superuser, world.schema, world.y) == {}
    away = _patient(superuser, world.schema, world.y)
    assert str(away["merged_into_id"]) == world.x
    assert away["deleted_at"] is not None
    assert away["merged_at"] == away["deleted_at"]
    kept = _patient(superuser, world.schema, world.x)
    assert sorted(kept["allergies"]) == ["latex", "penicillin"]
    consent = ("email", "phi_email_consent", "phi_email_consent_source")
    assert tuple(kept[c] for c in consent) == ("new@example.com", True, "portal")

    with _session_as(engine, world.schema, world.owner) as s:
        undone = undo_merge(s, merge_id=result.merge_id, caller_id=world.owner)
        s.commit()
    assert undone.skipped == {}
    after = _snapshot(superuser, world.schema)
    changed = {t: (before[t], after[t]) for t in before if before[t] != after[t]}
    assert not changed, f"undo left {sorted(changed)} different"


def _merge(engine: Engine, world: World, first: str, second: str) -> str:
    from app.patients.merge import MergeChoices, merge_clients

    with _session_as(engine, world.schema, world.owner) as s:
        result = merge_clients(
            s, caller_id=world.owner, first_id=first, second_id=second, choices=MergeChoices()
        )
        s.commit()
    return result.merge_id


def _undo(engine: Engine, world: World, merge_id: str, now: datetime | None = None) -> None:
    from app.patients.merge_undo import undo_merge

    with _session_as(engine, world.schema, world.owner) as s:
        undo_merge(s, merge_id=merge_id, caller_id=world.owner, now=now)
        s.commit()


def _refused(fn: Any, *args: Any, **kwargs: Any) -> str:
    from app.patients.merge import MergeRefused

    with pytest.raises(MergeRefused) as caught:
        fn(*args, **kwargs)
    return caught.value.code


def _su(superuser: Engine, world: World, sql: str, **params: Any) -> None:
    with superuser.begin() as conn:
        conn.execute(text(sql.replace("{s}", f'"{world.schema}"')), params)


def test_a_pending_payment_or_a_claim_being_sent_refuses_the_merge(
    engine: Engine, superuser: Engine, world: World
) -> None:
    charge = (
        "UPDATE {s}.patient_charges SET kind = :k, status = :st WHERE patient_id = CAST(:p AS uuid)"
    )
    with superuser.connect() as conn:
        was = conn.execute(
            text(
                f'SELECT kind, status FROM "{world.schema}".patient_charges'  # noqa: S608
                " WHERE patient_id = CAST(:p AS uuid)"
            ),
            {"p": world.y},
        ).one()
    _su(superuser, world, charge, k="payment", st="pending", p=world.y)
    try:
        assert _refused(_merge, engine, world, world.x, world.y) == "pending_payment"
    finally:
        _su(superuser, world, charge, k=was.kind, st=was.status, p=world.y)
    claim = (
        "UPDATE {s}.claims SET submission_pending_at = :at, submitted_at = NULL"
        " WHERE patient_id = CAST(:p AS uuid)"
    )
    _su(superuser, world, claim, at=datetime.now(UTC), p=world.x)
    try:
        assert _refused(_merge, engine, world, world.x, world.y) == "claim_submitting"
    finally:
        _su(superuser, world, claim, at=None, p=world.x)
    assert _refused(_merge, engine, world, world.x, world.x) == "same_record"


def test_undo_closes_after_thirty_days_but_not_for_a_claim_sent_before(
    engine: Engine, superuser: Engine, world: World
) -> None:
    sent = (
        "UPDATE {s}.claims SET submission_pending_at = :at, submitted_at = :at"
        " WHERE patient_id = CAST(:p AS uuid)"
    )
    _su(superuser, world, sent, at=datetime(2026, 1, 2, tzinfo=UTC), p=world.y)
    merge_id = _merge(engine, world, world.x, world.y)
    late = datetime.now(UTC) + timedelta(days=30, seconds=1)
    assert _refused(_undo, engine, world, merge_id, late) == "undo_expired"
    assert _refused(_merge, engine, world, world.x, world.y) == "already_merged"
    _undo(engine, world, merge_id)
    _su(superuser, world, sent, at=None, p=world.y)


def test_a_later_merge_blocks_undo_of_the_earlier(
    engine: Engine, superuser: Engine, world: World
) -> None:
    with _session_as(engine, world.schema, world.a) as s:
        z = seed_patient_row(s, world.a)
        s.commit()
    first = _merge(engine, world, world.x, world.y)
    second = _merge(engine, world, world.x, z)
    assert _refused(_undo, engine, world, first) == "later_merge"
    _undo(engine, world, second)
    _undo(engine, world, first)


def test_a_row_written_onto_the_merged_record_during_the_merge_ends_on_the_survivor(
    engine: Engine, superuser: Engine, world: World
) -> None:
    from app.patients.merge_undo import move_stragglers

    merge_id = _merge(engine, world, world.x, world.y)
    # A write that waited on the merge's lock lands on the merged record after it commits.
    _su(superuser, world, "UPDATE {s}.tasks SET patient_id = CAST(:y AS uuid)"
        " WHERE patient_id = CAST(:x AS uuid)", x=world.x, y=world.y)  # fmt: skip
    assert "tasks.patient_id" in _on(superuser, world.schema, world.y)
    with _session_as(engine, world.schema, world.owner) as s:
        assert move_stragglers(s, merge_id) >= 1
        s.commit()
    assert _on(superuser, world.schema, world.y) == {}
    _undo(engine, world, merge_id)


def _one(superuser: Engine, world: World, sql: str, **params: Any) -> Any:
    with superuser.connect() as conn:
        return conn.execute(text(sql.replace("{s}", f'"{world.schema}"')), params).scalar_one()


def _copy(superuser: Engine, world: World, table: str, row_id: str, **changes: str) -> str:
    """A copy of one row of *table*, created now, with *changes*; returns its id."""
    new_id = str(uuid.uuid4())
    changes = {"id": new_id, "created_at": datetime.now(UTC).isoformat(), **changes}
    _su(superuser, world, f"INSERT INTO {{s}}.{table} SELECT (jsonb_populate_record("  # noqa: S608
        f"NULL::{{s}}.{table}, to_jsonb(t) || CAST(:c AS jsonb))).* FROM {{s}}.{table} t"
        " WHERE t.id::text = :i", c=json.dumps(changes), i=row_id)  # fmt: skip
    return new_id


def _of(superuser: Engine, world: World, table: str, patient_id: str) -> str:
    return _one(superuser, world, f"SELECT min(id::text) FROM {{s}}.{table}"  # noqa: S608
                " WHERE patient_id = CAST(:p AS uuid)", p=patient_id)  # fmt: skip


def _owner_of(superuser: Engine, world: World, table: str, row_id: str) -> str:
    return str(_one(superuser, world, f"SELECT patient_id FROM {{s}}.{table}"  # noqa: S608
                    " WHERE id::text = :i", i=row_id))  # fmt: skip


def _undo_result(engine: Engine, world: World, merge_id: str) -> UndoResult:
    from app.patients.merge_undo import undo_merge

    with _session_as(engine, world.schema, world.owner) as s:
        result = undo_merge(s, merge_id=merge_id, caller_id=world.owner)
        s.commit()
    return result


def test_a_reply_since_the_merge_goes_back_with_its_thread(
    engine: Engine, superuser: Engine, world: World
) -> None:
    thread = _of(superuser, world, "patient_message_threads", world.y)
    message = _one(superuser, world, "SELECT min(id::text) FROM {s}.patient_messages"
                   " WHERE thread_id = CAST(:t AS uuid)", t=thread)  # fmt: skip
    attachment = _of(superuser, world, "patient_message_attachments", world.y)
    document = _of(superuser, world, "patient_documents", world.y)
    merge_id = _merge(engine, world, world.x, world.y)
    # The client replies in the thread that came over, attaching a new document.
    reply = _copy(superuser, world, "patient_messages", message, patient_id=world.x)
    upload = _copy(superuser, world, "patient_documents", document, patient_id=world.x,
                   gcs_path=f"reply/{uuid.uuid4()}")  # fmt: skip
    _copy(superuser, world, "patient_message_attachments", attachment, patient_id=world.x,
          message_id=reply, document_id=upload)  # fmt: skip
    undone = _undo_result(engine, world, merge_id)
    assert undone.carried == {
        "patient_documents": 1,
        "patient_message_attachments": 1,
        "patient_messages": 1,
    }
    assert _owner_of(superuser, world, "patient_messages", reply) == world.y
    assert _owner_of(superuser, world, "patient_documents", upload) == world.y


def test_undo_refuses_a_row_added_since_that_belongs_to_both(
    engine: Engine, superuser: Engine, world: World
) -> None:
    thread = _of(superuser, world, "patient_message_threads", world.y)
    message = _one(superuser, world, "SELECT min(id::text) FROM {s}.patient_messages"
                   " WHERE thread_id = CAST(:t AS uuid)", t=thread)  # fmt: skip
    attachment = _of(superuser, world, "patient_message_attachments", world.y)
    survivors_own = _copy(superuser, world, "patient_documents",
                          _of(superuser, world, "patient_documents", world.x),
                          gcs_path=f"own/{uuid.uuid4()}")  # fmt: skip
    merge_id = _merge(engine, world, world.x, world.y)
    # A reply in the thread from Y attaches a document X always had.
    reply = _copy(superuser, world, "patient_messages", message, patient_id=world.x)
    tie = _copy(superuser, world, "patient_message_attachments", attachment,
                patient_id=world.x, message_id=reply, document_id=survivors_own)  # fmt: skip
    assert _refused(_undo, engine, world, merge_id) == "tied_since"
    _su(superuser, world, "DELETE FROM {s}.patient_message_attachments WHERE id::text = :i", i=tie)
    _undo(engine, world, merge_id)


def test_undo_keeps_a_field_edited_since_and_names_it(
    engine: Engine, superuser: Engine, world: World
) -> None:
    emails = "UPDATE {s}.patients SET email = :e WHERE id = CAST(:p AS uuid)"
    _su(superuser, world, emails, e="older@example.com", p=world.x)
    _su(superuser, world, emails, e="newer@example.com", p=world.y)
    merge_id = _merge(engine, world, world.x, world.y)
    assert _patient(superuser, world.schema, world.x)["email"] == "newer@example.com"
    _su(superuser, world, emails, e="edited@example.com", p=world.x)
    undone = _undo_result(engine, world, merge_id)
    assert "email" in undone.kept_edits
    assert _patient(superuser, world.schema, world.x)["email"] == "edited@example.com"


def _ledger_pk(superuser: Engine, world: World, merge_id: str, table: str, kind: str) -> str:
    return _one(superuser, world, "SELECT min(pk::text) FROM {s}.client_merge_moves"
                " WHERE merge_id = CAST(:m AS uuid) AND table_name = :t AND kind = :k",
                m=merge_id, t=table, k=kind)  # fmt: skip


def test_undo_leaves_a_row_updated_since_as_it_is(
    engine: Engine, superuser: Engine, world: World
) -> None:
    merge_id = _merge(engine, world, world.x, world.y)
    pk = _ledger_pk(superuser, world, merge_id, "group_memberships", "updated")
    left_at = datetime(2026, 12, 2, 9, tzinfo=UTC)
    _su(superuser, world, "UPDATE {s}.group_memberships t SET left_at = :at"
        " WHERE to_jsonb(t) @> CAST(:pk AS jsonb)", at=left_at, pk=pk)  # fmt: skip
    undone = _undo_result(engine, world, merge_id)
    assert undone.skipped.get("group_memberships") == 1
    assert _one(superuser, world, "SELECT left_at FROM {s}.group_memberships t"
                " WHERE to_jsonb(t) @> CAST(:pk AS jsonb)", pk=pk) == left_at  # fmt: skip
    _su(superuser, world, "UPDATE {s}.group_memberships t SET status = 'active', left_at = NULL"
        " WHERE to_jsonb(t) @> CAST(:pk AS jsonb)", pk=pk)  # fmt: skip


def test_undo_leaves_a_row_moved_on_since_where_it_went(
    engine: Engine, superuser: Engine, world: World
) -> None:
    with _session_as(engine, world.schema, world.a) as s:
        z = seed_patient_row(s, world.a)
        s.commit()
    merge_id = _merge(engine, world, world.x, world.y)
    pk = _ledger_pk(superuser, world, merge_id, "tasks", "moved")
    # Refiled under a third chart, by someone the undo's writer can see it as.
    _su(superuser, world, "UPDATE {s}.tasks t SET patient_id = CAST(:z AS uuid),"
        " user_id = CAST(:o AS uuid) WHERE to_jsonb(t) @> CAST(:pk AS jsonb)",
        z=z, o=world.owner, pk=pk)  # fmt: skip
    undone = _undo_result(engine, world, merge_id)
    assert undone.skipped.get("tasks") == 1
    assert _one(superuser, world, "SELECT patient_id::text FROM {s}.tasks t"
                " WHERE to_jsonb(t) @> CAST(:pk AS jsonb)", pk=pk) == z  # fmt: skip


def test_a_claim_going_out_closes_undo(engine: Engine, superuser: Engine, world: World) -> None:
    from app.repositories.postgres.claims import PostgresClaimRepository

    merge_id = _merge(engine, world, world.x, world.y)
    _su(superuser, world, "UPDATE {s}.claims SET state = 'validated', submission_pending_at = NULL,"
        " submitted_at = NULL WHERE patient_id = CAST(:x AS uuid)", x=world.x)  # fmt: skip
    with superuser.connect() as conn:
        claim_id = conn.execute(
            text(
                f'SELECT id::text FROM "{world.schema}".claims'  # noqa: S608
                " WHERE patient_id = CAST(:x AS uuid) LIMIT 1"
            ),
            {"x": world.x},
        ).scalar_one()
    # Sent by the survivor's clinician, who may not undo but does close it.
    with _session_as(engine, world.schema, world.a) as s:
        assert PostgresClaimRepository(s).mark_pending(claim_id, key="k1", at=datetime.now(UTC))
        s.commit()
    assert _refused(_undo, engine, world, merge_id) == "undo_closed"
    with superuser.connect() as conn:
        reason = conn.execute(
            text(
                f'SELECT undo_closed_reason FROM "{world.schema}".client_merges'  # noqa: S608
                " WHERE id = CAST(:m AS uuid)"
            ),
            {"m": merge_id},
        ).scalar_one()
    assert reason == "claim_submitted"


#: Two client-keyed tables a deployment might add, storing the client id as text.
_TEXT_TABLES = {
    "merge_text_move": "(id uuid PRIMARY KEY, client_ref varchar(36),"
    " created_at timestamptz NOT NULL DEFAULT now())",
    "merge_text_slot": "(id uuid PRIMARY KEY, client_ref varchar(36), slot text NOT NULL,"
    " UNIQUE (client_ref, slot))",
}


@pytest.fixture
def text_tables(engine: Engine, world: World, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The two tables, registered as text, under the move arm and nothing else."""
    from app.db.rls_inference.client_merge import move_arm_statements
    from app.patients import merge_registry
    from app.patients.merge_registry import MergeRule, move_arms, register_client_merge_table

    monkeypatch.setattr(merge_registry, "_REGISTRY", dict(merge_registry._REGISTRY))
    register_client_merge_table("merge_text_move", "client_ref", text_id=True)
    register_client_merge_table(
        "merge_text_slot", "client_ref", MergeRule.KEEP_ONE, key="slot", text_id=True
    )
    schema = f'"{world.schema}"'
    with engine.begin() as conn:
        for table, columns in _TEXT_TABLES.items():
            conn.execute(text(f"CREATE TABLE {schema}.{table} {columns}"))
            conn.execute(text(f"ALTER TABLE {schema}.{table} ENABLE ROW LEVEL SECURITY"))
            conn.execute(text(f"ALTER TABLE {schema}.{table} FORCE ROW LEVEL SECURITY"))
            for statement in move_arm_statements(
                world.schema, table, move_arms()[table], frozenset({"client_merges"})
            ):
                conn.execute(text(statement))
    yield
    with engine.begin() as conn:
        conn.execute(text(f"DROP TABLE {schema}.merge_text_move, {schema}.merge_text_slot"))


def _text_rows(superuser: Engine, world: World) -> dict[str, list[tuple[str, ...]]]:
    with superuser.connect() as conn:
        return {
            table: sorted(
                tuple(str(v) for v in row)
                for row in conn.execute(text(f'SELECT * FROM "{world.schema}".{table}'))  # noqa: S608
            )
            for table in _TEXT_TABLES
        }


@pytest.mark.usefixtures("text_tables")
def test_text_keyed_columns_move_keep_one_per_key_and_come_back(
    engine: Engine, superuser: Engine, world: World
) -> None:
    # A fresh pair: earlier tests leave X and Y merged with undo closed.
    pair = []
    for clinician, created in ((world.a, datetime(2024, 1, 1, tzinfo=UTC)), (world.b, None)):
        with _session_as(engine, world.schema, clinician) as s:
            pair.append(seed_patient_row(s, clinician))
            s.commit()
        if created:
            _su(superuser, world, "UPDATE {s}.patients SET created_at = :c"
                " WHERE id = CAST(:p AS uuid)", c=created, p=pair[-1])  # fmt: skip
    older, newer = pair

    def row(table: str, client: str, slot: str | None = None) -> str:
        row_id = str(uuid.uuid4())
        _su(superuser, world, f"INSERT INTO {{s}}.{table} (id, client_ref"  # noqa: S608
            f"{', slot' if slot else ''}) VALUES (:i, :c{', :slot' if slot else ''})",
            i=row_id, c=client, slot=slot)  # fmt: skip
        return row_id

    row("merge_text_move", older)
    moved = row("merge_text_move", newer)
    kept = row("merge_text_slot", older, "a")
    lost = row("merge_text_slot", newer, "a")
    only = row("merge_text_slot", newer, "b")
    before = _text_rows(superuser, world)

    from app.patients.merge_preview import preview_merge

    with _session_as(engine, world.schema, world.owner) as s:
        counts = preview_merge(
            s, caller_id=world.owner, first_id=older, second_id=newer, readable={older, newer}
        )["counts"]
        s.rollback()
    assert (counts.get("merge_text_move"), counts.get("merge_text_slot")) == (1, 2)

    merge_id = _merge(engine, world, older, newer)
    after = _text_rows(superuser, world)
    assert (moved, older) in [r[:2] for r in after["merge_text_move"]]
    assert {r[0]: r[1] for r in after["merge_text_slot"]} == {kept: older, only: older}
    assert lost not in {r[0] for r in after["merge_text_slot"]}
    added = row("merge_text_move", older)

    undone = _undo_result(engine, world, merge_id)
    assert undone.skipped == {}
    assert undone.added_since == {"merge_text_move": 1}
    final = _text_rows(superuser, world)
    assert [r[:2] for r in final["merge_text_move"] if r[0] == added] == [(added, older)]
    final["merge_text_move"] = [r for r in final["merge_text_move"] if r[0] != added]
    assert final == before
