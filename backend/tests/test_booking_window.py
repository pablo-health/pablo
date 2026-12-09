# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The booking window: the stricter of the appointment type's and the practice's."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.scheduling_engine.models.appointment_type import AppointmentType
from app.scheduling_engine.services.booking_window import booking_window
from app.settings import get_settings

NOW = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)
PRACTICE = {"min_notice_hours": 24, "max_horizon_days": 60}


def _type(**fields: Any) -> AppointmentType:
    return AppointmentType(**{"id": "t", "user_id": "u", "name": "Check-in", **fields})


def _window(appointment_type: AppointmentType | None, *, follow: bool = False) -> Any:
    return booking_window(PRACTICE, appointment_type, now=NOW, seeded_follow_practice=follow)


@pytest.mark.parametrize(("type_notice", "expected"), [(48, 48), (0, 24), (None, 24), (24, 24)])
def test_the_stricter_notice_wins(type_notice: int | None, expected: int) -> None:
    window = _window(_type(min_notice_hours=type_notice))
    assert window.notice_hours == expected
    assert window.earliest == NOW + timedelta(hours=expected)


@pytest.mark.parametrize(("type_horizon", "expected"), [(10, 10), (90, 60), (60, 60)])
def test_the_shorter_horizon_wins(type_horizon: int, expected: int) -> None:
    window = _window(_type(horizon=type_horizon))
    assert window.horizon_days == expected
    assert window.latest == NOW + timedelta(days=expected)


def test_a_business_horizon_counts_as_calendar_days() -> None:
    assert _window(_type(horizon=7, horizon_unit="business")).horizon_days == 7


def test_no_type_is_the_practice_window_alone() -> None:
    window = _window(None)
    assert (window.earliest, window.latest) == (NOW + timedelta(hours=24), NOW + timedelta(days=60))


def test_refusal_names_the_side_and_the_edges_are_inside() -> None:
    window = _window(_type(horizon=10))
    assert window.refusal(window.earliest - timedelta(seconds=1)) == "too_soon"
    assert window.refusal(window.latest + timedelta(seconds=1)) == "too_far"
    assert window.admits(window.earliest)
    assert window.admits(window.latest)


@pytest.mark.parametrize(("follow", "expected"), [(True, 60), (False, 10)])
def test_a_seeded_session_follows_the_practice_only_when_switched_on(
    follow: bool, expected: int
) -> None:
    seeded = _type(name="Session", horizon=10, horizon_unit="days")
    assert _window(seeded, follow=follow).horizon_days == expected


@pytest.mark.parametrize("follow", [True, False])
def test_a_session_the_clinician_edited_keeps_its_horizon(follow: bool) -> None:
    edited = _type(name="Session", horizon=14, horizon_unit="days")
    assert _window(edited, follow=follow).horizon_days == 14


def test_a_seeded_value_under_another_name_is_the_clinicians_choice() -> None:
    assert _window(_type(name="Check-in", horizon=10), follow=True).horizon_days == 10


def test_the_switch_is_off_by_default_and_read_when_not_passed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seeded = _type(name="Intake", horizon=21, horizon_unit="days")
    assert get_settings().booking_type_horizon_seeded_follows_practice is False
    assert booking_window(PRACTICE, seeded, now=NOW).horizon_days == 21
    monkeypatch.setattr(get_settings(), "booking_type_horizon_seeded_follows_practice", True)
    assert booking_window(PRACTICE, seeded, now=NOW).horizon_days == 60
