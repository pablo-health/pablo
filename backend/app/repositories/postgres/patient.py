# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""PostgreSQL patient repository implementation.

Every access-bounded method delegates to the schema-local
``has_patient_access(patient_id, user_id)`` SQL function (or its join-
through-``patient_clinicians`` equivalent for queries that already
need a join). Patient ownership lives in ``patient_clinicians``, not
on a column of the patient row — see migration ``9dea1edf7fe0``.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import String, Uuid, bindparam, delete, func, or_, select, text, tuple_, update

from ...db.models import (
    NoteRow,
    PatientClinicianRow,
    PatientRow,
    TherapySessionRow,
)
from ...models import Patient
from ...models.enums import ClinicianRole
from ...models.patient_facing import PATIENT_SELF_WRITABLE_COLUMNS, PatientFacingPatient
from ...utcnow import utc_now
from ..patient import PatientRepository, PracticeClient
from ._grants import grant_in_force, live_grant
from .patient_clinicians import grant
from .patient_problem import seed_problem_from_free_text

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


_HAS_PATIENT_ACCESS_SQL = text("SELECT has_patient_access(:pid, :uid)").bindparams(
    bindparam("pid", type_=Uuid(as_uuid=False)),
    bindparam("uid", type_=String()),
)

# Unqualified: the tenant search path resolves it to this practice's own.
_PRACTICE_DIRECTORY_SQL = text(
    "SELECT id, first_name, last_name, date_of_birth, email, phone, clinician_ids "
    "FROM practice_client_directory()"
)

#: What :meth:`PostgresPatientRepository.get_for_patient_principal` selects.
#: Named columns rather than the mapped class, so a column added to
#: ``patients`` later is not read by a patient-facing query by default — which
#: is the whole control, since row-level security cannot express it.
PATIENT_FACING_COLUMNS = (
    PatientRow.first_name,
    PatientRow.last_name,
    PatientRow.preferred_name,
    PatientRow.date_of_birth,
    PatientRow.email,
    PatientRow.phone,
    PatientRow.address_line1,
    PatientRow.address_line2,
    PatientRow.city,
    PatientRow.state,
    PatientRow.postal_code,
)


def _is_uuid(value: str) -> bool:
    """True iff ``value`` is a UUID in the canonical lowercase 8-4-4-4-12 hex form.

    ``uuid.UUID`` alone is too lenient: it strips ``urn:uuid:``, braces and
    misplaced hyphens, none of which Postgres's ``uuid`` input accepts, so
    such an id passed a looser check and still raised at the cast (a 500).
    Uppercase casts but reads back lowercase, missing a dict keyed by the
    caller's string. Pablo writes no other form, so anything else is a miss.
    """
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


