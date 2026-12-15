# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""``8bdceeb8d8d2``'s stamp: a block gains the first office as its place, and nothing else.

The rows and the RLS flags are proven on a real practice in
``tests_integration/database/test_location_backfill_migration.py``.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = Path(__file__).parents[1] / "alembic/versions/8bdceeb8d8d2_practice_locations.py"
_spec = importlib.util.spec_from_file_location("practice_locations_migration", _PATH)
assert _spec is not None
assert _spec.loader is not None
migration = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migration)

OFFICE = "7b1f8a52-1c3e-4b0f-9a59-6f7f3f0a1b2c"
HOURS = {"day_of_week": 3, "start": "09:00", "end": "12:00"}


def test_an_unplaced_block_becomes_the_first_office_with_video() -> None:
    stamped = migration.stamped_params(HOURS, OFFICE)
    assert stamped == {**HOURS, "place": "office", "location_id": OFFICE, "video_from_office": True}


def test_a_block_that_already_has_a_place_is_left_alone() -> None:
    for placed in (
        {**HOURS, "place": "video"},
        {**HOURS, "place": "office", "location_id": "x", "video_from_office": False},
    ):
        assert migration.stamped_params(placed, OFFICE) == placed


def test_the_hours_never_change_even_when_they_are_missing() -> None:
    assert migration.stamped_params({"day_of_week": 1}, OFFICE)["day_of_week"] == 1
    assert "start" not in migration.stamped_params({"day_of_week": 1}, OFFICE)
    assert migration.stamped_params(HOURS, OFFICE) is not HOURS
