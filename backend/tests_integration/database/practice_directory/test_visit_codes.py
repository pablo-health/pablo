# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A visit's own billing codes: what signing writes, unlocking reopens, and the backfill.

The writer runs through the clinician's own session, under the row policies.
The revision is walked down to its parent with signed notes in place, then up.
"""

from __future__ import annotations

import dataclasses
import itertools
import json
import os
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from app import db as app_db
from app.claims.visit_coding import VisitCoding
from app.db.migrate_tenants import _alembic_config_for, upgrade_tenant_schema
from app.models import Note
from app.notes import get_default_registry, register_builtin_note_types
from sqlalchemy import text
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Connection, Engine

from .helpers import _A, _B, _as, _Chart, _chart, _drop, _new_schema

_DB_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _DB_URL or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason=(
        "PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres "
        "or run via make test-integration."
    ),
)

register_builtin_note_types(get_default_registry())

_UNDER_TEST = "f68be61ba242"
_PARENT = "5ee4889a9239"
_MODERATE = {"mdm_problems": "moderate", "mdm_data": "limited", "mdm_risk": "moderate"}
_THERAPY = {"psychotherapy": {"modality_interventions": "CBT for worry."}}
_DAYS = itertools.count()
"""Each visit on its own day: B's sessions may not overlap."""
_CODES = (
    "service_code, add_on_code, codes_source, note_em_code, note_add_on_code, "
    "billing_question, billing_question_codes, codes_reopened, codes_changed_at"
)


@pytest.fixture
def schema(engine: Engine) -> Iterator[str]:
    name = _new_schema(engine, "visit_codes")
    yield name
    _drop(engine, name)


