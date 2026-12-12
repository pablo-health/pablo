# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The coverage CSV reader: columns, dates, BOM, and what a bad row reports.

The format is one we publish (the template), so authored fixtures are right here.
"""

from __future__ import annotations

from datetime import date

import pytest
from app.migration.readers.coverage_csv import (
    COLUMNS,
    CoverageCsvError,
    read_coverage_csv,
    template_csv,
)

_HEADER = ",".join(COLUMNS)
_MEMBER_ID = "W99887766"


def _csv(*rows: str, header: str = _HEADER) -> bytes:
    return "\r\n".join([header, *rows]).encode()


def _row(**overrides: str) -> str:
    values = {
        "First Name": "Ada",
        "Last Name": "Lovelace",
        "Date of Birth": "1990-01-31",
        "Payer Name": "Aetna",
        "Payer ID": "60054",
        "Member ID": _MEMBER_ID,
        "Group Number": "",
        "Plan Name": "",
        "Relationship": "",
        "Subscriber First Name": "",
        "Subscriber Last Name": "",
        "Subscriber Date of Birth": "",
    }
    values.update(overrides)
    return ",".join(values[column] for column in COLUMNS)


def test_reads_a_self_row_with_the_rows_spreadsheet_number() -> None:
    parsed = read_coverage_csv(_csv(_row(), _row(**{"First Name": "Grace"})))

    assert parsed.problems == []
    first, second = parsed.rows
    assert (first.row_number, second.row_number) == (2, 3)
    assert first.first_name == "Ada"
    assert first.date_of_birth == date(1990, 1, 31)
    assert first.member_id == _MEMBER_ID
    assert first.relationship == "self"
    assert first.group_number is None


def test_header_is_case_insensitive_in_any_order_and_optional_columns_may_be_absent() -> None:
    header = "member id,DATE OF BIRTH,last name,First Name,payer name"
    parsed = read_coverage_csv(_csv(f"{_MEMBER_ID},1990-01-31,Lovelace,Ada,Aetna", header=header))

    assert parsed.problems == []
    (row,) = parsed.rows
    assert (row.first_name, row.last_name, row.payer_name, row.payer_id) == (
        "Ada",
        "Lovelace",
        "Aetna",
        None,
    )


def test_us_dates_and_a_byte_order_mark_are_read() -> None:
    content = "﻿".encode() + _csv(_row(**{"Date of Birth": "01/31/1990"}))

    (row,) = read_coverage_csv(content).rows
    assert row.date_of_birth == date(1990, 1, 31)


def test_blank_lines_are_skipped_without_a_problem() -> None:
    parsed = read_coverage_csv(_csv(_row(), ",,,,", ""))
    assert len(parsed.rows) == 1
    assert parsed.problems == []


@pytest.mark.parametrize(
    ("overrides", "problem"),
    [
        ({"Member ID": ""}, "Member ID is blank."),
        ({"Date of Birth": ""}, "Date of Birth is blank."),
        ({"Date of Birth": "31/01/1990"}, "Date of Birth is not a date."),
        ({"Payer Name": "", "Payer ID": ""}, "Payer Name and Payer ID are both blank."),
        ({"Relationship": "cousin"}, "Relationship must be one of: self, spouse, child, other."),
        ({"Member ID": "W" * 81}, "Member ID is longer than 80 characters."),
        ({"Relationship": "child"}, "Subscriber First Name is needed when"),
    ],
)
def test_a_bad_row_is_reported_by_column_and_the_rest_still_read(
    overrides: dict[str, str], problem: str
) -> None:
    parsed = read_coverage_csv(_csv(_row(**overrides), _row(**{"First Name": "Grace"})))

    assert [row.first_name for row in parsed.rows] == ["Grace"]
    (reported,) = parsed.problems
    assert reported.row_number == 2
    assert problem in reported.problem
    assert _MEMBER_ID not in reported.problem


def test_a_dependent_needs_every_subscriber_field() -> None:
    dependent = _row(
        Relationship="Child",
        **{
            "Subscriber First Name": "Parent",
            "Subscriber Last Name": "Lovelace",
            "Subscriber Date of Birth": "1960-05-01",
        },
    )
    (row,) = read_coverage_csv(_csv(dependent)).rows
    assert row.relationship == "child"
    assert row.subscriber_date_of_birth == date(1960, 5, 1)

    (missing,) = read_coverage_csv(
        _csv(_row(Relationship="spouse", **{"Subscriber First Name": "Parent"}))
    ).problems
    assert "Subscriber Last Name is needed" in missing.problem
    assert "Subscriber Date of Birth is needed" in missing.problem
    assert "Subscriber First Name" not in missing.problem


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"", "The file is empty."),
        (b"First Name,Last Name\r\nAda,Lovelace", "missing: Date of Birth, Member ID, Payer Name"),
        ("First Name".encode("utf-16"), "not UTF-8"),
    ],
)
def test_an_unreadable_file_is_refused_whole(content: bytes, message: str) -> None:
    with pytest.raises(CoverageCsvError, match=message):
        read_coverage_csv(content)


@pytest.mark.parametrize("column", ["Member ID", "Payer ID"])
@pytest.mark.parametrize("value", ["1.23457E+11", "123457e+11"])
def test_an_id_a_spreadsheet_put_in_scientific_notation_is_refused(column: str, value: str) -> None:
    (problem,) = read_coverage_csv(_csv(_row(**{column: value}))).problems

    assert problem.problem.startswith(f"{column} was turned into a number")
    assert value not in problem.problem


def test_carriage_return_line_endings_are_read() -> None:
    parsed = read_coverage_csv("\r".join([_HEADER, _row(), ""]).encode())

    assert parsed.problems == []
    assert [row.member_id for row in parsed.rows] == [_MEMBER_ID]


def test_a_field_too_large_for_csv_refuses_the_file_whole() -> None:
    with pytest.raises(CoverageCsvError, match="could not be read as CSV"):
        read_coverage_csv(_csv(_row(**{"Plan Name": '"' + "x" * 200_000 + '"'})))


def test_the_template_reads_back_as_one_good_row() -> None:
    parsed = read_coverage_csv(template_csv().encode())

    assert parsed.problems == []
    (row,) = parsed.rows
    assert row.relationship == "child"
    assert row.subscriber_last_name == "Parent"


def test_a_mapping_names_our_column_for_their_header() -> None:
    header = _HEADER.replace("Date of Birth", "DOB").replace("Member ID", "Subscriber No")
    content = _csv(_row(), header=header)
    with pytest.raises(CoverageCsvError):
        read_coverage_csv(content)

    result = read_coverage_csv(content, {" dob ": "date of birth", "Subscriber No": "Member ID"})

    (row,) = result.rows
    assert (row.date_of_birth, row.member_id) == (date(1990, 1, 31), _MEMBER_ID)


def test_a_mapped_header_wins_over_one_named_like_ours() -> None:
    header = _HEADER + ",Member Number"
    content = _csv(_row() + ",M-REAL", header=header)

    (row,) = read_coverage_csv(content, {"Member Number": "Member ID"}).rows

    assert row.member_id == "M-REAL"


def test_a_header_the_mapping_sends_elsewhere_is_not_also_read_by_name() -> None:
    header = _HEADER.replace("Group Number", "Unused")
    content = _csv(_row(), header=header)

    with pytest.raises(CoverageCsvError, match="missing: Member ID"):
        read_coverage_csv(content, {"Member ID": "Group Number"})


def test_a_mapping_to_a_column_we_do_not_have_is_refused() -> None:
    with pytest.raises(CoverageCsvError, match="Not a Pablo column: Insurer"):
        read_coverage_csv(_csv(_row()), {"Carrier": "Insurer"})
