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
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from app import db as app_db
from app.claims.visit_coding import CODED_FIELDS, VisitCoding
from app.db.migrate_tenants import _alembic_config_for, upgrade_tenant_schema
from app.models import Note
from app.notes import get_default_registry, register_builtin_note_types
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Connection, Engine

from .helpers import _A, _B, _ROLE, _as, _Chart, _chart, _drop, _new_schema

_CODER = "pablo_visit_coder"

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
_RECODING = "c6e368e9e5d8"
_RECODING_PARENT = "e3a7c41b9d62"
_MODERATE = {"mdm_problems": "moderate", "mdm_data": "limited", "mdm_risk": "moderate"}
_THERAPY = {"psychotherapy": {"modality_interventions": "CBT for worry."}}
_DAYS = itertools.count()
"""Each visit on its own day: B's sessions may not overlap."""
_CODES = (
    "service_code, add_on_code, codes_source, note_em_code, note_add_on_code, "
    "billing_question, billing_question_codes, codes_reopened, codes_changed_at"
)


_USER: Any = SimpleNamespace(id=_A)
_REQUEST: Any = None


@dataclasses.dataclass
class _Audit:
    """Records each appointment audit row ``VisitCoding`` writes."""

    rows: list[tuple[Any, str, dict[str, Any]]] = dataclasses.field(default_factory=list)

    def log_appointment_action(
        self, action: Any, user: Any, request: Any, appointment_id: str, **kwargs: Any
    ) -> None:
        self.rows.append((action, appointment_id, kwargs))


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

    def test_the_edits_not_the_draft_give_the_question_and_an_unlock_keeps_it(
        self, engine: Engine, schema: str
    ) -> None:
        visit = self._seed(engine, schema, edits="E/M code: 99215.")
        self._run(engine, schema, lambda c: c.write_signed(visit["note_model"], datetime.now(UTC)))
        question = ("code_undecided", ["99214", "99215"])

        def asked() -> tuple[Any, Any]:
            codes = _codes(engine, schema, visit["appointment"])
            return codes["billing_question"], codes["billing_question_codes"]

        assert asked() == question
        self._run(engine, schema, lambda c: c.write_unlocked(visit["note_model"]))
        assert asked() == question

    def test_the_visits_own_clinician_codes_it_without_a_live_grant(
        self, engine: Engine, schema: str
    ) -> None:
        """A restricted note's author may sign it after their grant on the client has ended."""
        visit = self._seed(engine, schema)
        note: Note = visit["note_model"]
        conn = _as(engine, schema, _B)
        try:
            expired = conn.execute(
                text(
                    "UPDATE patient_clinicians SET expires_at = now() - interval '1 day' "
                    "WHERE patient_id = CAST(:p AS uuid) AND user_id = :u"
                ),
                {"p": note.patient_id, "u": _B},
            ).rowcount
            conn.commit()
        finally:
            conn.close()
        assert expired == 1

        self._run(engine, schema, lambda c: c.write_signed(note, datetime.now(UTC)))
        assert _codes(engine, schema, visit["appointment"])["codes_source"] == "note"
        self._run(engine, schema, lambda c: c.write_unlocked(note))
        assert _codes(engine, schema, visit["appointment"])["codes_reopened"] is True

    def _grant(
        self,
        engine: Engine,
        schema: str,
        patient: str,
        role: str = "supervisor",
        starts: str | None = None,
        expires: str | None = None,
    ) -> None:
        """A's grant on ``patient``; ``starts`` and ``expires`` are offsets from now."""
        conn = _as(engine, schema, _A)  # the grant table's policy admits only the grantee's row
        try:
            conn.execute(
                text(
                    "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role, "
                    "starts_at, expires_at) VALUES (CAST(:p AS uuid), :a, :a, :r, "
                    "now() + CAST(:s AS interval), now() + CAST(:e AS interval))"
                ),
                {"p": patient, "a": _A, "r": role, "s": starts, "e": expires},
            )
            conn.commit()
        finally:
            conn.close()

    @pytest.mark.parametrize("role", ["supervisor", "co_treating", "covering"])
    def test_a_colleagues_signature_codes_the_visit_as_its_clinicians_would(
        self, engine: Engine, schema: str, role: str
    ) -> None:
        own, visit = self._seed(engine, schema), self._seed(engine, schema)
        self._grant(engine, schema, visit["note_model"].patient_id, role)
        audits = _Audit(), _Audit()

        self._run(engine, schema, lambda c: c.signed(own["note_model"], _USER, _REQUEST, audits[0]))
        self._run(
            engine, schema, lambda c: c.signed(visit["note_model"], _USER, _REQUEST, audits[1]), _A
        )

        def coded(v: dict[str, Any]) -> dict[str, Any]:
            codes = _codes(engine, schema, v["appointment"])
            changed_at = codes.pop("codes_changed_at")
            assert changed_at is not None
            return codes

        assert coded(visit) == coded(own)
        assert coded(visit)["codes_source"] == "note"
        assert [row[1] for row in audits[1].rows] == [visit["appointment"]]
        assert [(row[0], row[2]["changes"]) for row in audits[1].rows] == [
            (row[0], row[2]["changes"]) for row in audits[0].rows
        ]

    def test_a_colleagues_unlock_reopens_the_codes_and_their_signature_closes_them(
        self, engine: Engine, schema: str
    ) -> None:
        reviewed = self._seed(engine, schema)
        unreviewed = self._seed(engine, schema, note_type="soap", inputs=None)
        for visit in (reviewed, unreviewed):
            self._grant(engine, schema, visit["note_model"].patient_id)
            note: Note = visit["note_model"]
            self._run(engine, schema, lambda c, n=note: c.write_signed(n, datetime.now(UTC)))

            unlocked = self._run(engine, schema, lambda c, n=note: c.write_unlocked(n), _A)

            assert unlocked == (visit["appointment"], ("codes_reopened",))
            assert _codes(engine, schema, visit["appointment"])["codes_reopened"] is True
            self._run(engine, schema, lambda c, n=note: c.write_signed(n, datetime.now(UTC)), _A)
            assert _codes(engine, schema, visit["appointment"])["codes_reopened"] is False

    @pytest.mark.parametrize(
        "grant",
        [None, {"expires": "-1 day"}, {"starts": "1 day"}],
        ids=["no-grant", "expired", "not-yet-started"],
    )
    def test_a_colleague_without_a_live_grant_writes_nothing(
        self, engine: Engine, schema: str, grant: dict[str, str] | None
    ) -> None:
        """An admin or biller holding no grant on the client is this colleague too."""
        visit = self._seed(engine, schema)
        note: Note = visit["note_model"]
        if grant is not None:
            self._grant(engine, schema, note.patient_id, **grant)
        before = _codes(engine, schema, visit["appointment"])
        audit = _Audit()

        self._run(engine, schema, lambda c: c.signed(note, _USER, _REQUEST, audit), _A)
        self._run(engine, schema, lambda c: c.unlocked(note, _USER, _REQUEST, audit), _A)

        assert audit.rows == []
        assert _codes(engine, schema, visit["appointment"]) == before

    @pytest.mark.parametrize(
        ("user", "write"), [(None, "coded"), (_B, "anything")], ids=["unarmed", "no-such-write"]
    )
    def test_the_function_refuses_an_unarmed_caller_and_an_unknown_write(
        self, engine: Engine, schema: str, user: str | None, write: str
    ) -> None:
        visit = self._seed(engine, schema)
        conn = _as(engine, schema, user)
        try:
            with pytest.raises(DBAPIError, match="practice_code_visit"):
                conn.execute(
                    text(
                        "SELECT practice_code_visit(CAST(:s AS uuid), CAST(:p AS uuid), :w, "
                        "'99214', NULL, 'note', NULL, NULL, NULL, NULL, false, now())"
                    ),
                    {"s": visit["session"], "p": visit["note_model"].patient_id, "w": write},
                )
        finally:
            conn.close()
        assert _codes(engine, schema, visit["appointment"])["codes_source"] == "booking"

    def test_the_role_may_update_the_codes_and_no_other_column(
        self, engine: Engine, schema: str
    ) -> None:
        visit = self._seed(engine, schema)
        conn = _as(engine, schema, _B)
        try:
            updatable = {
                role: {
                    tuple(row)
                    for row in conn.execute(
                        text(
                            "SELECT table_name, column_name FROM "
                            "information_schema.column_privileges WHERE table_schema = :s "
                            "AND grantee = :r AND privilege_type <> 'SELECT'"
                        ),
                        {"s": schema, "r": role},
                    )
                }
                for role in (_CODER, _ROLE)
            }
            assert updatable == {
                _CODER: {("appointments", column) for column in CODED_FIELDS},
                # The directory role reads and never writes.
                _ROLE: set(),
            }
            conn.execute(text(f"SET ROLE {_CODER}"))
            # The control: the role writes a code on the armed clinician's own visit.
            changed = conn.execute(
                text("UPDATE appointments SET codes_reopened = true WHERE id = CAST(:a AS uuid)"),
                {"a": visit["appointment"]},
            ).rowcount
            assert changed == 1
            conn.rollback()
            for table, assignment in (
                ("appointments", "start_at = now()"),
                ("appointments", "user_id = NULL"),
                ("appointments", "session_id = NULL"),
                ("patients", "first_name = 'X'"),
                ("notes", "finalized_at = NULL"),
            ):
                # The control's rollback took the search path with it.
                denied = f"UPDATE {schema}.{table} SET {assignment}"  # noqa: S608 — constants
                conn.execute(text(f"SET ROLE {_CODER}"))
                with pytest.raises(ProgrammingError, match="permission denied"):
                    conn.execute(text(denied))
                conn.rollback()
            # Nor can a directory function write a code: its role has no UPDATE.
            conn.execute(text(f"SET ROLE {_ROLE}"))
            with pytest.raises(ProgrammingError, match="permission denied"):
                conn.execute(text(f"UPDATE {schema}.appointments SET codes_reopened = true"))  # noqa: S608 — constants
            conn.rollback()
        finally:
            conn.close()
        # Its write policy admits no client the armed clinician holds no grant on.
        conn = _as(engine, schema, _A)
        try:
            conn.execute(text(f"SET ROLE {_CODER}"))
            ungranted = conn.execute(
                text("UPDATE appointments SET codes_reopened = true WHERE id = CAST(:a AS uuid)"),
                {"a": visit["appointment"]},
            ).rowcount
            assert ungranted == 0
            conn.rollback()
        finally:
            conn.close()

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