def _visit(
    conn: Connection,
    patient: str,
    *,
    inputs: dict[str, str] | None = _MODERATE,
    minutes: int | None = 40,
    note_type: str = "psychiatric_follow_up",
    claimed: bool = False,
    signed: bool = True,
    deleted: bool = False,
    edits: str | None = None,
) -> dict[str, Any]:
    """B's signed note on a session, and the visit holding it booked as 90837.

    ``edits`` is visit details the clinician wrote over the draft's.
    """
    ids = {k: str(uuid.uuid4()) for k in ("session", "note", "appointment")}
    window = {"confirmed": {"minutes": minutes}} if minutes is not None else None
    content = {"encounter": {"visit_details": "Follow-up."}, **_THERAPY}
    edited = {"encounter": {"visit_details": edits}, **_THERAPY} if edits is not None else None
    conn.execute(
        text(
            "INSERT INTO therapy_sessions (id, user_id, patient_id, session_date, session_number, "
            "status, transcript, created_at) VALUES (CAST(:s AS uuid), :u, CAST(:p AS uuid), "
            "now(), 1, 'finalized', '{}'::jsonb, now())"
        ),
        {"s": ids["session"], "u": _B, "p": patient},
    )
    conn.execute(
        text(
            "INSERT INTO notes (id, patient_id, session_id, note_type, note_inputs, content, "
            "content_edited, psychotherapy_window, finalized_at, deleted_at, created_at, "
            "updated_at) VALUES (CAST(:n AS uuid), CAST(:p AS uuid), CAST(:s AS uuid), :t, "
            "CAST(:i AS jsonb), CAST(:c AS jsonb), CAST(:e AS jsonb), CAST(:w AS jsonb), "
            "CASE WHEN :signed THEN now() END, CASE WHEN :deleted THEN now() END, now(), now())"
        ),
        {
            "n": ids["note"],
            "p": patient,
            "s": ids["session"],
            "t": note_type,
            "i": _json(inputs),
            "c": _json(content),
            "e": _json(edited),
            "w": _json(window),
            "signed": signed,
            "deleted": deleted,
        },
    )
    _appointment(conn, patient, ids["session"], ids["appointment"])
    if claimed:
        _claim(conn, patient, ids["appointment"])
    note = Note(
        id=ids["note"],
        patient_id=patient,
        session_id=ids["session"],
        note_type=note_type,
        note_inputs=inputs,
        content=content,
        content_edited=edited,
        psychotherapy_window=window,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    return {**ids, "note_model": note}


def _appointment(conn: Connection, patient: str, session: str, appointment: str) -> None:
    """B's visit with ``patient`` on ``session``, booked as 90837."""
    conn.execute(
        text(
            "INSERT INTO appointments (id, user_id, patient_id, title, start_at, end_at, "
            "duration_minutes, status, session_type, is_exception, reminder_24h_sent, "
            "reminder_1h_sent, created_at, updated_at, service_code, session_id) VALUES "
            "(CAST(:a AS uuid), :u, CAST(:p AS uuid), 'Session', "
            "now() + make_interval(days => :d), now() + make_interval(days => :d, mins => 50), "
            "50, 'completed', 'individual', false, false, false, now(), now(), '90837', "
            "CAST(:s AS uuid))"
        ),
        {"a": appointment, "u": _B, "p": patient, "s": session, "d": next(_DAYS)},
    )


def _json(value: object) -> str | None:
    return json.dumps(value) if value is not None else None


def _claim(conn: Connection, patient: str, appointment: str) -> None:
    payer, coverage, claim = (str(uuid.uuid4()) for _ in range(3))
    conn.execute(
        text(
            "INSERT INTO payers (id, name, payer_id, created_at, updated_at) "
            "VALUES (CAST(:p AS uuid), 'Acme Health', :code, now(), now())"
        ),
        {"p": payer, "code": payer[:8]},
    )
    conn.execute(
        text(
            "INSERT INTO patient_coverage (id, patient_id, payer_id, member_id, active, "
            "created_at, updated_at) VALUES (CAST(:c AS uuid), CAST(:pid AS uuid), "
            "CAST(:p AS uuid), 'M-1', true, now(), now())"
        ),
        {"c": coverage, "pid": patient, "p": payer},
    )
    conn.execute(
        text(
            "INSERT INTO claims (id, control_number, patient_id, coverage_id, payer_id, state, "
            "total_charge_cents, diagnosis_codes, billing_snapshot, subscriber_snapshot, "
            "created_at, updated_at) VALUES (CAST(:id AS uuid), :cn, CAST(:p AS uuid), "
            "CAST(:c AS uuid), CAST(:payer AS uuid), 'draft', 15000, '[]', '{}', '{}', now(), "
            "now())"
        ),
        {"id": claim, "cn": claim[:17], "p": patient, "c": coverage, "payer": payer},
    )
    conn.execute(
        text(
            "INSERT INTO claim_lines (id, claim_id, patient_id, line_number, line_control_number, "
            "service_date, cpt, modifiers, charge_cents, dx_pointers, created_at, appointment_id) "
            "VALUES (gen_random_uuid(), CAST(:c AS uuid), CAST(:p AS uuid), 1, 'L1', "
            "current_date, '90837', '[]', 15000, '[1]', now(), CAST(:a AS uuid))"
        ),
        {"c": claim, "p": patient, "a": appointment},
    )


def _codes(engine: Engine, schema: str, appointment: str) -> dict[str, Any]:
    conn = _as(engine, schema, _B)
    try:
        return dict(
            conn.execute(
                text(f"SELECT {_CODES} FROM appointments WHERE id = CAST(:a AS uuid)"),  # noqa: S608
                {"a": appointment},
            )
            .mappings()
            .one()
        )
    finally:
        conn.close()


class TestTheWriter:
    def _run(self, engine: Engine, schema: str, step: Any, user: str = _B) -> Any:
        conn = _as(engine, schema, user)
        session = Session(bind=conn)
        binding = app_db.publish_request_session(session)
        try:
            result = step(VisitCoding())
            session.commit()
            conn.commit()  # the session joined the connection's transaction
            return result
        finally:
            app_db.restore_request_session(binding)
            session.close()
            conn.close()

    def _seed(self, engine: Engine, schema: str, **kwargs: Any) -> dict[str, Any]:
        patient = _chart(engine, schema, _B, _Chart("Ada", "Lovelace"))
        conn = _as(engine, schema, _B)
        try:
            visit = _visit(conn, patient, **kwargs)
            conn.commit()
        finally:
            conn.close()
        return visit

    def test_signing_writes_the_codes_unlock_reopens_and_re_signing_rewrites(
        self, engine: Engine, schema: str
    ) -> None:
        visit = self._seed(engine, schema)
        note: Note = visit["note_model"]

        written = self._run(engine, schema, lambda c: c.write_signed(note, datetime.now(UTC)))

        assert written is not None
        assert written[0] == visit["appointment"]
        first = _codes(engine, schema, visit["appointment"])
        assert {k: v for k, v in first.items() if k != "codes_changed_at"} == {
            "service_code": "99214",
            "add_on_code": "90836",
            "codes_source": "note",
            "note_em_code": "99214",
            "note_add_on_code": "90836",
            "billing_question": None,
            "billing_question_codes": None,
            "codes_reopened": False,
        }
        assert first["codes_changed_at"] is not None

        self._run(engine, schema, lambda c: c.write_unlocked(note))
        assert _codes(engine, schema, visit["appointment"])["codes_reopened"] is True

        same = self._run(engine, schema, lambda c: c.write_signed(note, datetime.now(UTC)))
        assert same is not None
        again = _codes(engine, schema, visit["appointment"])
        assert again["codes_reopened"] is False
        assert again["codes_changed_at"] == first["codes_changed_at"]

        unconfirmed = dataclasses.replace(note, psychotherapy_window=None)
        self._run(engine, schema, lambda c: c.write_unlocked(note))
        self._run(engine, schema, lambda c: c.write_signed(unconfirmed, datetime.now(UTC)))
        changed = _codes(engine, schema, visit["appointment"])
        assert (changed["add_on_code"], changed["billing_question"]) == (None, "add_on_undecided")
        assert changed["codes_reopened"] is False
        assert changed["codes_changed_at"] > first["codes_changed_at"]

    def test_a_note_without_a_review_writes_no_codes_but_ends_a_reopening(
        self, engine: Engine, schema: str
    ) -> None:
        visit = self._seed(engine, schema, note_type="soap", inputs=None)
        note: Note = visit["note_model"]

        def sign(c: VisitCoding) -> Any:
            return c.write_signed(note, datetime.now(UTC))

        assert self._run(engine, schema, sign) is None
        self._run(engine, schema, lambda c: c.write_unlocked(note))
        assert self._run(engine, schema, sign) is not None

        codes = _codes(engine, schema, visit["appointment"])
        assert (codes["service_code"], codes["codes_source"]) == ("90837", "booking")
        assert codes["codes_reopened"] is False

    def test_re_signing_once_the_review_is_incomplete_keeps_the_codes_reopened(
        self, engine: Engine, schema: str
    ) -> None:
        visit = self._seed(engine, schema)
        note: Note = visit["note_model"]
        self._run(engine, schema, lambda c: c.write_signed(note, datetime.now(UTC)))
        self._run(engine, schema, lambda c: c.write_unlocked(note))
        cleared = dataclasses.replace(
            note, note_inputs={k: v for k, v in _MODERATE.items() if k != "mdm_risk"}
        )

        assert (
            self._run(engine, schema, lambda c: c.write_signed(cleared, datetime.now(UTC))) is None
        )

        codes = _codes(engine, schema, visit["appointment"])
        assert (codes["service_code"], codes["add_on_code"], codes["codes_source"]) == (
            "99214",
            "90836",
            "note",
        )
        assert codes["codes_reopened"] is True

    def test_the_edits_not_the_draft_give_the_question(self, engine: Engine, schema: str) -> None:
        visit = self._seed(engine, schema, edits="E/M code: 99215.")
        self._run(engine, schema, lambda c: c.write_signed(visit["note_model"], datetime.now(UTC)))
        codes = _codes(engine, schema, visit["appointment"])
        assert (codes["billing_question"], codes["billing_question_codes"]) == (
            "code_undecided",
            ["99214", "99215"],
        )

    @pytest.mark.xfail(
        strict=True,
        reason="the write runs under the signer's row policies, which admit only the visit's "
        "own clinician; how a colleague's signature reaches the visit is still open",
    )
    def test_a_supervisors_signature_codes_the_visit(self, engine: Engine, schema: str) -> None:
        visit = self._seed(engine, schema)
        conn = _as(engine, schema, _A)  # the grant table's policy admits only the grantee's row
        try:
            conn.execute(
                text(
                    "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role) "
                    "VALUES (CAST(:p AS uuid), :a, :a, 'supervisor')"
                ),
                {"p": visit["note_model"].patient_id, "a": _A},
            )
            conn.commit()
        finally:
            conn.close()

        self._run(
            engine, schema, lambda c: c.write_signed(visit["note_model"], datetime.now(UTC)), _A
        )

        assert _codes(engine, schema, visit["appointment"])["codes_source"] == "note"

    def test_another_clients_visit_on_the_session_is_untouched(
        self, engine: Engine, schema: str
    ) -> None:
        visit = self._seed(engine, schema)
        other = dataclasses.replace(visit["note_model"], patient_id=str(uuid.uuid4()))

        assert self._run(engine, schema, lambda c: c.write_signed(other, datetime.now(UTC))) is None
        assert _codes(engine, schema, visit["appointment"])["codes_source"] == "booking"

    def test_the_claim_source_returns_the_codes(self, engine: Engine, schema: str) -> None:
        visit = self._seed(engine, schema)
        self._run(engine, schema, lambda c: c.write_signed(visit["note_model"], datetime.now(UTC)))
        conn = _as(engine, schema, _B)
        try:
            row = (
                conn.execute(
                    text("SELECT * FROM practice_claim_source(CAST(:a AS uuid))"),
                    {"a": visit["appointment"]},
                )
                .mappings()
                .one()
            )
        finally:
            conn.close()
        assert (row["service_code"], row["add_on_code"], row["codes_source"]) == (
            "99214",
            "90836",
            "note",
        )


def _walk_down(engine: Engine, schema: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {schema}, platform, public"))
        cfg = _alembic_config_for(schema)
        cfg.attributes["connection"] = conn
        cfg.attributes["version_table_schema"] = schema
        command.downgrade(cfg, _PARENT)


def _stamp(engine: Engine, schema: str, revision: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(f"UPDATE {schema}.alembic_version SET version_num = :r"),  # noqa: S608
            {"r": revision},
        )


class TestTheBackfill:
    def test_it_sits_on_its_parent(self) -> None:
        script = ScriptDirectory.from_config(_alembic_config_for("practice"))
        assert script.get_revision(_UNDER_TEST).down_revision == _PARENT

    def test_it_codes_signed_unclaimed_visits_once(self, engine: Engine, schema: str) -> None:
        _walk_down(engine, schema)
        patient = _chart(engine, schema, _B, _Chart("Ada", "Lovelace"))
        conn = _as(engine, schema, _B)
        try:
            reviewed = _visit(conn, patient)
            undecided = _visit(conn, patient, minutes=None)
            claimed = _visit(conn, patient, claimed=True)
            therapy = _visit(conn, patient, note_type="soap", inputs=None)
            unlocked = _visit(conn, patient, signed=False)
            deleted = _visit(conn, patient, deleted=True)
            stated = _visit(conn, patient, edits="E/M code: 99215.")
            conn.commit()
        finally:
            conn.close()
        colleague_client = _chart(engine, schema, _B, _Chart("Grace", "Hopper"))
        shared = {"appointment": str(uuid.uuid4())}
        conn = _as(engine, schema, _B)
        try:  # another client's visit on the reviewed note's session
            _appointment(conn, colleague_client, reviewed["session"], shared["appointment"])
            conn.commit()
        finally:
            conn.close()

        assert upgrade_tenant_schema(engine, schema).status.value == "success"

        coded = _codes(engine, schema, reviewed["appointment"])
        assert (coded["service_code"], coded["add_on_code"], coded["codes_source"]) == (
            "99214",
            "90836",
            "note",
        )
        assert _codes(engine, schema, undecided["appointment"])["billing_question"] == (
            "add_on_undecided"
        )
        assert _codes(engine, schema, stated["appointment"])["billing_question_codes"] == [
            "99214",
            "99215",
        ]
        for untouched in (claimed, therapy, unlocked, deleted, shared):
            codes = _codes(engine, schema, untouched["appointment"])
            assert (codes["service_code"], codes["codes_source"]) == ("90837", "booking")

        conn = _as(engine, schema, _B)
        try:  # coded by hand since: a re-run must leave it as it is
            conn.execute(
                text(
                    "UPDATE appointments SET service_code = '99213', codes_source = 'hand' "
                    "WHERE id = CAST(:a AS uuid)"
                ),
                {"a": undecided["appointment"]},
            )
            conn.commit()
        finally:
            conn.close()
        before = {
            v["appointment"]: _codes(engine, schema, v["appointment"])
            for v in (reviewed, undecided, claimed, therapy, unlocked, deleted, stated, shared)
        }
        _stamp(engine, schema, _PARENT)
        assert upgrade_tenant_schema(engine, schema).status.value == "success"
        assert before == {a: _codes(engine, schema, a) for a in before}

    def test_the_downgrade_takes_the_columns_away(self, engine: Engine, schema: str) -> None:
        _walk_down(engine, schema)
        with engine.connect() as conn:
            columns = {
                row[0]
                for row in conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = :s AND table_name = 'appointments'"
                    ),
                    {"s": schema},
                )
            }
        assert not columns & {"add_on_code", "codes_source", "codes_reopened"}
