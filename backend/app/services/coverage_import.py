# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Put the insurance from a filled-in coverage CSV on existing clients' charts.

A row is matched to a client the caller can see by first and last name and
date of birth, and never creates a client. The caller audits each write the
result lists; the result carries row numbers and counts, never a value from
the file.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from ..migration.readers.coverage_csv import RowProblem
from ..models.audit import AuditAction
from ..models.coverage import PatientCoverage
from ..patients.matching import Candidate, MatchContext, same_name_charts
from ..utcnow import utc_now
from .coverage_intake import UNKNOWN_PAYER_ID as NO_ELECTRONIC_ID
from .coverage_intake import find_or_create_typed_payer

if TYPE_CHECKING:
    from ..migration.readers.coverage_csv import CoverageCsv, CoverageCsvRow
    from ..models.coverage import Payer
    from ..models.patient import Patient
    from ..repositories.coverage import PatientCoverageRepository, PayerRepository
    from ..repositories.patient import PatientRepository

NO_CLIENT = "No client with this name and date of birth."
TWO_CLIENTS = "More than one client has this name and date of birth. Add this plan on the chart."
UNKNOWN_PAYER_ID = (
    "Payer Name is blank and no payer on your list has this Payer ID. Fill in Payer Name."
)
OTHER_PAYER = (
    "Payer Name doesn't match the plan on file for this Member ID. "
    "Change the plan on the chart, or give the Payer ID."
)
UNLISTED_NEW_PAYER = (
    "Member ID is new and no payer on your list has this Payer Name. "
    "Fill in Payer ID, or change the plan on the chart."
)
LOST_ZEROS = (
    "Member ID may have lost its leading zeros in the spreadsheet. "
    "Format the column as Text and type it again."
)
_PAGE_SIZE = 500

Outcome = Literal["created", "updated", "unchanged"]


@dataclass(frozen=True)
class CoverageWrite:
    """One coverage row written, for the caller's audit entry."""

    action: AuditAction
    patient_id: str
    coverage_id: str
    payer_id: str


@dataclass
class CoverageImportResult:
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    rejected: list[RowProblem] = field(default_factory=list)
    writes: list[CoverageWrite] = field(default_factory=list)


class _RowRejectedError(Exception):
    """A row writes nothing; the message is what to fix."""


def import_coverage(
    parsed: CoverageCsv,
    user_id: str,
    patients: PatientRepository,
    payers: PayerRepository,
    coverage: PatientCoverageRepository,
) -> CoverageImportResult:
    """Apply every readable row; a rejected row writes nothing.

    A replaced plan counts as updated. No eligibility check is queued per row:
    the batch refresh that follows an import asks every payer in one pass.
    """
    result = CoverageImportResult(rejected=list(parsed.problems))
    ctx = MatchContext.over(Candidate.from_patient(p) for p in _visible_clients(patients, user_id))
    first_row_for: dict[str, int] = {}
    for row in parsed.rows:
        try:
            patient_id = _client(row, ctx, first_row_for)
            outcome = _apply(row, patient_id, payers, coverage, result.writes)
        except _RowRejectedError as rejected:
            result.rejected.append(RowProblem(row.row_number, str(rejected)))
            continue
        first_row_for[patient_id] = row.row_number
        if outcome == "created":
            result.created += 1
        elif outcome == "updated":
            result.updated += 1
        else:
            result.unchanged += 1
    result.rejected.sort(key=lambda p: p.row_number)
    return result


def _visible_clients(patients: PatientRepository, user_id: str) -> list[Patient]:
    found: list[Patient] = []
    page = 1
    while True:
        batch, total = patients.list_by_user(user_id, page=page, page_size=_PAGE_SIZE)
        found += batch
        if not batch or len(found) >= total:
            return found
        page += 1


def _client(row: CoverageCsvRow, ctx: MatchContext, first_row_for: dict[str, int]) -> str:
    named = same_name_charts(f"{row.first_name} {row.last_name}", ctx)
    found = [c for c in named if c.date_of_birth == row.date_of_birth]
    if not found:
        raise _RowRejectedError(NO_CLIENT)
    if len(found) > 1:
        raise _RowRejectedError(TWO_CLIENTS)
    patient_id = found[0].id
    if patient_id in first_row_for:
        msg = f"Row {first_row_for[patient_id]} already has this client's insurance."
        raise _RowRejectedError(msg)
    return patient_id


def _apply(
    row: CoverageCsvRow,
    patient_id: str,
    payers: PayerRepository,
    coverage: PatientCoverageRepository,
    writes: list[CoverageWrite],
) -> Outcome:
    """Fill in, keep or replace the client's plan; replace only on a clear sign."""
    if row.payer_name is None and _listed_by_payer_id(payers, row.payer_id) is None:
        raise _RowRejectedError(UNKNOWN_PAYER_ID)
    active = coverage.get_active(patient_id)
    if active is None:
        _create(row, patient_id, _payer(row, payers), coverage, writes)
        return "created"

    member_on_file = _id(active.member_id)
    if member_on_file != _id(row.member_id):
        if member_on_file.lstrip("0") == _id(row.member_id).lstrip("0"):
            raise _RowRejectedError(LOST_ZEROS)
        _replace(row, active, _payer(row, payers, active), coverage, writes)
        return "updated"

    # Same member id: a loosely typed payer name is not a new plan, a payer id is.
    on_file = payers.get(active.payer_id)
    if on_file is not None and _same_payer(on_file, row):
        return _fill_blanks(active, row, coverage, writes)
    other = _listed_by_payer_id(payers, row.payer_id)
    if other is None or other.id == active.payer_id:
        raise _RowRejectedError(OTHER_PAYER)
    _replace(row, active, other, coverage, writes)
    return "updated"