class PostgresPatientRepository(PatientRepository):
    def __init__(self, session: Session) -> None:
        self._session = session

    def _has_access(self, patient_id: str, user_id: str) -> bool:
        result = self._session.execute(
            _HAS_PATIENT_ACCESS_SQL,
            {"pid": patient_id, "uid": user_id},
        ).scalar()
        return bool(result)

    def get(self, patient_id: str, user_id: str) -> Patient | None:
        """Fetch the patient if it exists, is live, and ``user_id`` has a grant.

        Single-query join through ``patient_clinicians`` so denial is
        indistinguishable from a missing row at the SQL layer (no
        existence oracle).
        """
        # ``patients.id`` is a uuid column; a caller can hand us any raw path
        # segment. Postgres would reject a non-uuid comparison with a DataError
        # (surfacing as a 500) — but a malformed id simply means "no such
        # patient", so short-circuit to a miss before touching the database.
        if not _is_uuid(patient_id):
            return None
        row = (
            self._session.execute(
                select(PatientRow)
                .join(PatientClinicianRow, PatientClinicianRow.patient_id == PatientRow.id)
                .where(
                    PatientRow.id == patient_id,
                    PatientRow.deleted_at.is_(None),
                    *live_grant(user_id),
                )
            )
            .scalars()
            .one_or_none()
        )
        return _row_to_patient(row) if row else None

    def get_for_patient_principal(self, patient_id: str) -> PatientFacingPatient | None:
        """The calling patient's own live chart row, or ``None``.

        No grant join: the patient is the subject, not a clinician with
        access to them. The ``patient_id`` predicate is the isolation, and
        the ``rls_patient_self_read`` policy is the second layer.

        Columns, not the row — ``rls_patient_self_read`` grants this principal
        every column of it, including ``diagnosis``, ``rate_cents`` and
        ``sliding_scale_note``, and no policy can be written that would not.
        The list is :data:`PATIENT_FACING_COLUMNS`, which
        ``test_patient_facing_columns.py`` pins to the decisions recorded in
        ``app.models.patient_facing``.
        """
        if not _is_uuid(patient_id):
            return None
        row = self._session.execute(
            select(*PATIENT_FACING_COLUMNS).where(
                PatientRow.id == patient_id,
                PatientRow.deleted_at.is_(None),
            )
        ).one_or_none()
        if row is None:
            return None
        return PatientFacingPatient(
            first_name=row.first_name,
            last_name=row.last_name,
            preferred_name=row.preferred_name,
            # DB column is native DATE; the API model carries an ISO string.
            date_of_birth=row.date_of_birth.isoformat() if row.date_of_birth else None,
            email=row.email,
            phone=row.phone,
            address_line1=row.address_line1,
            address_line2=row.address_line2,
            city=row.city,
            state=row.state,
            postal_code=row.postal_code,
        )

    def update_contact_for_patient_principal(
        self, patient_id: str, changes: dict[str, str | None]
    ) -> PatientFacingPatient | None:
        """Write the caller's own contact fields; return the row as it now is.

        The counterpart of :meth:`get_for_patient_principal`, and narrow in
        the same two ways. The id comes off the authenticated principal
        rather than the request, so there is no other patient's row to name;
        and ``changes`` is filtered to :data:`PATIENT_SELF_WRITABLE_COLUMNS`
        here as well as by the route's request model, because a repository
        that took whatever dictionary it was handed would put the whole
        allow-list decision in the caller — including callers written later.

        ``rls_patient_self_write`` is the layer underneath: it bounds the
        write to the calling patient's ROW. It has nothing to say about
        columns, which is what this filter is for.
        """
        if not _is_uuid(patient_id):
            return None
        allowed = {
            column: value
            for column, value in changes.items()
            if column in PATIENT_SELF_WRITABLE_COLUMNS
        }
        if allowed:
            self._session.execute(
                update(PatientRow)
                .where(PatientRow.id == patient_id, PatientRow.deleted_at.is_(None))
                .values(**allowed, updated_at=utc_now())
            )
            self._session.flush()
        return self.get_for_patient_principal(patient_id)

    def _live_by_email(self, email: str, user_id: str, limit: int) -> list[PatientRow]:
        return list(
            self._session.execute(
                select(PatientRow)
                .join(PatientClinicianRow, PatientClinicianRow.patient_id == PatientRow.id)
                .where(
                    func.lower(PatientRow.email) == email.lower(),
                    PatientRow.deleted_at.is_(None),
                    PatientRow.status != "pending",
                    *live_grant(user_id),
                )
                .order_by(PatientRow.created_at)
                .limit(limit)
            )
            .scalars()
            .all()
        )

    def find_by_email(self, email: str, user_id: str) -> Patient | None:
        rows = self._live_by_email(email, user_id, limit=1)
        return _row_to_patient(rows[0]) if rows else None

    def find_sole_by_email(self, email: str, user_id: str) -> Patient | None:
        rows = self._live_by_email(email, user_id, limit=2)
        return _row_to_patient(rows[0]) if len(rows) == 1 else None

    def get_last_name(self, patient_id: str, user_id: str) -> str | None:
        """Single-column variant of :meth:`get` — never selects the rest
        of the chart row, so it stays valid under column-scoped grants.

        ``user_id`` may be an audit actor id as recorded, which need not be
        a uuid; such an actor holds no grant, so it resolves to a miss."""
        if not (_is_uuid(patient_id) and _is_uuid(user_id)):
            return None
        last_name: str | None = self._session.scalar(
            select(PatientRow.last_name)
            .join(PatientClinicianRow, PatientClinicianRow.patient_id == PatientRow.id)
            .where(
                PatientRow.id == patient_id,
                PatientRow.deleted_at.is_(None),
                *live_grant(user_id),
            )
        )
        return last_name

    def has_live_grant(self, patient_id: str, user_id: str) -> bool:
        """Whether ``user_id`` holds a non-expired ``patient_clinicians``
        grant on ``patient_id`` — checked directly against the grant table,
        independent of the patient row's ``deleted_at`` and without
        selecting any chart column. Needs only ``patient_clinicians`` SELECT
        (which the cross-tenant review role holds), so the audit reviewer
        can compute its "access was not grant-backed" signal under the
        column-scoped grant. Approximate current-state: a grant revoked
        since the access cannot be recovered (the table keeps no history)."""
        return bool(
            self._session.execute(
                select(PatientClinicianRow.patient_id).where(
                    PatientClinicianRow.patient_id == patient_id,
                    *live_grant(user_id),
                )
            ).first()
        )

    def live_grant_pairs(self, pairs: set[tuple[str, str]]) -> set[tuple[str, str]]:
        # The audit review passes actor ids as recorded, which need not be
        # uuids. A pair with a non-uuid id cannot match a grant, and binding
        # it to the uuid columns would raise, so it is dropped here.
        pairs = {(uid, pid) for (uid, pid) in pairs if _is_uuid(uid) and _is_uuid(pid)}
        if not pairs:
            return set()
        # One query for all (user_id, patient_id) pairs. live_grant pins a
        # single user_id, so only its not-expired half applies here; the tuple
        # IN matches each pair exactly.
        rows = self._session.execute(
            select(PatientClinicianRow.user_id, PatientClinicianRow.patient_id).where(
                tuple_(PatientClinicianRow.user_id, PatientClinicianRow.patient_id).in_(
                    [(uid, pid) for (uid, pid) in pairs]
                ),
                grant_in_force(),
            )
        ).all()
        return {(row.user_id, row.patient_id) for row in rows}

    def get_multiple(self, patient_ids: list[str], user_id: str) -> dict[str, Patient]:
        if not patient_ids:
            return {}
        rows = (
            self._session.execute(
                select(PatientRow)
                .join(PatientClinicianRow, PatientClinicianRow.patient_id == PatientRow.id)
                .where(
                    PatientRow.id.in_(patient_ids),
                    PatientRow.deleted_at.is_(None),
                    *live_grant(user_id),
                )
            )
            .scalars()
            .all()
        )
        return {r.id: _row_to_patient(r) for r in rows}

    def list_by_user(
        self,
        user_id: str,
        search: str | None = None,
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Patient], int]:
        """List patients the user has a grant for, with pagination.

        ``search`` is a case-insensitive substring matched against both
        first and last name (the lower-cased indexed columns), so a name
        fragment or a first name finds the patient without a field toggle.

        The join through ``patient_clinicians`` returns rows where
        ``user_id`` has any non-expired grant — primary, co-treating,
        supervisor, or covering. v1 ships with primary-only grants so
        the result set matches the prior ``user_id``-column semantics.
        """
        rows, total = self._roster_page(user_id, search, page, page_size, include_archived=False)
        return [_row_to_patient(r) for r in rows], total

    def search_with_archived(
        self, user_id: str, search: str, *, page: int = 1, page_size: int = 20
    ) -> tuple[list[tuple[Patient, datetime | None]], int]:
        """Name matches among live and archived patients, each with its ``deleted_at``."""
        rows, total = self._roster_page(user_id, search, page, page_size, include_archived=True)
        return [(_row_to_patient(r), r.deleted_at) for r in rows], total

    def _roster_page(
        self,
        user_id: str,
        search: str | None,
        page: int,
        page_size: int,
        *,
        include_archived: bool,
    ) -> tuple[list[PatientRow], int]:
        stmt = (
            select(PatientRow)
            .join(PatientClinicianRow, PatientClinicianRow.patient_id == PatientRow.id)
            .where(PatientRow.status != "pending", *live_grant(user_id))
        )
        if not include_archived:
            stmt = stmt.where(PatientRow.deleted_at.is_(None))

        if search:
            search_lower = search.lower()
            stmt = stmt.where(
                or_(
                    PatientRow.first_name_lower.contains(search_lower),
                    PatientRow.last_name_lower.contains(search_lower),
                )
            )

        # id breaks name ties, so OFFSET pages agree on the order.
        stmt = stmt.order_by(PatientRow.last_name_lower, PatientRow.first_name_lower, PatientRow.id)

        total = self._session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        offset = (page - 1) * page_size
        rows = self._session.execute(stmt.offset(offset).limit(page_size)).scalars().all()
        return list(rows), total

    def practice_directory(self) -> list[PracticeClient]:
        """Through ``practice_client_directory()``, the one read of ``patients``
        that sees past the grant — see ``app.db.practice_directory``."""
        rows = self._session.execute(_PRACTICE_DIRECTORY_SQL).all()
        return [
            PracticeClient(
                id=str(row.id),
                first_name=row.first_name,
                last_name=row.last_name,
                date_of_birth=row.date_of_birth,
                email=row.email,
                phone=row.phone,
                clinician_ids=tuple(str(uid) for uid in row.clinician_ids),
            )
            for row in rows
        ]

    def create(self, patient: Patient, user_id: str) -> Patient:
        """Create the patient and the primary-clinician grant atomically.

        ``user_id`` becomes the ``role='primary'`` clinician — the
        creator owns the chart. Other grants are written later through
        the same writer (:mod:`.patient_clinicians`).

        The two rows are added and flushed *separately* — not because
        we want two transactions (we don't; both flushes run inside
        the request's single open transaction and commit/rollback
        together via ``DatabaseSessionMiddleware``), but because
        SQLAlchemy's unit-of-work has been observed to skip the
        ``patients`` INSERT when both objects are added before a
        single ``flush()``, emitting only the dependent
        ``patient_clinicians`` INSERT and failing on the FK. Isolating
        the parent flush gives us the canonical ordering: parent INSERT,
        then child INSERT, both inside the same transaction, atomic
        on commit. Documented in [[uow-patient-grant-flush-bug]].
        """
        row = PatientRow()
        _patient_to_row(patient, row)
        self._session.add(row)
        self._session.flush([row])

        grant(self._session, user_id, [patient.id], ClinicianRole.PRIMARY, user_id, utc_now())

        # A client added while a colleague's coverage of this clinician is
        # booked or under way is covered like the rest.
        from ...away.coverage import extend_coverage_to_new_client  # noqa: PLC0415 — cycle

        extend_coverage_to_new_client(self._session, user_id, patient.id, utc_now())

        # A diagnosis that arrives with a new chart starts its problem list;
        # the diagnosis line is then whatever the list derives.
        seed_problem_from_free_text(self._session, patient.id, patient.diagnosis, user_id)
        patient.diagnosis = row.diagnosis
        return patient

    def update(self, patient: Patient) -> Patient:
        """Update a patient row. Access is gated by RLS at the DB layer.

        Does not take ``user_id`` because the caller (a service / route
        handler) has already loaded the patient via ``get()``, which
        enforces the access check. Any path that bypasses ``get()``
        still hits RLS at commit time — fail-closed.
        """
        patient.updated_at = utc_now()
        patient.first_name_lower = patient.first_name.lower()
        patient.last_name_lower = patient.last_name.lower()
        row = self._session.get(PatientRow, patient.id)
        if row is None:
            row = PatientRow()
            self._session.add(row)
        _patient_to_row(patient, row)
        self._session.flush()
        return patient

    def delete(self, patient_id: str, user_id: str) -> bool:
        """Soft-delete the patient and cascade to therapy_sessions + notes.

        Cascade order matches the prior hard-delete:
            therapy_sessions → notes → patients

        Returns False if the row is gone, soft-deleted, or the user has
        no grant — in all three cases the caller's invariant ("nothing
        live visible with this id") is satisfied without further work.
        """
        if not _is_uuid(patient_id):
            return False
        row = self._session.get(PatientRow, patient_id)
        if row is None or row.deleted_at is not None:
            return False
        if not self._has_access(patient_id, user_id):
            return False

        now = utc_now()
        self._session.execute(
            update(TherapySessionRow)
            .where(
                TherapySessionRow.patient_id == patient_id,
                TherapySessionRow.deleted_at.is_(None),
            )
            .values({TherapySessionRow.deleted_at: now})
            .execution_options(synchronize_session=False)
        )
        self._session.execute(
            update(NoteRow)
            .where(
                NoteRow.patient_id == patient_id,
                NoteRow.deleted_at.is_(None),
            )
            .values({NoteRow.deleted_at: now})
            .execution_options(synchronize_session=False)
        )
        row.deleted_at = now
        self._session.flush()
        return True

    def list_archived(
        self, user_id: str, *, page: int = 1, page_size: int = 20
    ) -> tuple[list[tuple[Patient, datetime]], int]:
        """One page of archived (soft-deleted) patients and the total count."""
        stmt = (
            select(PatientRow)
            .join(PatientClinicianRow, PatientClinicianRow.patient_id == PatientRow.id)
            .where(
                PatientRow.deleted_at.isnot(None),
                PatientRow.status != "pending",
                PatientRow.merged_into_id.is_(None),
                *live_grant(user_id),
            )
            .order_by(PatientRow.last_name_lower, PatientRow.first_name_lower, PatientRow.id)
        )
        total = self._session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = (
            self._session.execute(stmt.offset((page - 1) * page_size).limit(page_size))
            .scalars()
            .all()
        )
        return [(_row_to_patient(r), r.deleted_at) for r in rows if r.deleted_at is not None], total

    def restore(
        self, patient_id: str, user_id: str, *, window_days: int | None = None
    ) -> Patient | None:
        """Reverse a soft-delete by clearing ``deleted_at``."""
        if not _is_uuid(patient_id):
            return None
        row = self._session.get(PatientRow, patient_id)
        if row is None or row.deleted_at is None:
            return None
        if not self._has_access(patient_id, user_id):
            return None
        if window_days is not None and row.deleted_at <= utc_now() - timedelta(days=window_days):
            return None

        patient_stamp = row.deleted_at
        # Cascade: only undo rows whose deleted_at matches the patient's
        # tombstone — those are the ones the patient delete cascaded
        # onto. Earlier independent per-row soft-deletes stay tombstoned.
        self._session.execute(
            update(TherapySessionRow)
            .where(
                TherapySessionRow.patient_id == patient_id,
                TherapySessionRow.deleted_at == patient_stamp,
            )
            .values({TherapySessionRow.deleted_at: None})
            .execution_options(synchronize_session=False)
        )
        self._session.execute(
            update(NoteRow)
            .where(
                NoteRow.patient_id == patient_id,
                NoteRow.deleted_at == patient_stamp,
            )
            .values({NoteRow.deleted_at: None})
            .execution_options(synchronize_session=False)
        )
        row.deleted_at = None
        self._session.flush()
        return _row_to_patient(row)

    def close_chart(
        self, patient_id: str, user_id: str, closure_reason: str | None
    ) -> Patient | None:
        """Stamp ``chart_closed_at`` and store the closure reason (THERAPY-hek)."""
        if not _is_uuid(patient_id):
            return None
        row = self._session.get(PatientRow, patient_id)
        if row is None or row.deleted_at is not None:
            return None
        if not self._has_access(patient_id, user_id):
            return None
        now = utc_now()
        row.chart_closed_at = now
        row.chart_closure_reason = closure_reason
        row.updated_at = now
        self._session.flush()
        return _row_to_patient(row)

    def reopen_chart(self, patient_id: str, user_id: str) -> Patient | None:
        """Clear chart closure fields (THERAPY-hek)."""
        if not _is_uuid(patient_id):
            return None
        row = self._session.get(PatientRow, patient_id)
        if row is None or row.deleted_at is not None:
            return None
        if not self._has_access(patient_id, user_id):
            return None
        row.chart_closed_at = None
        row.chart_closure_reason = None
        row.updated_at = utc_now()
        self._session.flush()
        return _row_to_patient(row)

    # ─── Internal — purge cron only (THERAPY-cgy) ──────────────────────
    # Not HTTP-exposed. Bypasses has_patient_access because the cron
    # runs as a system identity that legitimately has no grant on any
    # patient. Callers outside ``backend/app/jobs/`` must not use this.

    def _physical_delete(self, patient_id: str) -> bool:
        row = self._session.get(PatientRow, patient_id)
        if row is None:
            return False
        # Mirror cascade order from soft-delete.
        self._session.execute(
            delete(NoteRow)
            .where(NoteRow.patient_id == patient_id)
            .execution_options(synchronize_session=False)
        )
        self._session.execute(
            delete(TherapySessionRow)
            .where(TherapySessionRow.patient_id == patient_id)
            .execution_options(synchronize_session=False)
        )
        # patient_clinicians has ON DELETE CASCADE so grants are removed
        # automatically when the patient row goes.
        self._session.delete(row)
        self._session.flush()
        return True


