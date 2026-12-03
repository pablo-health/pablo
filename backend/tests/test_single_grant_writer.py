# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""``patient_clinicians`` has one writer; a second one appearing fails here."""

from __future__ import annotations

import re
from pathlib import Path

_APP = Path(__file__).resolve().parents[1] / "app"
_WRITER = _APP / "repositories" / "postgres" / "patient_clinicians.py"
_INSERTS = re.compile(
    r"insert\(\s*PatientClinicianRow"
    r"|(?<!class )PatientClinicianRow\("
    r"|INSERT\s+INTO\s+patient_clinicians",
    re.IGNORECASE,
)


def test_only_the_grant_writer_inserts_patient_clinicians() -> None:
    writers = sorted(
        str(path.relative_to(_APP))
        for path in _APP.rglob("*.py")
        if _INSERTS.search(path.read_text())
    )
    assert writers == [str(_WRITER.relative_to(_APP))]