def _walk_down(engine: Engine, schema: str, to: str = _PARENT) -> None:
    with engine.begin() as conn:
        conn.execute(text(f"SET search_path = {schema}, platform, public"))
        cfg = _alembic_config_for(schema)
        cfg.attributes["connection"] = conn
        cfg.attributes["version_table_schema"] = schema
        command.downgrade(cfg, to)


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


class TestTheRecoding:
    """What the writer missed while only the visit's clinician could code it."""

    def test_it_sits_on_its_parent(self) -> None:
        script = ScriptDirectory.from_config(_alembic_config_for("practice"))
        assert script.get_revision(_RECODING).down_revision == _RECODING_PARENT

    def test_it_codes_what_a_colleague_signed_and_reopens_what_one_unlocked_once(
        self, engine: Engine, schema: str
    ) -> None:
        _walk_down(engine, schema, _RECODING_PARENT)
        patient = _chart(engine, schema, _B, _Chart("Ada", "Lovelace"))
        conn = _as(engine, schema, _B)
        try:
            signed = _visit(conn, patient)  # a colleague signed it: still the booking's codes
            unlocked = _visit(conn, patient, signed=False)
            closed = _visit(conn, patient)
            claimed = _visit(conn, patient, claimed=True)
            draft = _visit(conn, patient, signed=False)  # never signed: still the booking's codes
            deleted = _visit(conn, patient, signed=False, deleted=True)
            # Coded by the clinician's signature; a colleague then unlocked ``unlocked``.
            conn.execute(
                text(
                    "UPDATE appointments SET service_code = '99214', codes_source = 'note' "
                    "WHERE id = ANY(CAST(:ids AS uuid[]))"
                ),
                {"ids": [unlocked["appointment"], closed["appointment"], deleted["appointment"]]},
            )
            conn.commit()
        finally:
            conn.close()

        assert upgrade_tenant_schema(engine, schema).status.value == "success"

        coded = _codes(engine, schema, signed["appointment"])
        assert (coded["service_code"], coded["add_on_code"], coded["codes_source"]) == (
            "99214",
            "90836",
            "note",
        )
        assert _codes(engine, schema, unlocked["appointment"])["codes_reopened"] is True
        assert _codes(engine, schema, closed["appointment"])["codes_reopened"] is False
        assert _codes(engine, schema, deleted["appointment"])["codes_reopened"] is False
        for booked in (claimed, draft):
            untouched = _codes(engine, schema, booked["appointment"])
            assert (untouched["service_code"], untouched["codes_source"]) == ("90837", "booking")
            assert untouched["codes_reopened"] is False

        before = {
            v["appointment"]: _codes(engine, schema, v["appointment"])
            for v in (signed, unlocked, closed, claimed, draft, deleted)
        }
        _stamp(engine, schema, _RECODING_PARENT)
        assert upgrade_tenant_schema(engine, schema).status.value == "success"
        assert before == {a: _codes(engine, schema, a) for a in before}

    def test_the_downgrade_takes_the_writer_away(self, engine: Engine, schema: str) -> None:
        _walk_down(engine, schema, _RECODING_PARENT)
        with engine.connect() as conn:
            function = conn.execute(
                text("SELECT to_regproc(:f)"), {"f": f"{schema}.practice_code_visit"}
            ).scalar()
            policies = conn.execute(
                text(
                    "SELECT policyname FROM pg_policies WHERE schemaname = :s "
                    "AND CAST(:r AS name) = ANY(roles)"
                ),
                {"s": schema, "r": _CODER},
            ).all()
            held = conn.execute(
                text(
                    "SELECT column_name FROM information_schema.column_privileges "
                    "WHERE table_schema = :s AND grantee = :r"
                ),
                {"s": schema, "r": _CODER},
            ).all()
            usage = conn.execute(
                text("SELECT has_schema_privilege(:r, :s, 'USAGE')"), {"s": schema, "r": _CODER}
            ).scalar()
        assert (function, policies, held, usage) == (None, [], [], False)
