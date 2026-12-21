# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The bundled ICD-10-CM catalog: what it holds, what it validates, how it is built."""

from __future__ import annotations

import gzip
import hashlib
from pathlib import Path

import pytest
from app.diagnostics.catalog import BUNDLED_CATALOG, _read_rows, known_icd10_codes
from app.models.scheduling import UpdateAppointmentRequest
from pydantic import ValidationError
from scripts.regen_icd10_catalog import parse_order_file, render_tsv

# Lines copied verbatim from the CMS FY2026 order file the snapshot is built from.
ORDER_EXCERPT = Path(__file__).parent / "fixtures" / "icd10cm_order_2026_excerpt.txt"

# SHA-256 of the F01-F99 and Z55-Z65 rows as the catalog shipped them before it
# held the whole release: those rows, and so what the diagnostic engine offers, stay put.
_BEHAVIORAL_ROWS_SHA256 = "90508d262541921570188e8f0d420d04e0635263bdd6a890a67d4c34c8ba1ace"


def _behavioral(code: str) -> bool:
    return code.startswith("F") or (code[0] == "Z" and "55" <= code[1:3] <= "65")


def test_the_catalog_holds_the_whole_release() -> None:
    known = known_icd10_codes()
    assert len(known) == 98186
    assert {"F41.1", "Z63.0", "L60.0", "M79.671", "M79.67"} <= known
    assert "XYZ.9" not in known
    assert "L60.9X" not in known


def test_the_behavioral_health_rows_are_unchanged() -> None:
    with gzip.open(BUNDLED_CATALOG, "rt", encoding="utf-8") as f:
        lines = [
            line
            for line in f
            if not line.startswith(("#", "code\t")) and _behavioral(line.split("\t")[0])
        ]
    assert len(lines) == 1257
    assert hashlib.sha256("".join(lines).encode()).hexdigest() == _BEHAVIORAL_ROWS_SHA256


@pytest.mark.parametrize("codes", [["L60.0"], ["M79.671", "F41.1"], ["F41.1"]])
def test_a_visit_takes_any_code_in_the_release(codes: list[str]) -> None:
    assert UpdateAppointmentRequest(diagnosis_codes=codes).diagnosis_codes == codes


@pytest.mark.parametrize("code", ["XYZ.9", "L60.9X", "F41.10"])
def test_a_visit_refuses_a_code_not_in_the_release(code: str) -> None:
    with pytest.raises(ValidationError, match="Unknown ICD-10 diagnosis code"):
        UpdateAppointmentRequest(diagnosis_codes=["F41.1", code])


def test_the_order_file_becomes_catalog_rows() -> None:
    rows = parse_order_file(ORDER_EXCERPT.read_text(encoding="latin-1").splitlines())
    assert rows == [
        ("F41", "0", "Other anxiety disorders", "Other anxiety disorders"),
        ("F41.1", "1", "Other anxiety disorders", "Generalized anxiety disorder"),
        ("L60", "0", "Nail disorders", "Nail disorders"),
        ("L60.0", "1", "Nail disorders", "Ingrowing nail"),
        (
            "M79",
            "0",
            "Other and unspecified soft tissue disorders, not elsewhere classified",
            "Other and unspecified soft tissue disorders, not elsewhere classified",
        ),
        (
            "M79.67",
            "0",
            "Other and unspecified soft tissue disorders, not elsewhere classified",
            "Pain in foot and toes",
        ),
        (
            "M79.671",
            "1",
            "Other and unspecified soft tissue disorders, not elsewhere classified",
            "Pain in right foot",
        ),
    ]


@pytest.mark.parametrize("name", ["catalog.tsv", "catalog.tsv.gz"])
def test_the_loader_reads_what_the_generator_writes(tmp_path: Path, name: str) -> None:
    rows = parse_order_file(ORDER_EXCERPT.read_text(encoding="latin-1").splitlines())
    text = render_tsv(rows)
    path = tmp_path / name
    if name.endswith(".gz"):
        path.write_bytes(gzip.compress(text.encode()))
    else:
        path.write_text(text, encoding="utf-8")
    read = list(_read_rows(path))
    assert [(r["code"], r["billable"], r["category"], r["description"]) for r in read] == rows
