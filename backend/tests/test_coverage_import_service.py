# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""When a coverage import keeps, fills in or replaces the plan on file.

In-memory repositories. A loosely named payer or a spreadsheet-damaged member
id must not replace a correct plan; only a new member id or a listed payer id does.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from app.migration.readers.coverage_csv import CoverageCsv, CoverageCsvRow
from app.models.patient import Patient
from app.repositories.coverage import InMemoryPatientCoverageRepository, InMemoryPayerRepository
from app.repositories.patient import InMemoryPatientRepository
from app.services.coverage_import import (
    LOST_ZEROS,
    OTHER_PAYER,
    UNLISTED_NEW_PAYER,
    import_coverage,
)
from app.services.coverage_intake import new_payer

_USER = "user-1"
_DOB = date(1990, 1, 31)


@pytest.fixture
def repos() -> dict[str, Any]:
    patients = InMemoryPatientRepository()
    now = datetime.now(UTC)
    patients.create(
        Patient(
            id="p-ada",
            first_name="Ada",
            last_name="Lovelace",
            date_of_birth="1990-01-31",
            created_at=now,
            updated_at=now,
        ),
        _USER,
    )
    return {
        "patients": patients,
        "payers": InMemoryPayerRepository(),
        "coverage": InMemoryPatientCoverageRepository(),
    }


def _import(repos: dict[str, Any], **fields: Any) -> Any:
    values: dict[str, Any] = {
        "payer_name": "Aetna",
        "payer_id": "60054",
        "member_id": "W100",
        "group_number": None,
        "plan_name": None,
        "relationship": "self",
        "subscriber_first_name": None,
        "subscriber_last_name": None,
        "subscriber_date_of_birth": None,
    } | fields
    row = CoverageCsvRow(
        row_number=2, first_name="Ada", last_name="Lovelace", date_of_birth=_DOB, **values
    )
    return import_coverage(
        CoverageCsv(rows=[row]), _USER, repos["patients"], repos["payers"], repos["coverage"]
    )


def _plans(repos: dict[str, Any]) -> list[tuple[str, bool, str]]:
    payers = repos["payers"]
    return [
        (plan.member_id, plan.active, payers.get(plan.payer_id).name)
        for plan in repos["coverage"].list_by_patient("p-ada")
    ]


def _problems(result: Any) -> list[str]:
    return [p.problem for p in result.rejected]


def test_a_loosely_named_payer_with_the_same_member_id_keeps_the_plan(
    repos: dict[str, Any],
) -> None:
    _import(repos)

    result = _import(repos, payer_name="Aetna Health", payer_id=None)

    assert _problems(result) == [OTHER_PAYER]
    assert _plans(repos) == [("W100", True, "Aetna")]
    assert [p.name for p in repos["payers"].list()] == ["Aetna"]


def test_the_payer_id_on_file_names_the_same_payer_whatever_the_name(
    repos: dict[str, Any],
) -> None:
    _import(repos)

    result = _import(repos, payer_name="AETNA HEALTH INC", plan_name="Choice POS II")

    assert (result.updated, _problems(result)) == (1, [])
    assert _plans(repos) == [("W100", True, "Aetna")]
    assert repos["coverage"].get_active("p-ada").plan_name == "Choice POS II"


def test_a_payer_id_naming_another_listed_payer_replaces_the_plan(
    repos: dict[str, Any],
) -> None:
    _import(repos)
    repos["payers"].create(
        repos["payers"]
        .get(repos["coverage"].get_active("p-ada").payer_id)
        .model_copy(update={"id": "cigna", "name": "Cigna", "payer_id": "62308"})
    )

    result = _import(repos, payer_name="Cigna Healthcare", payer_id="62308")

    assert (result.updated, _problems(result)) == (1, [])
    assert _plans(repos) == [("W100", True, "Cigna"), ("W100", False, "Aetna")]


@pytest.mark.parametrize(("on_file", "in_file"), [("0012345", "12345"), ("12345", "0012345")])
def test_a_member_id_differing_only_in_leading_zeros_is_refused(
    repos: dict[str, Any], on_file: str, in_file: str
) -> None:
    _import(repos, member_id=on_file)

    result = _import(repos, member_id=in_file)

    assert _problems(result) == [LOST_ZEROS]
    assert _plans(repos) == [(on_file, True, "Aetna")]


def test_a_new_member_id_still_replaces_the_plan(repos: dict[str, Any]) -> None:
    _import(repos)

    result = _import(repos, member_id="W200")

    assert result.updated == 1
    assert _plans(repos) == [("W200", True, "Aetna"), ("W100", False, "Aetna")]


def _payer_list(repos: dict[str, Any]) -> list[tuple[str, str]]:
    return sorted((p.name, p.payer_id) for p in repos["payers"].list())


