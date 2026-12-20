# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""PostgreSQL audit log repository."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import distinct, func, literal, select, text, tuple_

from ...db.models import AuditLogRow, PatientClinicianRow
from ...models.audit import ACTOR_TYPE_CLINICIAN, ACTOR_TYPE_PATIENT
from ...models.enums import ClinicianRole
from ..audit import (
    DEFAULT_BASELINE_DAYS,
    MIN_USER_BASELINE_DAYS,
    AuditRepository,
    _assert_phi_free,
    review_window,
)
from ._grants import grant_in_force

#: The ``changes`` keys a row written under a covering grant carries. Kept in
#: step with ``app.away.coverage`` and the ``rls_audit_coverage_read`` policy,
#: which reads the second.
GRANT_ROLE_KEY = "grant_role"
COVERAGE_PERIOD_KEY = "coverage_period_id"
#: Coverage's own rows (accepted, granted, ended) record the coverage; they
#: are not something done under it.
_COVERAGE_ACTION_PREFIX = "coverage_"


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


if TYPE_CHECKING:
    from sqlalchemy import Select
    from sqlalchemy.orm import Session

    from ...models.audit import AuditCursor, AuditLogEntry


class PostgresAuditRepository(AuditRepository):
    """Postgres-backed audit log repository.

    Writes through `append()`; never mutates or deletes. Row lifecycle is
    handled by a separate retention job that deletes rows where
    expires_at < now() (7y retention per AUDIT_LOG_RETENTION_DAYS).
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def earliest_create_for_patients(self, patient_ids: set[str]) -> dict[str, datetime | None]:
        out: dict[str, datetime | None] = dict.fromkeys(patient_ids)
        if not patient_ids:
            return out
        rows = self._session.execute(
            select(AuditLogRow.patient_id, func.min(AuditLogRow.timestamp))
            .where(
                AuditLogRow.action == "patient_created",
                AuditLogRow.patient_id.in_(patient_ids),
            )
            .group_by(AuditLogRow.patient_id)
        ).all()
        for patient_id, earliest in rows:
            out[patient_id] = earliest
        return out

    def list_for_user(
        self,
        user_id: str,
        since: datetime | None = None,
        limit: int = 100,
        before: AuditCursor | None = None,
    ) -> list[AuditLogEntry]:
        query = select(AuditLogRow).where(AuditLogRow.user_id == user_id)
        if since is not None:
            query = query.where(AuditLogRow.timestamp > since)
        return self._newest_first(query, limit, before)

    def list_for_patient(
        self,
        patient_id: str,
        limit: int = 100,
        before: AuditCursor | None = None,
    ) -> list[AuditLogEntry]:
        # No actor filter: whose rows come back is the row policy's call. An
        # actor reads their own; the practice owner also reads every row about
        # a client they have access to.
        query = select(AuditLogRow).where(AuditLogRow.patient_id == patient_id)
        return self._newest_first(query, limit, before)

    def _newest_first(
        self, query: Select[tuple[AuditLogRow]], limit: int, before: AuditCursor | None
    ) -> list[AuditLogEntry]:
        if before is not None:
            # Row-value comparison, so the id breaks ties inside one
            # timestamp rather than a page boundary dropping rows that
            # share it.
            query = query.where(
                tuple_(AuditLogRow.timestamp, AuditLogRow.id)
                < tuple_(
                    literal(before.timestamp, type_=AuditLogRow.timestamp.type),
                    literal(before.entry_id, type_=AuditLogRow.id.type),
                )
            )
        query = query.order_by(AuditLogRow.timestamp.desc(), AuditLogRow.id.desc()).limit(limit)

        return [_row_to_entry(row) for row in self._session.execute(query).scalars().all()]

    def lock_and_check_sign_in(self, user_id: str, sign_in: str, since: datetime) -> bool:
        """Whether a ``signed_in`` row for this sign-in exists, holding a lock on it.

        ``sign_in`` is the opaque per-sign-in id stored in the row's ``changes``.
        The transaction-scoped advisory lock serializes two first requests of
        the same sign-in racing on different workers: the second waits until
        the first commits, then finds its row. ``since`` (the sign-in time,
        less a margin) only narrows the scan.
        """
        self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"signed_in:{sign_in}"},
        )
        found = self._session.execute(
            select(AuditLogRow.id)
            .where(
                AuditLogRow.user_id == user_id,
                AuditLogRow.action == "signed_in",
                AuditLogRow.timestamp >= since,
                AuditLogRow.changes["sign_in"].astext == sign_in,
            )
            .limit(1)
        ).first()
        return found is not None

    def append(self, entry: AuditLogEntry) -> None:
        self._note_coverage([entry])
        self._session.add(_entry_to_row(entry))
        self._session.flush()

    def append_many(self, entries: list[AuditLogEntry]) -> None:
        self._note_coverage(entries)
        # One flush for the lot: SQLAlchemy batches same-table inserts into
        # a single executemany, so a list view's rows cost one round-trip.
        self._session.add_all([_entry_to_row(e) for e in entries])
        self._session.flush()

    def _note_coverage(self, entries: list[AuditLogEntry]) -> None:
        """Mark each clinician's row on a client they reach only by covering.

        The row's ``changes`` gains the grant's role and the away period it
        covers, which is how the clinician back from that period reads what
        was done on their clients (``app.away.coverage.coverage_activity``).
        One query for the lot, on the actor's own grants: under row-level
        security a session sees only the grants of the clinician it is
        armed as, which for every clinician row is the actor.
        """
        candidates = [
            entry
            for entry in entries
            if entry.patient_id
            and entry.actor_type == ACTOR_TYPE_CLINICIAN
            and not entry.action.startswith(_COVERAGE_ACTION_PREFIX)
            and not (entry.changes and COVERAGE_PERIOD_KEY in entry.changes)
            and _is_uuid(entry.user_id)
        ]
        if not candidates:
            return
        pairs = {(entry.user_id, entry.patient_id) for entry in candidates}
        rows = self._session.execute(
            select(
                PatientClinicianRow.user_id,
                PatientClinicianRow.patient_id,
                PatientClinicianRow.away_period_id,
            ).where(
                PatientClinicianRow.role == ClinicianRole.COVERING.value,
                PatientClinicianRow.away_period_id.is_not(None),
                tuple_(PatientClinicianRow.user_id, PatientClinicianRow.patient_id).in_(pairs),
                grant_in_force(),
            )
        ).all()
        covering = {(str(r.user_id), str(r.patient_id)): str(r.away_period_id) for r in rows}
        for entry in candidates:
            period_id = covering.get((entry.user_id, str(entry.patient_id)))
            if period_id is not None:
                entry.changes = {
                    **(entry.changes or {}),
                    GRANT_ROLE_KEY: ClinicianRole.COVERING.value,
                    COVERAGE_PERIOD_KEY: period_id,
                }

    def metadata_for_review(
        self,
        window_hours: int = 24,
        baseline_days: int = DEFAULT_BASELINE_DAYS,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[dict]:
        window_start, now = review_window(window_hours, since, until)
        baseline_start = now - timedelta(days=baseline_days)
        min_baseline_cutoff = now - timedelta(days=MIN_USER_BASELINE_DAYS)

        # Patient-actor rows are excluded from all three queries below.
        # This surface reviews CLINICIAN access — "who looked at a chart
        # they had no business in" — and it derives that from ``user_id``
        # alone, with no notion of what kind of principal that id names.
        # A patient acting on their own record writes a row whose
        # ``user_id`` is their own patient id, so without this predicate
        # the review treats the patient as a user who accessed a patient,
        # and a self-action pairs them with themselves: a pair no
        # clinician baseline has ever seen, which is exactly what
        # ``is_novel_user_patient`` means. A patient reading their own
        # chart would surface as novel clinician access.
        #
        # RLS keeps those rows out of a clinician's session today, so the
        # surface is correct in production for a reason unrelated to this
        # query being right. Excluding them here makes it true of the
        # query rather than of the caller's connection.
        not_patient_actor = AuditLogRow.actor_type != ACTOR_TYPE_PATIENT

        window_rows = (
            self._session.execute(
                select(AuditLogRow)
                .where(
                    AuditLogRow.timestamp >= window_start,
                    AuditLogRow.timestamp < now,
                    not_patient_actor,
                )
                .order_by(AuditLogRow.timestamp.asc())
            )
            .scalars()
            .all()
        )

        # Users whose earliest audit activity predates MIN_USER_BASELINE_DAYS.
        # Only these users get novelty checks — protects first-week users,
        # returning-from-long-absence users, and brand-new installs from
        # spurious flags against a thin baseline.
        users_with_sufficient_baseline = {
            row[0]
            for row in self._session.execute(
                select(AuditLogRow.user_id)
                .where(not_patient_actor)
                .group_by(AuditLogRow.user_id)
                .having(func.min(AuditLogRow.timestamp) < min_baseline_cutoff)
            ).all()
        }

        # Distinct (user, patient) pairs seen in the baseline window. None of
        # this is PHI; IDs only.
        known_user_patient = set(
            self._session.execute(
                select(distinct(AuditLogRow.user_id), AuditLogRow.patient_id).where(
                    AuditLogRow.timestamp >= baseline_start,
                    AuditLogRow.timestamp < window_start,
                    AuditLogRow.patient_id.is_not(None),
                    not_patient_actor,
                )
            ).all()
        )

        # Same-window creates suppress novelty (user just made the patient).
        created_in_window = {
            (r.user_id, r.patient_id)
            for r in window_rows
            if r.action == "patient_created" and r.patient_id
        }

        out = []
        for row in window_rows:
            entry = _row_to_dict(row)
            entry["is_novel_user_patient"] = bool(
                row.patient_id
                and row.user_id in users_with_sufficient_baseline
                and (row.user_id, row.patient_id) not in known_user_patient
                and (row.user_id, row.patient_id) not in created_in_window
            )
            out.append(entry)

        _assert_phi_free(out)
        return out


def _entry_to_row(entry: AuditLogEntry) -> AuditLogRow:
    return AuditLogRow(
        id=entry.id,
        timestamp=datetime.fromisoformat(entry.timestamp),
        expires_at=datetime.fromisoformat(entry.expires_at),
        user_id=entry.user_id,
        actor_type=entry.actor_type,
        actor_component=entry.actor_component,
        via=entry.via,
        action=entry.action,
        resource_type=entry.resource_type,
        resource_id=entry.resource_id,
        patient_id=entry.patient_id,
        session_id=entry.session_id,
        ip_address=entry.ip_address,
        user_agent=entry.user_agent,
        changes=entry.changes,
    )


def _row_to_entry(row: AuditLogRow) -> AuditLogEntry:
    from ...models.audit import AuditLogEntry  # noqa: PLC0415

    return AuditLogEntry(
        id=row.id,
        timestamp=row.timestamp.isoformat().replace("+00:00", "Z"),
        expires_at=row.expires_at.isoformat().replace("+00:00", "Z"),
        user_id=row.user_id,
        actor_type=row.actor_type,
        actor_component=row.actor_component,
        via=row.via,
        action=row.action,
        resource_type=row.resource_type,
        resource_id=row.resource_id,
        patient_id=row.patient_id,
        session_id=row.session_id,
        ip_address=row.ip_address,
        user_agent=row.user_agent,
        changes=row.changes,
    )


def _row_to_dict(row: AuditLogRow) -> dict:
    return {
        "id": row.id,
        "timestamp": row.timestamp.isoformat().replace("+00:00", "Z"),
        "user_id": row.user_id,
        "action": row.action,
        "resource_type": row.resource_type,
        "resource_id": row.resource_id,
        "patient_id": row.patient_id,
        "session_id": row.session_id,
        "ip_address": row.ip_address,
        "user_agent": row.user_agent,
        "changes": row.changes,
    }
