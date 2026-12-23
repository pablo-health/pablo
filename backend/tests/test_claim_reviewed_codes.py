# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A claim built from a visit bills the codes its note's MDM review gives.

Runs ``POST /api/claims/from-session`` against the claim routes' in-memory
harness, with the visit's note in the notes repository.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from typing import Any

import pytest
from app.models import Note
from app.scheduling_engine.models.appointment_type import AppointmentType

from tests.test_claims_routes import (
    _APPOINTMENT_ID,
    _PATIENT_ID,
    _USER_ID,
    _build,
    harness,  # noqa: F401 — requested through the rig fixture below
)
from tests.test_mdm_review import builtins  # noqa: F401 — the note types' fixture

_SESSION_ID = "12121212-1212-4121-8121-121212121212"
_NOW = datetime(2026, 10, 8, tzinfo=UTC)
_MODERATE = {"mdm_problems": "moderate", "mdm_data": "limited", "mdm_risk": "moderate"}
_THERAPY = {"psychotherapy_time": "", "modality_interventions": "CBT for worry."}
_ADD_ON_FEE = 9000
_VISIT_FEE = 15000  # the harness's appointment type


pytestmark = pytest.mark.usefixtures("builtins")


@pytest.fixture
def rig(harness: dict[str, Any]) -> dict[str, Any]:  # noqa: F811 — the claim routes' harness
    return harness


def _visit_note(
    rig: dict[str, Any],
    *,
    inputs: dict[str, str] | None = None,
    minutes: int | None = None,
    note_type: str = "psychiatric_follow_up",
) -> None:
    """Link the rig's visit to a note, and price 90836 on an appointment type."""
    appointment = rig["appointments"].get(_APPOINTMENT_ID, _USER_ID)
    appointment.session_id = _SESSION_ID
    rig["appointments"].update(appointment)
    rig["appointment_types"].create(
        AppointmentType(
            id="13131313-1313-4131-8131-131313131313",
            user_id=_USER_ID,
            name="Therapy with a medical visit",
            cpt="90836",
            default_fee_cents=_ADD_ON_FEE,
        )
    )
    window = {"confirmed": {"minutes": minutes}} if minutes is not None else None
    rig["notes"].add(
        Note(
            id="14141414-1414-4141-8141-141414141414",
            patient_id=_PATIENT_ID,
            session_id=_SESSION_ID,
            note_type=note_type,
            created_at=_NOW,
            updated_at=_NOW,
            note_inputs=inputs,
            psychotherapy_window=window,
            content={"encounter": {"visit_details": "Follow-up."}, "psychotherapy": _THERAPY},
        ),
        _USER_ID,
    )


def _lines(claim: dict[str, Any]) -> list[tuple[str, int]]:
    return [(line["cpt"], line["charge_cents"]) for line in claim["lines"]]


def test_a_reviewed_follow_up_with_therapy_bills_the_em_code_and_the_add_on(
    rig: dict[str, Any],
) -> None:
    _visit_note(rig, inputs=_MODERATE, minutes=40)

    claim = _build(rig)

    assert _lines(claim) == [("99214", _VISIT_FEE), ("90836", _ADD_ON_FEE)]
    assert claim["total_charge_cents"] == _VISIT_FEE + _ADD_ON_FEE


def test_without_a_review_the_claim_bills_the_appointment_code(rig: dict[str, Any]) -> None:
    _visit_note(rig, inputs=None, minutes=40)

    assert _lines(_build(rig)) == [("90837", _VISIT_FEE)]


def test_under_sixteen_therapy_minutes_there_is_no_add_on(rig: dict[str, Any]) -> None:
    _visit_note(rig, inputs=_MODERATE, minutes=12)

    assert _lines(_build(rig)) == [("99214", _VISIT_FEE)]


def test_unconfirmed_therapy_minutes_give_no_add_on(rig: dict[str, Any]) -> None:
    _visit_note(rig, inputs=_MODERATE, minutes=None)

    assert _lines(_build(rig)) == [("99214", _VISIT_FEE)]