def _id(value: str) -> str:
    return value.strip().upper()


def _same_payer(on_file: Payer, row: CoverageCsvRow) -> bool:
    if row.payer_id is not None and _id(row.payer_id) == _id(on_file.payer_id):
        return True
    named = row.payer_name
    same_name = named is not None and named.lower() == on_file.name.strip().lower()
    return same_name and (row.payer_id is None or _id(on_file.payer_id) == NO_ELECTRONIC_ID)


def _listed_by_payer_id(payers: PayerRepository, payer_id: str | None) -> Payer | None:
    if payer_id is None or _id(payer_id) == NO_ELECTRONIC_ID:
        return None
    return next((p for p in payers.list() if _id(p.payer_id) == _id(payer_id)), None)


def _payer(
    row: CoverageCsvRow, payers: PayerRepository, replacing: PatientCoverage | None = None
) -> Payer:
    """A listed Payer ID wins over the name; a new name never replaces a plan on its own."""
    listed = _listed_by_payer_id(payers, row.payer_id)
    if listed is not None:
        return listed
    if row.payer_name is None:
        raise _RowRejectedError(UNKNOWN_PAYER_ID)
    # A written-out UNKNOWN says no more than a blank Payer ID does.
    payer_id = row.payer_id
    if payer_id is not None and _id(payer_id) == NO_ELECTRONIC_ID:
        payer_id = None
    if replacing is not None and payer_id is None:
        on_file = payers.get(replacing.payer_id)
        if on_file is not None and on_file.name.strip().lower() == row.payer_name.strip().lower():
            return on_file
        if payers.find_typed(row.payer_name, None) is None:
            raise _RowRejectedError(UNLISTED_NEW_PAYER)
    return find_or_create_typed_payer(payers, name=row.payer_name, payer_id=payer_id)


def _fill_blanks(
    active: PatientCoverage,
    row: CoverageCsvRow,
    coverage: PatientCoverageRepository,
    writes: list[CoverageWrite],
) -> Outcome:
    blanks = _blanks_to_fill(active, row)
    if not blanks:
        return "unchanged"
    # A changed plan is a different question to the payer, as in the PATCH route.
    updated = coverage.update(
        active.model_copy(update=blanks | {"last_271": None, "verified_at": None})
    )
    writes.append(_write(AuditAction.PATIENT_COVERAGE_UPDATED, updated))
    return "updated"


def _blanks_to_fill(active: PatientCoverage, row: CoverageCsvRow) -> dict[str, object]:
    """The fields blank on file that the row fills in; filled ones are kept."""
    offered: dict[str, object] = {
        "group_number": row.group_number,
        "plan_name": row.plan_name,
    }
    # Subscriber details only describe the person the file already names.
    if active.subscriber_relationship == row.relationship:
        offered |= {
            "subscriber_first_name": row.subscriber_first_name,
            "subscriber_last_name": row.subscriber_last_name,
            "subscriber_date_of_birth": row.subscriber_date_of_birth,
        }
    return {
        name: value
        for name, value in offered.items()
        if value is not None and getattr(active, name) is None
    }


def _replace(
    row: CoverageCsvRow,
    active: PatientCoverage,
    payer: Payer,
    coverage: PatientCoverageRepository,
    writes: list[CoverageWrite],
) -> None:
    coverage.update(active.model_copy(update={"active": False}))
    writes.append(_write(AuditAction.PATIENT_COVERAGE_DEACTIVATED, active))
    _create(row, active.patient_id, payer, coverage, writes)


def _create(
    row: CoverageCsvRow,
    patient_id: str,
    payer: Payer,
    coverage: PatientCoverageRepository,
    writes: list[CoverageWrite],
) -> None:
    now = utc_now()
    created = coverage.create(
        PatientCoverage(
            id=str(uuid.uuid4()),
            patient_id=patient_id,
            payer_id=payer.id,
            member_id=row.member_id,
            group_number=row.group_number,
            plan_name=row.plan_name,
            subscriber_relationship=row.relationship,
            subscriber_first_name=row.subscriber_first_name,
            subscriber_last_name=row.subscriber_last_name,
            subscriber_date_of_birth=row.subscriber_date_of_birth,
            created_at=now,
            updated_at=now,
        )
    )
    writes.append(_write(AuditAction.PATIENT_COVERAGE_CREATED, created))


def _write(action: AuditAction, row: PatientCoverage) -> CoverageWrite:
    return CoverageWrite(action, row.patient_id, row.id, row.payer_id)