def _row_to_patient(row: PatientRow) -> Patient:
    return Patient(
        id=row.id,
        first_name=row.first_name,
        last_name=row.last_name,
        created_at=row.created_at,
        updated_at=row.updated_at,
        first_name_lower=row.first_name_lower,
        last_name_lower=row.last_name_lower,
        session_count=row.session_count,
        email=row.email,
        phone=row.phone,
        status=row.status,
        # DB column is native DATE; the API model carries an ISO string.
        date_of_birth=row.date_of_birth.isoformat() if row.date_of_birth else None,
        diagnosis=row.diagnosis,
        allergy_status=row.allergy_status,
        allergies=list(row.allergies or []),
        last_session_date=row.last_session_date,
        next_session_date=row.next_session_date,
        chart_closed_at=row.chart_closed_at,
        chart_closure_reason=row.chart_closure_reason,
        rate_cents=row.rate_cents,
        sliding_scale_note=row.sliding_scale_note,
        superbill_includes_diagnosis=row.superbill_includes_diagnosis,
        pays_without_insurance=row.pays_without_insurance,
        origin=row.origin,
        address_line1=row.address_line1,
        address_line2=row.address_line2,
        city=row.city,
        state=row.state,
        postal_code=row.postal_code,
        sex=row.sex,
        preferred_name=row.preferred_name,
        pronouns=row.pronouns,
        emergency_contact=row.emergency_contact,
    )


