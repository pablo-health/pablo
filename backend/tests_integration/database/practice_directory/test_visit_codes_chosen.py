# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The visit's own clinician answers its billing question or sets its codes by hand.

Every write runs through a clinician's own session under the row policies, as
the app role, which row security binds.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from app import db as app_db
from app.claims.visit_coding import VisitCoding
from sqlalchemy.orm import Session

from .helpers import _A, _B, _as, _Chart, _chart, _drop, _new_schema
from .test_visit_codes import _codes, _visit

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from sqlalchemy.engine import Engine

pytestmark = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL") or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)


@pytest.fixture
def schema(engine: Engine) -> Iterator[str]:
    name = _new_schema(engine, "visit_codes_chosen")
    yield name
    _drop(engine, name)


def _run(engine: Engine, schema: str, step: Callable[[VisitCoding], Any], user: str = _B) -> Any:
    conn = _as(engine, schema, user)
    session = Session(bind=conn)
    binding = app_db.publish_request_session(session)
    try:
        result = step(VisitCoding())
        session.commit()
        conn.commit()
        return result
    finally:
        app_db.restore_request_session(binding)
        session.close()
        conn.close()


def _signed(engine: Engine, schema: str, **kwargs: Any) -> dict[str, Any]:
    """B's visit, its note signed through the writer; ``kwargs`` shape the note."""
    patient = _chart(engine, schema, _B, _Chart("Ada", "Lovelace"))
    conn = _as(engine, schema, _B)
    try:
        visit = _visit(conn, patient, **kwargs)
        conn.commit()
    finally:
        conn.close()
    _run(engine, schema, lambda c: c.write_signed(visit["note_model"], datetime.now(UTC)))
    return visit


def _choose(
    engine: Engine, schema: str, visit: dict[str, Any], em: str, add_on: str | None, user: str = _B
) -> Any:
    def step(c: VisitCoding) -> Any:
        return c.write_chosen(visit["appointment"], em, add_on, datetime.now(UTC))

    return _run(engine, schema, step, user)


def _hand_edit(engine: Engine, schema: str, appointment: str, new: str, user: str = _B) -> Any:
    """The appointment update moving the service code from 99214 to ``new``."""

    def step(c: VisitCoding) -> Any:
        return c.write_hand_edit(appointment, "99214", {"service_code": new}, datetime.now(UTC))

    return _run(engine, schema, step, user)


@pytest.mark.parametrize(("add_on", "source"), [("90836", "note"), (None, "note")])
def test_answering_the_add_on_question(
    engine: Engine, schema: str, add_on: str | None, source: str
) -> None:
    visit = _signed(engine, schema, minutes=None)
    assert _codes(engine, schema, visit["appointment"])["billing_question"] == "add_on_undecided"

    chosen = _choose(engine, schema, visit, "99214", add_on)

    codes = _codes(engine, schema, visit["appointment"])
    assert chosen is not None
    assert (codes["service_code"], codes["add_on_code"], codes["codes_source"]) == (
        "99214",
        add_on,
        source,
    )
    assert (codes["billing_question"], codes["billing_question_codes"]) == (None, None)
    assert codes["note_add_on_code"] is None


def test_answering_the_add_on_question_moves_the_changed_time(engine: Engine, schema: str) -> None:
    visit = _signed(engine, schema, minutes=None)
    before = _codes(engine, schema, visit["appointment"])

    _choose(engine, schema, visit, "99214", "90836")

    assert (
        _codes(engine, schema, visit["appointment"])["codes_changed_at"]
        > before["codes_changed_at"]
    )


def test_another_em_code_on_the_add_on_question_is_the_clinicians(
    engine: Engine, schema: str
) -> None:
    visit = _signed(engine, schema, minutes=None)

    _choose(engine, schema, visit, "99213", "90836")

    assert _codes(engine, schema, visit["appointment"])["codes_source"] == "hand"


@pytest.mark.parametrize(
    ("em", "add_on", "source"),
    [
        ("99214", "90836", "note"),  # the decision-making choices' code
        ("99215", "90836", "note"),  # the code the note states
        ("99213", "90836", "hand"),  # neither
        ("99214", None, "hand"),  # the offered code without the note's add-on
    ],
)
def test_answering_the_code_question(
    engine: Engine, schema: str, em: str, add_on: str | None, source: str
) -> None:
    visit = _signed(engine, schema, edits="E/M code: 99215.")
    assert _codes(engine, schema, visit["appointment"])["billing_question"] == "code_undecided"

    _choose(engine, schema, visit, em, add_on)

    codes = _codes(engine, schema, visit["appointment"])
    assert (codes["service_code"], codes["add_on_code"], codes["codes_source"]) == (
        em,
        add_on,
        source,
    )
    assert codes["billing_question"] is None


