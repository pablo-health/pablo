# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Each eligibility refresh module imports first in a fresh interpreter.

``app.db.models`` and ``app.db.eligibility_refresh_models`` import each other,
and the app and the test conftest both load ``models`` first, which hides a
cycle from every other test. A job entrypoint does not.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "module",
    [
        "app.claims.eligibility_refresh",
        "app.db.eligibility_refresh_models",
        "app.routes.eligibility_refresh",
    ],
)
def test_imports_cold(module: str) -> None:
    proc = subprocess.run(  # noqa: S603 — fixed argv: this interpreter and a literal, no shell
        [sys.executable, "-c", f"import {module}"],
        cwd=_BACKEND,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
