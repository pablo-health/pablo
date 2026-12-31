# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""PostgreSQL implementation of the claim repository.

Every query runs on the request's tenant-scoped session. The per-client
boundary on both ``claims`` and ``claim_lines`` is the ``has_patient_access``
row policy, which is why no access predicate is written here — the
database enforces it, and a second copy beside it would only drift.

The two snapshot columns are JSON; the typed snapshot models serialise to
and from them at this boundary and nowhere else.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select, text, update

from ...db.models import ClaimLineRow, ClaimRow
from ...models.claims import (
    ACCEPTED_STATES,
    BillingSnapshot,
    Claim,
    ClaimLine,
    SubmissionFinding,
    SubscriberSnapshot,
)
from ...utcnow import utc_now
from ..claims import ClaimRepository
from .patient import _is_uuid

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator
    from datetime import date, datetime

    from sqlalchemy.orm import Session

#: How many joined rows the server sends at a time when a period export is
#: draining the table. Big enough that the round trips disappear, small
#: enough that the buffer stays a rounding error against a year of claims.
STREAM_BATCH = 500

_HEADER_FIELDS = (
    "control_number",
    "patient_id",
    "coverage_id",
    "payer_id",
    "state",
    "frequency_code",
    "parent_claim_id",
    "total_charge_cents",
    "total_paid_cents",
    "diagnosis_codes",
    "place_of_service",
    "submitted_at",
    "payer_accepted_at",
    "adjudicated_at",
    "vendor_claim_id",
    "payer_claim_number",
    "submission_idempotency_key",
    "submission_pending_at",
    "last_receipt_at",
    "status_checked_at",
)

#: Header fields that may change after the claim is built.
_MUTABLE_HEADER_FIELDS = (
    "state",
    "total_paid_cents",
    "submitted_at",
    "payer_accepted_at",
    "adjudicated_at",
    "vendor_claim_id",
    "payer_claim_number",
    "submission_idempotency_key",
    "submission_pending_at",
    "last_receipt_at",
    "status_checked_at",
)

_LINE_FIELDS = (
    "claim_id",
    "patient_id",
    "appointment_id",
    "line_number",
    "line_control_number",
    "service_date",
    "cpt",
    "modifiers",
    "units",
    "charge_cents",
    "dx_pointers",
    "telehealth",
    "allowed_cents",
    "paid_cents",
    "patient_resp_cents",
    "adjustments",
)

#: Line fields remittance posting writes back.
_MUTABLE_LINE_FIELDS = ("allowed_cents", "paid_cents", "patient_resp_cents", "adjustments")


def _to_line(row: ClaimLineRow) -> ClaimLine:
    return ClaimLine(
        id=row.id,
        created_at=row.created_at,
        **{name: getattr(row, name) for name in _LINE_FIELDS},
    )


def _to_claim(row: ClaimRow, lines: list[ClaimLineRow]) -> Claim:
    return Claim(
        id=row.id,
        billing_snapshot=BillingSnapshot.model_validate(row.billing_snapshot),
        subscriber_snapshot=SubscriberSnapshot.model_validate(row.subscriber_snapshot),
        submission_findings=[
            SubmissionFinding.model_validate(finding) for finding in row.submission_findings or []
        ],
        created_at=row.created_at,
        updated_at=row.updated_at,
        lines=[_to_line(line) for line in sorted(lines, key=lambda line: line.line_number)],
        **{name: getattr(row, name) for name in _HEADER_FIELDS},
    )


