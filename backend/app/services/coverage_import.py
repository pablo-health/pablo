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
        target = _target(row, ctx, payers, first_row_for)
        if isinstance(target, str):
            result.rejected.append(RowProblem(row.row_number, target))
            continue
        patient_id, payer = target
        first_row_for[patient_id] = row.row_number
        outcome = _apply(row, patient_id, payer, coverage, result.writes)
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


def _target(
    row: CoverageCsvRow,
    ctx: MatchContext,
    payers: PayerRepository,
    first_row_for: dict[str, int],
) -> tuple[str, Payer] | str:
    """The client and payer a row is for, or what is wrong with it."""
    named = same_name_charts(f"{row.first_name} {row.last_name}", ctx)
    found = [c for c in named if c.date_of_birth == row.date_of_birth]
    if not found:
        return NO_CLIENT
    if len(found) > 1:
        return TWO_CLIENTS
    patient_id = found[0].id
    if patient_id in first_row_for:
        return f"Row {first_row_for[patient_id]} already has this client's insurance."
    payer = _payer(row, payers)
    if payer is None:
        return UNKNOWN_PAYER_ID
    return patient_id, payer


def _payer(row: CoverageCsvRow, payers: PayerRepository) -> Payer | None:
    if row.payer_name is not None:
        return find_or_create_typed_payer(payers, name=row.payer_name, payer_id=row.payer_id)
    wanted = (row.payer_id or "").upper()
    return next((p for p in payers.list() if p.payer_id.strip().upper() == wanted), None)


def _apply(
    row: CoverageCsvRow,
    patient_id: str,
    payer: Payer,
    coverage: PatientCoverageRepository,
    writes: list[CoverageWrite],
) -> Outcome:
    active = coverage.get_active(patient_id)
    if active is not None and _same_plan(active, payer, row):
        blanks = _blanks_to_fill(active, row)
        if not blanks:
            return "unchanged"
        # A changed plan is a different question to the payer, as in the PATCH route.
        updated = coverage.update(
            active.model_copy(update=blanks | {"last_271": None, "verified_at": None})
        )
        writes.append(_write(AuditAction.PATIENT_COVERAGE_UPDATED, updated))
        return "updated"

    if active is not None:
        coverage.update(active.model_copy(update={"active": False}))
        writes.append(_write(AuditAction.PATIENT_COVERAGE_DEACTIVATED, active))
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
    return "created" if active is None else "updated"


def _same_plan(active: PatientCoverage, payer: Payer, row: CoverageCsvRow) -> bool:
    return active.payer_id == payer.id and (
        active.member_id.strip().upper() == row.member_id.upper()
    )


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


def _write(action: AuditAction, row: PatientCoverage) -> CoverageWrite:
    return CoverageWrite(action, row.patient_id, row.id, row.payer_id)