def test_a_new_patient_bills_the_new_patient_code(rig: dict[str, Any]) -> None:
    _visit_note(rig, inputs={**_MODERATE, "new_patient": "new"}, minutes=40)

    assert _lines(_build(rig))[0] == ("99204", _VISIT_FEE)


def test_an_add_on_named_in_the_request_wins(rig: dict[str, Any]) -> None:
    _visit_note(rig, inputs=_MODERATE, minutes=40)

    claim = _build(rig, add_on={"cpt": "90838", "charge_cents": 12000})

    assert _lines(claim) == [("99214", _VISIT_FEE), ("90838", 12000)]


def test_an_add_on_with_no_priced_type_is_billed_at_zero_and_stops_the_scrub(
    rig: dict[str, Any],
) -> None:
    _visit_note(rig, inputs=_MODERATE, minutes=55)

    claim = _build(rig)

    assert _lines(claim) == [("99214", _VISIT_FEE), ("90838", 0)]
    resp = rig["client"].post(f"/api/claims/{claim['id']}/validate")
    assert resp.status_code == 422
    fields = {f["field"] for f in resp.json()["error"]["details"]["findings"]}
    assert "lines[1].charge_cents" in fields


def test_a_note_type_without_the_review_leaves_the_claim_as_it_was(
    rig: dict[str, Any],
) -> None:
    _visit_note(rig, inputs=_MODERATE, minutes=40, note_type="soap")

    assert _lines(_build(rig)) == [("90837", _VISIT_FEE)]


def test_a_correction_keeps_billing_the_reviewed_codes(rig: dict[str, Any]) -> None:
    _visit_note(rig, inputs=_MODERATE, minutes=40)
    built = _build(rig)
    parent = rig["claims"].get(built["id"])
    rig["claims"].update(parent.model_copy(update={"state": "submitted"}))

    resp = rig["client"].post(f"/api/claims/{built['id']}/correct")

    assert resp.status_code == 201, resp.text
    assert _lines(resp.json()) == [("99214", _VISIT_FEE), ("90836", _ADD_ON_FEE)]


def _correct_after_minutes_change(rig: dict[str, Any], minutes: int) -> list[tuple[str, int]]:
    """Build at 40 minutes, submit, confirm ``minutes`` instead, then correct."""
    _visit_note(rig, inputs=_MODERATE, minutes=40)
    built = _build(rig)
    assert _lines(built) == [("99214", _VISIT_FEE), ("90836", _ADD_ON_FEE)]
    rig["claims"].update(rig["claims"].get(built["id"]).model_copy(update={"state": "submitted"}))
    note = rig["notes"].get_by_session_id(_SESSION_ID, _USER_ID)
    window = {"confirmed": {"minutes": minutes}}
    rig["notes"].update(dataclasses.replace(note, psychotherapy_window=window), _USER_ID)

    resp = rig["client"].post(f"/api/claims/{built['id']}/correct")

    assert resp.status_code == 201, resp.text
    return _lines(resp.json())


def test_a_correction_drops_the_add_on_the_review_no_longer_gives(rig: dict[str, Any]) -> None:
    assert _correct_after_minutes_change(rig, 12) == [("99214", _VISIT_FEE)]


def test_a_correction_bills_the_add_on_the_review_now_gives(rig: dict[str, Any]) -> None:
    rig["appointment_types"].create(
        AppointmentType(
            id="15151515-1515-4151-8151-151515151515",
            user_id=_USER_ID,
            name="Brief therapy with a medical visit",
            cpt="90833",
            default_fee_cents=6000,
        )
    )

    assert _correct_after_minutes_change(rig, 30) == [("99214", _VISIT_FEE), ("90833", 6000)]


def test_an_unpriced_type_billed_as_the_add_on_is_skipped_for_a_priced_one(
    rig: dict[str, Any],
) -> None:
    rig["appointment_types"].create(
        AppointmentType(
            id="16161616-1616-4161-8161-161616161616",
            user_id=_USER_ID,
            name="Therapy with a medical visit, unpriced",
            cpt="90836",
        )
    )
    _visit_note(rig, inputs=_MODERATE, minutes=40)

    assert _lines(_build(rig)) == [("99214", _VISIT_FEE), ("90836", _ADD_ON_FEE)]