def test_a_new_member_id_with_a_listed_payer_id_keeps_that_payer_whatever_the_name(
    repos: dict[str, Any],
) -> None:
    _import(repos)

    result = _import(repos, payer_name="Aetna Health", payer_id="60054", member_id="W200")

    assert (result.updated, _problems(result)) == (1, [])
    assert _plans(repos) == [("W200", True, "Aetna"), ("W100", False, "Aetna")]
    assert _payer_list(repos) == [("Aetna", "60054")]


def test_a_listed_payer_id_names_the_payer_for_a_first_plan_too(repos: dict[str, Any]) -> None:
    _import(repos)
    on_file = repos["coverage"].get_active("p-ada")
    repos["coverage"].update(on_file.model_copy(update={"active": False}))

    result = _import(repos, payer_name="AETNA INC", member_id="W300")

    assert (result.created, _problems(result)) == (1, [])
    assert _payer_list(repos) == [("Aetna", "60054")]


def test_a_new_member_id_with_only_an_unlisted_payer_name_is_refused(
    repos: dict[str, Any],
) -> None:
    # Replacing a routable plan needs a clear sign of the payer; a new name is not one.
    _import(repos)

    result = _import(repos, payer_name="Aetna Health", payer_id=None, member_id="W200")

    assert _problems(result) == [UNLISTED_NEW_PAYER]
    assert _plans(repos) == [("W100", True, "Aetna")]
    assert _payer_list(repos) == [("Aetna", "60054")]


def test_a_new_member_id_with_a_listed_payer_name_replaces_the_plan(
    repos: dict[str, Any],
) -> None:
    _import(repos)

    result = _import(repos, payer_name=" aetna ", payer_id=None, member_id="W200")

    assert (result.updated, _problems(result)) == (1, [])
    assert _plans(repos) == [("W200", True, "Aetna"), ("W100", False, "Aetna")]
    assert _payer_list(repos) == [("Aetna", "60054")]


def test_a_first_plan_with_only_a_payer_name_still_adds_that_payer(
    repos: dict[str, Any],
) -> None:
    result = _import(repos, payer_name="Cigna", payer_id=None)

    assert (result.created, _problems(result)) == (1, [])
    assert _payer_list(repos) == [("Cigna", "UNKNOWN")]


def test_a_payer_id_written_as_unknown_counts_as_blank(repos: dict[str, Any]) -> None:
    _import(repos)

    result = _import(repos, payer_name="Aetna Health", payer_id=" unknown ", member_id="W200")

    assert _problems(result) == [UNLISTED_NEW_PAYER]
    assert _plans(repos) == [("W100", True, "Aetna")]
    assert _payer_list(repos) == [("Aetna", "60054")]


def test_a_name_only_replacement_keeps_the_payer_on_file_when_the_name_matches(
    repos: dict[str, Any],
) -> None:
    # Intake listed an unroutable Aetna first; the plan on file is the routable one.
    repos["payers"].create(new_payer(name="Aetna", payer_id="UNKNOWN"))
    _import(repos)

    result = _import(repos, payer_id=None, member_id="W200")

    assert (result.updated, _problems(result)) == (1, [])
    on_file = repos["coverage"].get_active("p-ada")
    assert repos["payers"].get(on_file.payer_id).payer_id == "60054"


def test_the_same_name_with_a_blank_payer_id_fills_in_the_plan(repos: dict[str, Any]) -> None:
    _import(repos)

    result = _import(repos, payer_id=None, plan_name="Choice POS II")

    assert (result.updated, _problems(result)) == (1, [])
    assert _plans(repos) == [("W100", True, "Aetna")]
    assert repos["coverage"].get_active("p-ada").plan_name == "Choice POS II"
    assert _payer_list(repos) == [("Aetna", "60054")]


def test_a_payer_id_fills_in_a_plan_on_a_payer_with_no_electronic_id_of_that_name(
    repos: dict[str, Any],
) -> None:
    _import(repos, payer_id=None)

    result = _import(repos, plan_name="Choice POS II")

    assert (result.updated, _problems(result)) == (1, [])
    assert _plans(repos) == [("W100", True, "Aetna")]
    assert repos["coverage"].get_active("p-ada").plan_name == "Choice POS II"
    assert _payer_list(repos) == [("Aetna", "UNKNOWN")]


def test_the_same_name_with_a_conflicting_payer_id_is_refused(repos: dict[str, Any]) -> None:
    _import(repos)

    result = _import(repos, payer_id="99999", plan_name="Choice POS II")

    assert _problems(result) == [OTHER_PAYER]
    assert _plans(repos) == [("W100", True, "Aetna")]
    assert repos["coverage"].get_active("p-ada").plan_name is None