def test_dropping_the_notes_add_on_is_the_clinicians(engine: Engine, schema: str) -> None:
    visit = _signed(engine, schema)
    assert _codes(engine, schema, visit["appointment"])["billing_question"] is None

    _choose(engine, schema, visit, "99214", None)

    assert _codes(engine, schema, visit["appointment"])["codes_source"] == "hand"


def test_saving_an_answered_question_again_keeps_it_the_notes(engine: Engine, schema: str) -> None:
    visit = _signed(engine, schema, minutes=None)
    _choose(engine, schema, visit, "99214", "90836")

    _choose(engine, schema, visit, "99214", "90836")

    assert _codes(engine, schema, visit["appointment"])["codes_source"] == "note"


def test_saving_a_hand_pair_again_keeps_it_the_clinicians(engine: Engine, schema: str) -> None:
    visit = _signed(engine, schema)
    _choose(engine, schema, visit, "99213", "90836")
    before = _codes(engine, schema, visit["appointment"])
    assert before["codes_source"] == "hand"

    _choose(engine, schema, visit, "99213", "90836")

    codes = _codes(engine, schema, visit["appointment"])
    assert codes["codes_source"] == "hand"
    assert codes["codes_changed_at"] == before["codes_changed_at"]


def test_a_code_the_note_did_not_give_is_the_clinicians_and_the_notes_stay(
    engine: Engine, schema: str
) -> None:
    visit = _signed(engine, schema)
    before = _codes(engine, schema, visit["appointment"])

    _choose(engine, schema, visit, "99213", None)

    codes = _codes(engine, schema, visit["appointment"])
    assert (codes["service_code"], codes["add_on_code"], codes["codes_source"]) == (
        "99213",
        None,
        "hand",
    )
    assert (codes["note_em_code"], codes["note_add_on_code"]) == ("99214", "90836")
    assert codes["codes_changed_at"] > before["codes_changed_at"]


def test_choosing_the_codes_already_there_leaves_the_changed_time(
    engine: Engine, schema: str
) -> None:
    visit = _signed(engine, schema)
    before = _codes(engine, schema, visit["appointment"])

    _choose(engine, schema, visit, "99214", "90836")

    codes = _codes(engine, schema, visit["appointment"])
    assert codes["codes_source"] == "note"
    assert codes["codes_changed_at"] == before["codes_changed_at"]


def test_a_reopened_visit_is_not_written(engine: Engine, schema: str) -> None:
    visit = _signed(engine, schema, minutes=None)
    _run(engine, schema, lambda c: c.write_unlocked(visit["note_model"]))
    before = _codes(engine, schema, visit["appointment"])

    assert _choose(engine, schema, visit, "99214", "90836") is None
    assert _codes(engine, schema, visit["appointment"]) == before


def test_another_clinicians_session_writes_nothing(engine: Engine, schema: str) -> None:
    visit = _signed(engine, schema, minutes=None)
    before = _codes(engine, schema, visit["appointment"])

    assert _choose(engine, schema, visit, "99213", None, user=_A) is None
    _hand_edit(engine, schema, visit["appointment"], "99213", user=_A)
    assert _codes(engine, schema, visit["appointment"]) == before


def test_a_hand_edit_of_the_service_code_marks_the_codes_the_clinicians(
    engine: Engine, schema: str
) -> None:
    visit = _signed(engine, schema)
    before = _codes(engine, schema, visit["appointment"])
    appointment = visit["appointment"]

    assert _hand_edit(engine, schema, appointment, "99214") == ()
    assert _codes(engine, schema, appointment) == before

    stamped = _hand_edit(engine, schema, appointment, "99213")
    codes = _codes(engine, schema, appointment)
    assert stamped == ("codes_changed_at", "codes_source")
    assert codes["codes_source"] == "hand"
    assert codes["codes_changed_at"] > before["codes_changed_at"]
    assert codes["service_code"] == "99214"  # the appointment update writes the code itself
    assert codes["add_on_code"] == "90836"


@pytest.mark.parametrize("new", ["90837", ""])
def test_a_hand_edit_to_a_code_that_is_not_em_drops_the_add_on(
    engine: Engine, schema: str, new: str
) -> None:
    visit = _signed(engine, schema)
    assert _codes(engine, schema, visit["appointment"])["add_on_code"] == "90836"

    stamped = _hand_edit(engine, schema, visit["appointment"], new)

    codes = _codes(engine, schema, visit["appointment"])
    assert stamped == ("add_on_code", "codes_changed_at", "codes_source")
    assert (codes["add_on_code"], codes["codes_source"]) == (None, "hand")