def _patient_to_row(patient: Patient, row: PatientRow) -> None:
    row.id = patient.id
    row.first_name = patient.first_name
    row.last_name = patient.last_name
    row.first_name_lower = patient.first_name_lower
    row.last_name_lower = patient.last_name_lower
    row.email = patient.email
    row.phone = patient.phone
    row.status = patient.status
    # ISO string (or "" / None) from the API -> native DATE (or NULL).
    row.date_of_birth = date.fromisoformat(patient.date_of_birth) if patient.date_of_birth else None
    # ``diagnosis`` is not written here: it is derived from the problem list
    # (``PatientProblemRepository.sync_patient_diagnosis``).
    row.allergy_status = patient.allergy_status
    row.allergies = patient.allergies
    row.session_count = patient.session_count
    row.last_session_date = patient.last_session_date
    row.next_session_date = patient.next_session_date
    row.chart_closed_at = patient.chart_closed_at
    row.chart_closure_reason = patient.chart_closure_reason
    row.rate_cents = patient.rate_cents
    row.sliding_scale_note = patient.sliding_scale_note
    row.superbill_includes_diagnosis = patient.superbill_includes_diagnosis
    row.pays_without_insurance = patient.pays_without_insurance
    row.origin = patient.origin
    row.address_line1 = patient.address_line1
    row.address_line2 = patient.address_line2
    row.city = patient.city
    row.state = patient.state
    row.postal_code = patient.postal_code
    row.sex = patient.sex
    row.preferred_name = patient.preferred_name
    row.pronouns = patient.pronouns
    row.emergency_contact = patient.emergency_contact
    row.created_at = patient.created_at
    row.updated_at = patient.updated_at
