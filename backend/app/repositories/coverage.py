# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Data access for coverage on file: the payer list and a client's plan.

Two repositories, one per table. Neither commits: both ride the request's
single transaction the same way the patient repository does, so a coverage
row and the audit entry describing it land together or not at all.

The in-memory implementations mirror the Postgres ones closely enough for
the route tests to exercise the same contracts — including the one-active-
coverage-per-client rule the database enforces with a partial unique index.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from ..utcnow import utc_now

if TYPE_CHECKING:
    from datetime import datetime

    from ..models.coverage import PatientCoverage, Payer


#: Written only by :meth:`PatientCoverageRepository.shift_answer`, never by ``update``.
ANSWER_FIELDS = ("last_271", "verified_at", "previous_271", "previous_verified_at")


def is_rejection(stored: dict | None) -> bool:
    """A stored 271 whose ``errors`` list is non-empty: the payer refused the inquiry."""
    return bool(stored and stored.get("errors"))


class ActiveCoverageExistsError(Exception):
    """A second active coverage was created for a client who already has one."""


class PayerRepository(ABC):
    """The practice's payer list."""

    @abstractmethod
    def list(self) -> list[Payer]:
        """Every payer, by name."""

    @abstractmethod
    def get(self, payer_row_id: str) -> Payer | None:
        """One payer by its row id, or ``None``."""

    @abstractmethod
    def find_typed(self, name: str, payer_id: str | None) -> Payer | None:
        """A payer already on the list matching what somebody typed.

        Matches on the name, case-insensitively, and on the electronic payer
        id when one was given. Used so a client typing the same card twice
        does not double the payer list.
        """

    @abstractmethod
    def create(self, payer: Payer) -> Payer:
        """Add a payer. Flushed, not committed."""

    @abstractmethod
    def update(self, payer: Payer) -> Payer:
        """Write the payer's current fields back. Flushed, not committed."""


class PatientCoverageRepository(ABC):
    """One client's coverage rows, the active one foremost."""

    @abstractmethod
    def get(self, coverage_id: str) -> PatientCoverage | None:
        """One coverage row by id, active or not, or ``None``."""

    @abstractmethod
    def get_active(self, patient_id: str) -> PatientCoverage | None:
        """The client's active primary coverage, or ``None``."""

    @abstractmethod
    def get_active_for_patients(self, patient_ids: list[str]) -> dict[str, PatientCoverage]:
        """Batch form of :meth:`get_active` — one query for many clients.

        Returns a ``{patient_id: PatientCoverage}`` map containing only the
        clients with an active coverage row; a client with none is simply
        absent. An empty ``patient_ids`` returns ``{}``.
        """

    @abstractmethod
    def list_by_patient(self, patient_id: str) -> list[PatientCoverage]:
        """Every coverage row on the client's chart, replaced ones included, newest first."""

    @abstractmethod
    def create(self, coverage: PatientCoverage) -> PatientCoverage:
        """Add a coverage row. Flushed, not committed.

        Raises :class:`ActiveCoverageExistsError` when the row is active and
        the client already has an active one — the database's partial unique
        index says the same thing, and the in-memory implementation mirrors
        it so callers meet the rule in tests too.
        """

    @abstractmethod
    def update(self, coverage: PatientCoverage) -> PatientCoverage:
        """Write the coverage's fields back, the eligibility answers aside. Flushed."""

    @abstractmethod
    def shift_answer(
        self, coverage_id: str, answer: dict | None, verified_at: datetime | None
    ) -> PatientCoverage:
        """Store a new eligibility answer, or clear it (``None``), keeping the one before.

        The latest answer moves to previous when there is one and it is not a
        rejection, so previous is always the last answer the payer gave about
        coverage. A clear keeps the previous answer it already has, so a new
        card's first answer is compared with the old card's. Flushed, not committed.
        """


class InMemoryPayerRepository(PayerRepository):
    def __init__(self) -> None:
        self._payers: dict[str, Payer] = {}

    def list(self) -> list[Payer]:
        return sorted(self._payers.values(), key=lambda p: p.name.lower())

    def get(self, payer_row_id: str) -> Payer | None:
        return self._payers.get(payer_row_id)

    def find_typed(self, name: str, payer_id: str | None) -> Payer | None:
        wanted_name = name.strip().lower()
        wanted_id = payer_id.strip().upper() if payer_id else None
        for payer in self._payers.values():
            if payer.name.strip().lower() != wanted_name:
                continue
            if wanted_id is not None and payer.payer_id.strip().upper() != wanted_id:
                continue
            return payer
        return None

    def create(self, payer: Payer) -> Payer:
        self._payers[payer.id] = payer
        return payer

    def update(self, payer: Payer) -> Payer:
        payer.updated_at = utc_now()
        self._payers[payer.id] = payer
        return payer


class InMemoryPatientCoverageRepository(PatientCoverageRepository):
    def __init__(self) -> None:
        self._rows: dict[str, PatientCoverage] = {}

    def get(self, coverage_id: str) -> PatientCoverage | None:
        return self._rows.get(coverage_id)

    def get_active(self, patient_id: str) -> PatientCoverage | None:
        for row in self._rows.values():
            if row.patient_id == patient_id and row.active:
                return row
        return None

    def get_active_for_patients(self, patient_ids: list[str]) -> dict[str, PatientCoverage]:
        wanted = set(patient_ids)
        return {
            row.patient_id: row
            for row in self._rows.values()
            if row.patient_id in wanted and row.active
        }

    def list_by_patient(self, patient_id: str) -> list[PatientCoverage]:
        rows = [row for row in self._rows.values() if row.patient_id == patient_id]
        return sorted(rows, key=lambda row: (row.created_at, row.id), reverse=True)

    def create(self, coverage: PatientCoverage) -> PatientCoverage:
        if coverage.active and self.get_active(coverage.patient_id) is not None:
            raise ActiveCoverageExistsError(coverage.patient_id)
        self._rows[coverage.id] = coverage
        return coverage

    def update(self, coverage: PatientCoverage) -> PatientCoverage:
        current = self.get_active(coverage.patient_id)
        if coverage.active and current is not None and current.id != coverage.id:
            raise ActiveCoverageExistsError(coverage.patient_id)
        stored = self._rows.get(coverage.id)
        if stored is not None:
            coverage = coverage.model_copy(
                update={name: getattr(stored, name) for name in ANSWER_FIELDS}
            )
        coverage.updated_at = utc_now()
        self._rows[coverage.id] = coverage
        return coverage

    def shift_answer(
        self, coverage_id: str, answer: dict | None, verified_at: datetime | None
    ) -> PatientCoverage:
        row = self._rows[coverage_id]
        kept = row if row.last_271 is not None and not is_rejection(row.last_271) else None
        shifted = row.model_copy(
            update={
                "last_271": answer,
                "verified_at": verified_at,
                "previous_271": kept.last_271 if kept else row.previous_271,
                "previous_verified_at": kept.verified_at if kept else row.previous_verified_at,
                "updated_at": utc_now(),
            }
        )
        self._rows[coverage_id] = shifted
        return shifted
