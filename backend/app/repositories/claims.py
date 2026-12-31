# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Data access for claims and their lines.

One repository for the claim with its lines: a claim is read and written as
a whole, and a line has no life outside its claim. It does not commit — it
rides the request's transaction the same way the coverage repositories do,
so the claim and the audit entry describing it land together or not at all.

Access is not decided here. In Postgres the ``has_patient_access`` row
policy on both tables hides other clinicians' clients; the route confirms
the client is visible before it reads a claim, and the in-memory
implementation relies on the route doing that too.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from ..models.claims import ACCEPTED_STATES
from ..utcnow import utc_now

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator
    from datetime import date, datetime

    from ..models.claims import Claim


class ClaimRepository(ABC):
    @abstractmethod
    def get(self, claim_id: str) -> Claim | None:
        """One claim with its lines, or ``None``."""

    @abstractmethod
    def get_many(self, claim_ids: Collection[str]) -> list[Claim]:
        """The claims among ``claim_ids`` that exist, each with its lines, in no set order."""

    @abstractmethod
    def get_by_control_number(self, control_number: str) -> Claim | None:
        """The claim filed under ``control_number``, matched case-insensitively.

        Acknowledgements echo the control number back, and some payers
        upper-case it on the way.
        """

    @abstractmethod
    def list_by_patient(self, patient_id: str) -> list[Claim]:
        """Every claim for a client, newest first."""

    @abstractmethod
    def list_by_state(
        self, states: Collection[str], *, limit: int, newest_first: bool = False
    ) -> list[Claim]:
        """Claims in any of ``states``, oldest first unless asked otherwise.

        Oldest first is the outbox's order — the claim that has waited
        longest goes next; newest first is the tracker's.
        """

    @abstractmethod
    def list_for_export(self, from_date: date, to_date: date) -> list[Claim]:
        """Every claim past ``draft`` with a service line dated in the range.

        Both ends inclusive; oldest first, so the biller's file reads in the
        order the visits happened. Drafts are left out — nothing that has
        not passed the scrub leaves the practice.
        """

    @abstractmethod
    def iter_for_period(self, from_date: date, to_date: date) -> Iterator[Claim]:
        """The same selection as :meth:`list_for_export`, one claim at a time.

        Same rows and same order — both ends inclusive, drafts left out,
        oldest first with the id as the tiebreaker so a re-read renders the
        same bytes. It yields rather than returning a list because the
        practice's own period export runs over a year at a time, and a year
        of claims is not a thing to hold in memory.

        A claim with even one line in the window comes out whole. Its money
        columns are the claim's own totals, and clipping its lines to the
        window would make them disagree with the claim.
        """

    @abstractmethod
    def list_all(
        self,
        *,
        state: str | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> list[Claim]:
        """Every claim the tracker shows, newest first.

        ``state`` narrows to one state; ``from_date`` / ``to_date`` (each
        optional, inclusive) keep only claims with a service line dated in
        the range. Drafts are included — the tracker is where a draft is
        found again after the review step was closed.
        """

    @abstractmethod
    def latest_by_appointment(self, appointment_ids: list[str]) -> dict[str, Claim]:
        """The newest claim carrying a line for each appointment.

        Keyed by appointment id; an appointment with no claim is absent.
        Voids and corrections count — the newest row is what the queue
        needs to say about the visit, whatever kind of claim it is.
        """

    @abstractmethod
    def any_accepted_for_payer(self, payer_id: str) -> bool:
        """Has any claim to ``payer_id`` ever been taken up by the payer?

        Asked rather than stored. The same fact could be a column on the payer
        set when an acknowledgement lands, but a column has a write path, and a
        write path on the money side can be missed — after which the answer is
        wrong in the direction that files a first claim unread, which is the one
        thing this question exists to prevent. Derived from the claims
        themselves it cannot drift.

        ACCEPTANCE ONLY, and not merely submission: a claim that was filed and
        REJECTED has shown the payer configuration does not work, so counting
        it would disarm the check at the moment it was proven necessary. A
        DENIAL is excluded for the same reason — a denial can itself be the
        symptom of filing to the wrong entity, which is exactly the mistake
        worth catching.
        """

    @abstractmethod
    def create(self, claim: Claim) -> Claim:
        """Add a claim and its lines. Flushed, not committed."""

    @abstractmethod
    def mark_pending(self, claim_id: str, *, key: str, at: datetime) -> bool:
        """Write the filing marker if the claim is ``validated`` and has none yet.

        ``False`` when another pass got there first: that pass files the claim.
        Flushed, not committed.
        """

    @abstractmethod
    def update(self, claim: Claim) -> Claim:
        """Write the claim's current header and line amounts back.

        The lines' codes, dates and charges are fixed at build time; what
        changes later is the state, the timestamps and what the payer
        allowed and paid. Flushed, not committed.
        """


class InMemoryClaimRepository(ClaimRepository):
    def __init__(self) -> None:
        self._claims: dict[str, Claim] = {}

    def get(self, claim_id: str) -> Claim | None:
        claim = self._claims.get(claim_id)
        return claim.model_copy(deep=True) if claim is not None else None

    def get_many(self, claim_ids: Collection[str]) -> list[Claim]:
        found = (self._claims.get(claim_id) for claim_id in set(claim_ids))
        return [claim.model_copy(deep=True) for claim in found if claim is not None]

    def get_by_control_number(self, control_number: str) -> Claim | None:
        wanted = control_number.upper()
        match = next((c for c in self._claims.values() if c.control_number.upper() == wanted), None)
        return match.model_copy(deep=True) if match is not None else None

    def list_by_patient(self, patient_id: str) -> list[Claim]:
        matches = [c for c in self._claims.values() if c.patient_id == patient_id]
        return [c.model_copy(deep=True) for c in sorted(matches, key=_newest_first)]

    def list_by_state(
        self, states: Collection[str], *, limit: int, newest_first: bool = False
    ) -> list[Claim]:
        matches = [c for c in self._claims.values() if c.state in states]
        ordered = sorted(matches, key=_newest_first if newest_first else _oldest_first)
        return [c.model_copy(deep=True) for c in ordered[:limit]]

    def list_for_export(self, from_date: date, to_date: date) -> list[Claim]:
        matches = [
            c
            for c in self._claims.values()
            if c.state != "draft"
            and any(from_date <= line.service_date <= to_date for line in c.lines)
        ]
        return [c.model_copy(deep=True) for c in sorted(matches, key=_oldest_first)]

    def iter_for_period(self, from_date: date, to_date: date) -> Iterator[Claim]:
        yield from self.list_for_export(from_date, to_date)

    def list_all(
        self,
        *,
        state: str | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> list[Claim]:
        matches = [
            c
            for c in self._claims.values()
            if (state is None or c.state == state)
            and (
                (from_date is None and to_date is None)
                or any(
                    (from_date is None or line.service_date >= from_date)
                    and (to_date is None or line.service_date <= to_date)
                    for line in c.lines
                )
            )
        ]
        return [c.model_copy(deep=True) for c in sorted(matches, key=_newest_first)]

    def latest_by_appointment(self, appointment_ids: list[str]) -> dict[str, Claim]:
        wanted = set(appointment_ids)
        latest: dict[str, Claim] = {}
        for claim in sorted(self._claims.values(), key=_newest_first):
            for line in claim.lines:
                if line.appointment_id in wanted and line.appointment_id not in latest:
                    latest[line.appointment_id] = claim.model_copy(deep=True)
        return latest

    def any_accepted_for_payer(self, payer_id: str) -> bool:
        return any(
            claim.payer_id == payer_id and claim.state in ACCEPTED_STATES
            for claim in self._claims.values()
        )

    def create(self, claim: Claim) -> Claim:
        if any(c.control_number == claim.control_number for c in self._claims.values()):
            msg = f"control number {claim.control_number!r} already used"
            raise ValueError(msg)
        self._claims[claim.id] = claim.model_copy(deep=True)
        return claim

    def mark_pending(self, claim_id: str, *, key: str, at: datetime) -> bool:
        claim = self._claims.get(claim_id)
        if claim is None or claim.state != "validated" or claim.submission_pending_at is not None:
            return False
        self._claims[claim_id] = claim.model_copy(
            update={"submission_idempotency_key": key, "submission_pending_at": at}
        )
        return True

    def update(self, claim: Claim) -> Claim:
        if claim.id not in self._claims:
            msg = f"claim {claim.id!r} not found for update"
            raise LookupError(msg)
        updated = claim.model_copy(update={"updated_at": utc_now()}, deep=True)
        self._claims[claim.id] = updated
        return updated


def _newest_first(claim: Claim) -> tuple[float, str]:
    return (-claim.created_at.timestamp(), claim.id)


def _oldest_first(claim: Claim) -> tuple[float, str]:
    return (claim.created_at.timestamp(), claim.id)
