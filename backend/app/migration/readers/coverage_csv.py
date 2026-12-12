# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Read the insurance-on-file CSV template into typed rows.

Pure: bytes in, rows and per-row problems out. A problem names the column to
fix and never repeats the value, so it is safe to show and to return.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import TYPE_CHECKING, cast, get_args

from ...models.coverage import SubscriberRelationship

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

FIRST_NAME = "First Name"
LAST_NAME = "Last Name"
DATE_OF_BIRTH = "Date of Birth"
PAYER_NAME = "Payer Name"
PAYER_ID = "Payer ID"
MEMBER_ID = "Member ID"
GROUP_NUMBER = "Group Number"
PLAN_NAME = "Plan Name"
RELATIONSHIP = "Relationship"
SUBSCRIBER_FIRST_NAME = "Subscriber First Name"
SUBSCRIBER_LAST_NAME = "Subscriber Last Name"
SUBSCRIBER_DATE_OF_BIRTH = "Subscriber Date of Birth"

COLUMNS = (
    FIRST_NAME,
    LAST_NAME,
    DATE_OF_BIRTH,
    PAYER_NAME,
    PAYER_ID,
    MEMBER_ID,
    GROUP_NUMBER,
    PLAN_NAME,
    RELATIONSHIP,
    SUBSCRIBER_FIRST_NAME,
    SUBSCRIBER_LAST_NAME,
    SUBSCRIBER_DATE_OF_BIRTH,
)
_REQUIRED_COLUMNS = (FIRST_NAME, LAST_NAME, DATE_OF_BIRTH, MEMBER_ID)

#: The longest value each column may hold, matching the coverage and payer tables.
_MAX_LENGTH = {
    FIRST_NAME: 255,
    LAST_NAME: 255,
    PAYER_NAME: 255,
    PAYER_ID: 80,
    MEMBER_ID: 80,
    GROUP_NUMBER: 80,
    PLAN_NAME: 255,
    SUBSCRIBER_FIRST_NAME: 255,
    SUBSCRIBER_LAST_NAME: 255,
}
_RELATIONSHIPS: tuple[str, ...] = get_args(SubscriberRelationship)
_DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y")
# A spreadsheet shows a long all-digit id this way, and the digits are gone.
_SCIENTIFIC = re.compile(r"\d+(\.\d+)?E\+\d+", re.IGNORECASE)
_ID_COLUMNS = (PAYER_ID, MEMBER_ID)


class CoverageCsvError(ValueError):
    """The file as a whole cannot be read: not UTF-8, no header, a column missing."""


@dataclass(frozen=True)
class CoverageCsvRow:
    #: The row's line in a spreadsheet, the header being row 1.
    row_number: int
    first_name: str
    last_name: str
    date_of_birth: date
    payer_name: str | None
    payer_id: str | None
    member_id: str
    group_number: str | None
    plan_name: str | None
    relationship: SubscriberRelationship
    subscriber_first_name: str | None
    subscriber_last_name: str | None
    subscriber_date_of_birth: date | None


@dataclass(frozen=True)
class RowProblem:
    row_number: int
    problem: str


@dataclass
class CoverageCsv:
    rows: list[CoverageCsvRow] = field(default_factory=list)
    problems: list[RowProblem] = field(default_factory=list)


def template_csv() -> str:
    """The header row and one example row, its values plainly made up."""
    example = (
        "Sample",
        "Client",
        "1990-01-31",
        "Example Health Plan",
        "00000",
        "SAMPLE0000",
        "GRP-0000",
        "Example PPO",
        "child",
        "Sample",
        "Parent",
        "1965-06-15",
    )
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(COLUMNS)
    writer.writerow(example)
    return out.getvalue()


def read_coverage_csv(content: bytes, mapping: Mapping[str, str] | None = None) -> CoverageCsv:
    """Every filled-in row, each either typed or reported with what to fix.

    ``mapping`` names a column of ours for a header of theirs (``{"DOB": "Date of
    Birth"}``); a mapped header wins over one already named like ours.
    """
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        msg = "The file is not UTF-8 text. Save it from your spreadsheet as CSV UTF-8."
        raise CoverageCsvError(msg) from exc

    try:
        lines = list(csv.reader(io.StringIO(text, newline="")))
    except csv.Error as exc:
        msg = "The file could not be read as CSV. Save it from your spreadsheet as CSV UTF-8."
        raise CoverageCsvError(msg) from exc
    if not lines:
        msg = "The file is empty."
        raise CoverageCsvError(msg)
    index = _column_index(lines[0], mapping or {})

    result = CoverageCsv()
    for row_number, cells in enumerate(lines[1:], start=2):
        if not any(cell.strip() for cell in cells):
            continue

        def cell(column: str, cells: list[str] = cells) -> str | None:
            at = index.get(column)
            value = cells[at].strip() if at is not None and at < len(cells) else ""
            return value or None

        row, problems = _read_row(row_number, cell)
        if row is not None:
            result.rows.append(row)
        else:
            result.problems.append(RowProblem(row_number, " ".join(problems)))
    return result


