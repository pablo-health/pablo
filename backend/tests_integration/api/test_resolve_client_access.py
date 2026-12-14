# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""``POST /api/ical-sync/resolve-client`` names a client in its body, with no path id.

The two-clinician practice of ``test_cross_clinician_path_body_mismatch``:
Avery sees Xavier, Blake sees Yolanda and not Xavier. Each has a calendar feed
event waiting on an identifier. Avery answers with Xavier and the event books;
Blake answering with Xavier, or with a made-up id, gets the same 404 and
writes nothing.

Run: ``make test-integration``.
"""

from __future__ import annotations

import base64
import os
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from tests_integration.api.test_cross_clinician_path_body_mismatch import (
    _AVERY,
    _BLAKE,
    _NOW,
    _arming_here_stays_here,  # noqa: F401 -- a fixture, used by name
    _footprint,
    _insert,
    _World,
    pytestmark,  # noqa: F401 -- read by pytest
    seed,  # noqa: F401 -- a fixture, used by name
    tenant_schema,  # noqa: F401 -- a fixture, used by name
    world,  # noqa: F401 -- a fixture, used by name
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from httpx import Response

_FEED = "sessions_health"


@pytest.fixture(autouse=True)
def _answer_key(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The key an answered title is remembered under; unset, every answer 500s."""
    from app.settings import get_settings

    monkeypatch.setenv("GOOGLE_CALENDAR_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _open_feed_event(w: _World, who: str, identifier: str, days: int) -> str:
    """An unanswered event in ``who``'s followed feed, titled by ``identifier``."""
    new = str(uuid.uuid4())
    start = _NOW + timedelta(days=days)
    _insert(
        w.engine,
        w.schema,
        who,
        "INSERT INTO external_calendar_events (id, user_id, source, source_event_id, "
        "start_at, end_at, title, answer) VALUES (CAST(:id AS uuid), CAST(:u AS uuid), "
        ":src, :uid, :start, :end, :title, 'open')",
        id=new,
        src=f"ical:{_FEED}",
        uid=f"uid-{new}",
        start=start,
        end=start + timedelta(minutes=50),
        title=identifier,
    )
    return new


def _resolve(w: _World, identifier: str, patient_id: str) -> Response:
    return w.client.post(
        "/api/ical-sync/resolve-client",
        json={"ehr_system": _FEED, "client_identifier": identifier, "patient_id": patient_id},
    )


def _event(w: _World, who: str, event_id: str) -> tuple[str, str | None, str | None]:
    with w.engine.begin() as conn:
        conn.execute(text(f"SET search_path = {w.schema}, platform, public"))
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": who})
        row = conn.execute(
            text(
                "SELECT answer, CAST(patient_id AS text), CAST(appointment_id AS text) "
                "FROM external_calendar_events WHERE id = CAST(:id AS uuid)"
            ),
            {"id": event_id},
        ).one()
    return row[0], row[1], row[2]


def test_own_client_resolves_and_books(world: _World) -> None:
    w = world
    identifier = f"SH{uuid.uuid4().hex[:6]}"
    event = _open_feed_event(w, _AVERY, identifier, days=40)

    w.as_avery()
    resp = _resolve(w, identifier, w.seed.avery.patient)

    assert resp.status_code == 200, resp.text
    answer, patient, appointment = _event(w, _AVERY, event)
    assert (answer, patient) == ("client", w.seed.avery.patient)
    assert appointment is not None


def test_cannot_name_a_client_the_caller_does_not_see(world: _World) -> None:
    w = world
    identifier = f"SH{uuid.uuid4().hex[:6]}"
    event = _open_feed_event(w, _BLAKE, identifier, days=41)
    markers = [w.seed.avery.patient, identifier, event]
    before = _footprint(w, markers)
    # Not vacuous: the footprint sees Blake's waiting event.
    assert any(event in row for _, row in before)

    w.as_blake()
    colleagues = _resolve(w, identifier, w.seed.avery.patient)
    made_up = _resolve(w, identifier, str(uuid.uuid4()))

    # No mapping, no appointment, and the event still waits for an answer.
    assert _footprint(w, markers) == before
    assert _event(w, _BLAKE, event) == ("open", None, None)
    # The same answer as for an id that exists nowhere, so it confirms nothing.
    assert colleagues.status_code == made_up.status_code == 404, (colleagues.text, made_up.text)