class PostgresClaimRepository(ClaimRepository):
    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, claim_id: str) -> Claim | None:
        row = self._session.get(ClaimRow, claim_id)
        if row is None:
            return None
        return _to_claim(row, self._lines_for([row.id]).get(row.id, []))

    def get_many(self, claim_ids: Collection[str]) -> list[Claim]:
        ids = list(set(claim_ids))
        if not ids:
            return []
        rows = self._session.execute(select(ClaimRow).where(ClaimRow.id.in_(ids))).scalars().all()
        lines = self._lines_for([row.id for row in rows])
        return [_to_claim(row, lines.get(row.id, [])) for row in rows]

    def get_by_control_number(self, control_number: str) -> Claim | None:
        row = self._session.execute(
            select(ClaimRow).where(func.upper(ClaimRow.control_number) == control_number.upper())
        ).scalar_one_or_none()
        if row is None:
            return None
        return _to_claim(row, self._lines_for([row.id]).get(row.id, []))

    def list_by_patient(self, patient_id: str) -> list[Claim]:
        rows = (
            self._session.execute(
                select(ClaimRow)
                .where(ClaimRow.patient_id == patient_id)
                .order_by(ClaimRow.created_at.desc(), ClaimRow.id)
            )
            .scalars()
            .all()
        )
        lines = self._lines_for([row.id for row in rows])
        return [_to_claim(row, lines.get(row.id, [])) for row in rows]

    def list_by_state(
        self, states: Collection[str], *, limit: int, newest_first: bool = False
    ) -> list[Claim]:
        order = ClaimRow.created_at.desc() if newest_first else ClaimRow.created_at
        rows = (
            self._session.execute(
                select(ClaimRow)
                .where(ClaimRow.state.in_(list(states)))
                .order_by(order, ClaimRow.id)
                .limit(limit)
            )
            .scalars()
            .all()
        )
        lines = self._lines_for([row.id for row in rows])
        return [_to_claim(row, lines.get(row.id, [])) for row in rows]

    def list_for_export(self, from_date: date, to_date: date) -> list[Claim]:
        dated_in_range = select(ClaimLineRow.claim_id).where(
            ClaimLineRow.service_date >= from_date, ClaimLineRow.service_date <= to_date
        )
        rows = (
            self._session.execute(
                select(ClaimRow)
                .where(ClaimRow.state != "draft", ClaimRow.id.in_(dated_in_range))
                .order_by(ClaimRow.created_at, ClaimRow.id)
            )
            .scalars()
            .all()
        )
        lines = self._lines_for([row.id for row in rows])
        return [_to_claim(row, lines.get(row.id, [])) for row in rows]

    def iter_for_period(self, from_date: date, to_date: date) -> Iterator[Claim]:
        """:meth:`list_for_export`'s selection, streamed a claim at a time.

        One join ordered by claim and then by line number, drained in batches,
        with the consecutive lines of each claim gathered as they go by. Only
        the claim currently being assembled is held, so memory is flat in the
        size of the window rather than linear.
        """
        dated_in_range = select(ClaimLineRow.claim_id).where(
            ClaimLineRow.service_date >= from_date, ClaimLineRow.service_date <= to_date
        )
        stream = self._session.execute(
            select(ClaimRow, ClaimLineRow)
            .join(ClaimLineRow, ClaimLineRow.claim_id == ClaimRow.id)
            .where(ClaimRow.state != "draft", ClaimRow.id.in_(dated_in_range))
            .order_by(ClaimRow.created_at, ClaimRow.id, ClaimLineRow.line_number)
            .execution_options(yield_per=STREAM_BATCH),
        )
        current: ClaimRow | None = None
        lines: list[ClaimLineRow] = []
        for row, line in stream:
            if current is not None and row.id != current.id:
                yield _to_claim(current, lines)
                lines = []
            current = row
            lines.append(line)
        if current is not None:
            yield _to_claim(current, lines)

    def list_all(
        self,
        *,
        state: str | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> list[Claim]:
        query = select(ClaimRow)
        if state is not None:
            query = query.where(ClaimRow.state == state)
        if from_date is not None or to_date is not None:
            dated_in_range = select(ClaimLineRow.claim_id)
            if from_date is not None:
                dated_in_range = dated_in_range.where(ClaimLineRow.service_date >= from_date)
            if to_date is not None:
                dated_in_range = dated_in_range.where(ClaimLineRow.service_date <= to_date)
            query = query.where(ClaimRow.id.in_(dated_in_range))
        rows = (
            self._session.execute(query.order_by(ClaimRow.created_at.desc(), ClaimRow.id))
            .scalars()
            .all()
        )
        lines = self._lines_for([row.id for row in rows])
        return [_to_claim(row, lines.get(row.id, [])) for row in rows]

    def any_accepted_for_payer(self, payer_id: str) -> bool:
        # EXISTS rather than a count or a fetch: the question is whether there
        # is one, and this runs once per claim the outbox is about to file.
        return (
            self._session.execute(
                select(ClaimRow.id)
                .where(ClaimRow.payer_id == payer_id, ClaimRow.state.in_(ACCEPTED_STATES))
                .limit(1)
            ).first()
            is not None
        )

    def latest_by_appointment(self, appointment_ids: list[str]) -> dict[str, Claim]:
        # A malformed id names no visit; left in, Postgres's uuid cast fails the whole read.
        appointment_ids = [visit for visit in appointment_ids if _is_uuid(visit)]
        if not appointment_ids:
            return {}
        pairs = self._session.execute(
            select(ClaimRow, ClaimLineRow.appointment_id)
            .join(ClaimLineRow, ClaimLineRow.claim_id == ClaimRow.id)
            .where(ClaimLineRow.appointment_id.in_(appointment_ids))
            .order_by(ClaimRow.created_at.desc(), ClaimRow.id)
        ).all()
        newest_rows: dict[str, ClaimRow] = {}
        for row, appointment_id in pairs:
            if appointment_id is not None and appointment_id not in newest_rows:
                newest_rows[appointment_id] = row
        lines = self._lines_for(list({row.id for row in newest_rows.values()}))
        return {
            appointment_id: _to_claim(row, lines.get(row.id, []))
            for appointment_id, row in newest_rows.items()
        }

    def create(self, claim: Claim) -> Claim:
        row = ClaimRow(
            id=claim.id,
            billing_snapshot=claim.billing_snapshot.model_dump(mode="json"),
            subscriber_snapshot=claim.subscriber_snapshot.model_dump(mode="json"),
            created_at=claim.created_at,
            updated_at=claim.updated_at,
            **{name: getattr(claim, name) for name in _HEADER_FIELDS},
        )
        self._session.add(row)
        # No ORM relationship ties the two tables, so nothing tells the unit
        # of work the header must land first; flush it before the lines.
        self._session.flush()
        line_rows = [
            ClaimLineRow(
                id=line.id,
                created_at=line.created_at,
                **{name: getattr(line, name) for name in _LINE_FIELDS},
            )
            for line in claim.lines
        ]
        self._session.add_all(line_rows)
        self._session.flush()
        return _to_claim(row, line_rows)

    def mark_pending(self, claim_id: str, *, key: str, at: datetime) -> bool:
        # One conditional UPDATE: a second pass blocks on the row lock, then
        # re-reads the WHERE clause and matches nothing.
        won = self._session.execute(
            update(ClaimRow)
            .where(
                ClaimRow.id == claim_id,
                ClaimRow.state == "validated",
                ClaimRow.submission_pending_at.is_(None),
            )
            .values(submission_idempotency_key=key, submission_pending_at=at, updated_at=utc_now())
            .returning(ClaimRow.patient_id)
        ).scalar_one_or_none()
        if won is not None:
            # A claim went out for a merged client: that merge can no longer be undone.
            self._session.execute(
                text(
                    "UPDATE client_merges SET undo_closed_at = now(),"
                    " undo_closed_reason = 'claim_submitted' WHERE survivor_id = CAST(:p AS uuid)"
                    " AND state = 'done' AND undo_closed_at IS NULL"
                ),
                {"p": won},
            )
        return won is not None

    def update(self, claim: Claim) -> Claim:
        row = self._session.get(ClaimRow, claim.id)
        if row is None:
            msg = f"claim {claim.id!r} not found for update"
            raise LookupError(msg)
        for name in _MUTABLE_HEADER_FIELDS:
            setattr(row, name, getattr(claim, name))
        row.submission_findings = (
            [finding.model_dump(mode="json") for finding in claim.submission_findings]
            if claim.submission_findings
            else None
        )
        row.updated_at = utc_now()

        line_rows = self._lines_for([claim.id]).get(claim.id, [])
        by_id = {line.id: line for line in claim.lines}
        for line_row in line_rows:
            line = by_id.get(line_row.id)
            if line is None:
                continue
            for name in _MUTABLE_LINE_FIELDS:
                setattr(line_row, name, getattr(line, name))
        self._session.flush()
        return _to_claim(row, line_rows)

    def _lines_for(self, claim_ids: list[str]) -> dict[str, list[ClaimLineRow]]:
        if not claim_ids:
            return {}
        rows = (
            self._session.execute(
                select(ClaimLineRow)
                .where(ClaimLineRow.claim_id.in_(claim_ids))
                .order_by(ClaimLineRow.claim_id, ClaimLineRow.line_number)
            )
            .scalars()
            .all()
        )
        grouped: dict[str, list[ClaimLineRow]] = {}
        for row in rows:
            grouped.setdefault(row.claim_id, []).append(row)
        return grouped