def _column_index(header: list[str], mapping: Mapping[str, str]) -> dict[str, int]:
    by_name = {column.lower(): column for column in COLUMNS}
    unknown = [ours for ours in mapping.values() if ours.lower() not in by_name]
    if unknown:
        msg = f"Not a Pablo column: {', '.join(unknown)}. Use one of: {', '.join(COLUMNS)}."
        raise CoverageCsvError(msg)
    mapped = {theirs.strip().lower(): by_name[ours.lower()] for theirs, ours in mapping.items()}
    index: dict[str, int] = {}
    for names in (mapped, by_name):
        for at, name in enumerate(header):
            column = names.get(name.strip().lower())
            if column is not None and column not in index and at not in index.values():
                index[column] = at
    missing = [column for column in _REQUIRED_COLUMNS if column not in index]
    if PAYER_NAME not in index and PAYER_ID not in index:
        missing.append(f"{PAYER_NAME} or {PAYER_ID}")
    if missing:
        msg = f"The header row is missing: {', '.join(missing)}."
        raise CoverageCsvError(msg)
    return index


def _read_row(
    row_number: int, cell: Callable[[str], str | None]
) -> tuple[CoverageCsvRow | None, list[str]]:
    problems: list[str] = []
    problems += [
        f"{column} is longer than {limit} characters."
        for column, limit in _MAX_LENGTH.items()
        if len(cell(column) or "") > limit
    ]
    problems += [f"{column} is blank." for column in _REQUIRED_COLUMNS if cell(column) is None]
    problems += [
        f"{column} was turned into a number by the spreadsheet. "
        "Format the column as Text and type it again."
        for column in _ID_COLUMNS
        if _SCIENTIFIC.fullmatch(cell(column) or "")
    ]
    if cell(PAYER_NAME) is None and cell(PAYER_ID) is None:
        problems.append(f"{PAYER_NAME} and {PAYER_ID} are both blank.")

    date_of_birth = _date(cell, DATE_OF_BIRTH, problems)
    subscriber_date_of_birth = _date(cell, SUBSCRIBER_DATE_OF_BIRTH, problems)

    relationship = (cell(RELATIONSHIP) or "self").lower()
    if relationship not in _RELATIONSHIPS:
        problems.append(f"{RELATIONSHIP} must be one of: {', '.join(_RELATIONSHIPS)}.")
    elif relationship != "self":
        problems += [
            f"{column} is needed when {RELATIONSHIP} is not self."
            for column in (SUBSCRIBER_FIRST_NAME, SUBSCRIBER_LAST_NAME, SUBSCRIBER_DATE_OF_BIRTH)
            if cell(column) is None
        ]

    if problems or date_of_birth is None:
        return None, problems
    return (
        CoverageCsvRow(
            row_number=row_number,
            first_name=cell(FIRST_NAME) or "",
            last_name=cell(LAST_NAME) or "",
            date_of_birth=date_of_birth,
            payer_name=cell(PAYER_NAME),
            payer_id=cell(PAYER_ID),
            member_id=cell(MEMBER_ID) or "",
            group_number=cell(GROUP_NUMBER),
            plan_name=cell(PLAN_NAME),
            relationship=cast("SubscriberRelationship", relationship),
            subscriber_first_name=cell(SUBSCRIBER_FIRST_NAME),
            subscriber_last_name=cell(SUBSCRIBER_LAST_NAME),
            subscriber_date_of_birth=subscriber_date_of_birth,
        ),
        [],
    )


def _date(cell: Callable[[str], str | None], column: str, problems: list[str]) -> date | None:
    value = cell(column)
    if value is None:
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    problems.append(f"{column} is not a date. Use YYYY-MM-DD or MM/DD/YYYY.")
    return None
