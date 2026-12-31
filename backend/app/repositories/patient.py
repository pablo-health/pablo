# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Patient repository implementations."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from ..models.patient_facing import PATIENT_SELF_WRITABLE_COLUMNS, PatientFacingPatient
from ..utcnow import utc_now
from .session import InMemoryTherapySessionRepository, TherapySessionRepository

if TYPE_CHECKING:
    from ..models import Patient


@dataclass(frozen=True)
class PracticeClient:
    """One live chart in the practice, as the patient matcher sees it.

    The whole of what ``practice_client_directory()`` returns: enough to
    recognise a client and say who sees them, and nothing else.
    """

    id: str
    first_name: str
    last_name: str
    date_of_birth: date | None
    email: str | None
    phone: str | None
    clinician_ids: tuple[str, ...]


class PatientRepository(ABC):
    """Abstract base class for patient data access."""

    @abstractmethod
    def get(self, patient_id: str, user_id: str) -> Patient | None:
        """Get patient by ID, ensuring it belongs to the user."""
        pass

    @abstractmethod
    def get_multiple(self, patient_ids: list[str], user_id: str) -> dict[str, Patient]:
        """Get multiple patients by IDs, ensuring they belong to the user."""
        pass

    @abstractmethod
    def get_for_patient_principal(self, patient_id: str) -> PatientFacingPatient | None:
        """The patient's own chart row, read as the patient.

        No ``user_id``, because the reader is the subject: a patient holds
        no ``patient_clinicians`` grant, so :meth:`get` would refuse them
        their own record. The id comes off the authenticated principal
        rather than the request, and the ``app.current_patient_id`` policy
        on ``patients`` backs that up underneath.

        Narrower than :meth:`get`, and the type says so. That policy grants
        this principal their whole row, and row-level security has no column
        granularity — so ``diagnosis``, ``rate_cents`` and
        ``sliding_scale_note`` are all readable here at the database layer.
        Returning :class:`Patient` would leave them one attribute access from a
        response; returning :class:`PatientFacingPatient` means they were never
        read. What it does and does not carry is recorded column by column in
        ``app.models.patient_facing``.
        """

    @abstractmethod
    def update_contact_for_patient_principal(
        self, patient_id: str, changes: dict[str, str | None]
    ) -> PatientFacingPatient | None:
        """Change the caller's own contact fields; return the row as it now is.

        No ``user_id``, for the same reason as
        :meth:`get_for_patient_principal`: the writer is the subject. The id
        comes off the authenticated principal rather than the request, and
        ``rls_patient_self_write`` on ``patients`` backs that up underneath.

        ``changes`` is filtered to the columns in
        ``PATIENT_SELF_WRITABLE_COLUMNS`` — contact details and
        ``preferred_name``. Anything else in the dictionary is ignored rather
        than written, so a caller cannot widen the allow-list by passing a
        wider dictionary. Row-level security cannot express that bound; this
        is where it is expressed.

        Returns ``None`` when there is no live row to write, which for a
        principal resolved off a live session means the chart was deleted
        underneath them.
        """

    def get_last_name(self, patient_id: str, user_id: str) -> str | None:
        """Last name only, same access gate as :meth:`get`.

        For callers that need a single demographic field (the audit
        reviewer's name-overlap check) — backends can answer this
        without materialising the full chart row. Default delegates
        to ``get``.
        """
        patient = self.get(patient_id, user_id)
        return patient.last_name if patient else None

    def has_live_grant(self, patient_id: str, user_id: str) -> bool:
        """Whether ``user_id`` currently holds a non-expired clinician grant
        on ``patient_id`` — independent of whether the patient row is live.

        Unlike :meth:`get`, this answers the *authorization* question
        ("is this user allowed to open this chart right now?") without
        conflating it with patient existence: a soft-deleted patient with
        a live grant still returns True. Used by the audit reviewer to
        flag accesses that are not grant-backed (approximate, current-
        state — ``patient_clinicians`` keeps no history, so a grant that
        existed at access time but has since been revoked cannot be
        recovered here). Default delegates to ``get``'s gate, which is
        exact for backends without soft-delete.
        """
        return self.get(patient_id, user_id) is not None

    def live_grant_pairs(self, pairs: set[tuple[str, str]]) -> set[tuple[str, str]]:
        """Batch form of :meth:`has_live_grant` — return the ``(user_id,
        patient_id)`` pairs (from ``pairs``) that currently have a live grant.

        Default checks each pair individually; the Postgres backend overrides
        this with a single query so the audit reviewer's grant check doesn't
        issue one query per distinct access pair.
        """
        return {(uid, pid) for (uid, pid) in pairs if self.has_live_grant(pid, uid)}

    @abstractmethod
    def find_by_email(self, email: str, user_id: str) -> Patient | None:
        """First live patient of ``user_id`` with this email (case-insensitive).

        Used by public booking to reuse an existing chart instead of
        creating a duplicate when a known client books again. ``None``
        when no match.
        """

    @abstractmethod
    def find_sole_by_email(self, email: str, user_id: str) -> Patient | None:
        """The one live patient of ``user_id`` with this email, or ``None``.

        ``None`` when two or more share the address: a caller that would
        attach something to the match must not guess which.
        """

    @abstractmethod
    def list_by_user(
        self,
        user_id: str,
        search: str | None = None,
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Patient], int]:
        """List patients for a user with pagination.

        ``search`` is a case-insensitive substring matched against both
        first and last name. Returns (paginated_patients, total_count).
        """
        pass

    @abstractmethod
    def search_with_archived(
        self, user_id: str, search: str, *, page: int = 1, page_size: int = 20
    ) -> tuple[list[tuple[Patient, datetime | None]], int]:
        """``list_by_user``'s name search, archived patients included.

        Returns ``(patient, deleted_at)`` pairs; ``deleted_at`` is ``None``
        for a live patient. Same grants, order and paging as ``list_by_user``.
        """

    @abstractmethod
    def practice_directory(self) -> list[PracticeClient]:
        """Every live chart in the practice, whoever holds a grant on it.

        For matching an outside record to a chart, and for nothing else: a
        client belongs to the practice, so a colleague's client must be
        recognised rather than made into a second chart. What a clinician
        without a grant may learn from it is the caller's to limit.
        """

    @abstractmethod
    def create(self, patient: Patient, user_id: str) -> Patient:
        """Create a new patient.

        ``user_id`` becomes the patient's ``role='primary'`` clinician
        in ``patient_clinicians`` — the creator owns the chart. Splitting
        the access grant onto a separate method would let a caller
        forget it, so the create path inserts both rows atomically.
        """
        pass

    @abstractmethod
    def update(self, patient: Patient) -> Patient:
        """Update an existing patient.

        Access is gated by RLS at the DB layer; callers always reach
        this method after a ``get()`` that already passed the access
        check.
        """
        pass

    @abstractmethod
    def delete(self, patient_id: str, user_id: str) -> bool:
        """Delete a patient and cascade to sessions. Returns True if deleted."""
        pass

    @abstractmethod
    def list_archived(
        self, user_id: str, *, page: int = 1, page_size: int = 20
    ) -> tuple[list[tuple[Patient, datetime]], int]:
        """One page of archived (soft-deleted) patients and the total count.

        Returns ``(patient, deleted_at)`` pairs, sorted by name, for every
        soft-deleted patient the caller may see. The hard-purge cron removes
        an archived row only once it has been archived longer than
        ``AUDIT_LOG_RETENTION_DAYS``.
        ``deleted_at`` is returned out-of-band because it does not live on the
        ``Patient`` dataclass.
        """
        pass

    @abstractmethod
    def restore(
        self, patient_id: str, user_id: str, *, window_days: int | None = None
    ) -> Patient | None:
        """Undo a soft-delete by clearing ``deleted_at``.

        Returns the restored ``Patient``, or ``None`` if the patient is not
        soft-deleted, not owned by ``user_id``, or (when ``window_days`` is
        given) was deleted ``window_days`` or more ago. Without a window an
        archived patient can be restored until it is purged.

        Cascade mirrors ``delete()``: the therapy sessions and notes the
        original soft-delete stamped come back with the patient. Session
        numbers are preserved (``get_session_number_for_patient`` ignores
        ``deleted_at``).
        """
        pass

    @abstractmethod
    def close_chart(
        self, patient_id: str, user_id: str, closure_reason: str | None
    ) -> Patient | None:
        """Close a patient's chart (THERAPY-hek).

        Sets ``chart_closed_at = NOW()`` and ``chart_closure_reason`` on
        the patient row. Orthogonal to soft-delete: chart closure does
        NOT start the hard-purge clock and does NOT hide the
        row from list/get reads. Returns the updated patient, or
        ``None`` if not found / not owned / soft-deleted.
        """
        pass

    @abstractmethod
    def reopen_chart(self, patient_id: str, user_id: str) -> Patient | None:
        """Reopen a previously-closed chart (THERAPY-hek).

        Clears ``chart_closed_at`` and ``chart_closure_reason``. Returns
        the updated patient, or ``None`` if not found / not owned /
        soft-deleted.
        """
        pass


class InMemoryPatientRepository(PatientRepository):
    """In-memory implementation of PatientRepository.

    Maintains a per-(patient_id, user_id) access set so the contract
    matches PostgresPatientRepository — tests that exercise the access
    boundary fail here for the same reason they'd fail in production
    rather than silently passing against a looser test double.

    The ``create()`` path automatically inserts a 'primary' grant for
    the caller-supplied ``user_id``, mirroring the Postgres impl.
    """

    def __init__(self, session_repo: TherapySessionRepository | None = None) -> None:
        self._patients: dict[str, Patient] = {}
        self._access: set[tuple[str, str]] = set()  # (patient_id, user_id)
        # THERAPY-yg2: track soft-delete timestamps in a parallel map so
        # the in-memory repo (used in API tests) can model the same
        # tombstone-then-purge lifecycle as PostgresPatientRepository
        # without adding a deleted_at field to the Patient dataclass.
        self._deleted_at: dict[str, datetime] = {}
        self._session_repo = session_repo

    # --- access helpers (mirror has_patient_access semantics) ---

    def grant_access(self, patient_id: str, user_id: str) -> None:
        """Record that ``user_id`` may read/write ``patient_id``."""
        self._access.add((patient_id, user_id))

    def _can_access(self, patient_id: str, user_id: str) -> bool:
        return (patient_id, user_id) in self._access

    def get(self, patient_id: str, user_id: str) -> Patient | None:
        """Get patient by ID; ``None`` if absent, soft-deleted, or inaccessible."""
        patient = self._patients.get(patient_id)
        if patient is None or patient_id in self._deleted_at:
            return None
        if not self._can_access(patient_id, user_id):
            return None
        return patient

    def get_multiple(self, patient_ids: list[str], user_id: str) -> dict[str, Patient]:
        return {
            p.id: p
            for p in self._patients.values()
            if p.id in patient_ids
            and p.id not in self._deleted_at
            and self._can_access(p.id, user_id)
        }

    def get_for_patient_principal(self, patient_id: str) -> PatientFacingPatient | None:
        patient = self._patients.get(patient_id)
        if patient is None or patient_id in self._deleted_at:
            return None
        # Projected field by field, matching what the Postgres implementation
        # selects, so a test written against this double is a test of what
        # production returns.
        return PatientFacingPatient(
            first_name=patient.first_name,
            last_name=patient.last_name,
            preferred_name=patient.preferred_name,
            date_of_birth=patient.date_of_birth,
            email=patient.email,
            phone=patient.phone,
            address_line1=patient.address_line1,
            address_line2=patient.address_line2,
            city=patient.city,
            state=patient.state,
            postal_code=patient.postal_code,
        )

    def update_contact_for_patient_principal(
        self, patient_id: str, changes: dict[str, str | None]
    ) -> PatientFacingPatient | None:
        patient = self._patients.get(patient_id)
        if patient is None or patient_id in self._deleted_at:
            return None
        # Filtered here too, matching the Postgres implementation, so a test
        # that hands this double a disallowed column fails the same way.
        for column, value in changes.items():
            if column not in PATIENT_SELF_WRITABLE_COLUMNS:
                continue
            setattr(patient, column, value)
        patient.updated_at = utc_now()
        return self.get_for_patient_principal(patient_id)

    def _live_by_email(self, email: str, user_id: str) -> list[Patient]:
        return [
            p
            for p in self._patients.values()
            if (p.email or "").lower() == email.lower()
            and p.id not in self._deleted_at
            and p.status != "pending"
            and self._can_access(p.id, user_id)
        ]

    def find_by_email(self, email: str, user_id: str) -> Patient | None:
        matches = self._live_by_email(email, user_id)
        return min(matches, key=lambda p: p.created_at) if matches else None

    def find_sole_by_email(self, email: str, user_id: str) -> Patient | None:
        matches = self._live_by_email(email, user_id)
        return matches[0] if len(matches) == 1 else None

    def list_by_user(
        self,
        user_id: str,
        search: str | None = None,
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Patient], int]:
        """List patients the user has a grant for, with pagination."""
        patients = [
            p
            for p in self._patients.values()
            if p.id not in self._deleted_at
            and p.status != "pending"
            and self._can_access(p.id, user_id)
        ]

        if search:
            search_lower = search.lower()
            patients = [
                p
                for p in patients
                if search_lower in p.first_name_lower or search_lower in p.last_name_lower
            ]

        # Sort by last name, then first name (clinical standard)
        patients.sort(key=lambda p: (p.last_name_lower, p.first_name_lower))
        total = len(patients)
        offset = (page - 1) * page_size
        return patients[offset : offset + page_size], total

    def search_with_archived(
        self, user_id: str, search: str, *, page: int = 1, page_size: int = 20
    ) -> tuple[list[tuple[Patient, datetime | None]], int]:
        """Name matches among live and archived patients, with their ``deleted_at``."""
        needle = search.lower()
        rows = [
            (p, self._deleted_at.get(p.id))
            for p in self._patients.values()
            if p.status != "pending"
            and self._can_access(p.id, user_id)
            and (needle in p.first_name_lower or needle in p.last_name_lower)
        ]
        rows.sort(key=lambda pair: (pair[0].last_name_lower, pair[0].first_name_lower))
        start = (page - 1) * page_size
        return rows[start : start + page_size], len(rows)

    def practice_directory(self) -> list[PracticeClient]:
        return [
            PracticeClient(
                id=p.id,
                first_name=p.first_name,
                last_name=p.last_name,
                date_of_birth=date.fromisoformat(p.date_of_birth[:10]) if p.date_of_birth else None,
                email=p.email,
                phone=p.phone,
                clinician_ids=tuple(sorted(uid for pid, uid in self._access if pid == p.id)),
            )
            for p in self._patients.values()
            if p.id not in self._deleted_at and p.status != "pending"
        ]

    def create(self, patient: Patient, user_id: str) -> Patient:
        """Create the patient and auto-grant the creator primary access."""
        self._patients[patient.id] = patient
        self._access.add((patient.id, user_id))
        return patient

    def update(self, patient: Patient) -> Patient:
        """Update an existing patient. Access is enforced at the read site."""
        patient.updated_at = utc_now()
        patient.first_name_lower = patient.first_name.lower()
        patient.last_name_lower = patient.last_name.lower()
        self._patients[patient.id] = patient
        return patient

    def delete(self, patient_id: str, user_id: str) -> bool:
        """Soft-delete a patient and cascade to sessions. Returns True if deleted."""
        patient = self.get(patient_id, user_id)
        if not patient:
            return False

        # Cascade: delete associated therapy sessions. The in-memory
        # session repo does not track soft-delete state, so this matches
        # the legacy hard-delete semantics for tests; the Postgres repo
        # is the source of truth for the soft-delete cascade contract.
        if self._session_repo is not None and isinstance(
            self._session_repo, InMemoryTherapySessionRepository
        ):
            session_ids = [
                sid for sid, s in self._session_repo._sessions.items() if s.patient_id == patient_id
            ]
            for sid in session_ids:
                del self._session_repo._sessions[sid]

        self._deleted_at[patient_id] = utc_now()
        return True

    def list_archived(
        self, user_id: str, *, page: int = 1, page_size: int = 20
    ) -> tuple[list[tuple[Patient, datetime]], int]:
        """One page of archived patients and the total count."""
        rows = [
            (self._patients[pid], stamp)
            for pid, stamp in self._deleted_at.items()
            if pid in self._patients
            and self._patients[pid].status != "pending"
            and self._can_access(pid, user_id)
        ]
        rows.sort(key=lambda pair: (pair[0].last_name_lower, pair[0].first_name_lower))
        start = (page - 1) * page_size
        return rows[start : start + page_size], len(rows)

    def restore(
        self, patient_id: str, user_id: str, *, window_days: int | None = None
    ) -> Patient | None:
        """Undo a soft-delete, inside ``window_days`` when one is given."""
        patient = self._patients.get(patient_id)
        if patient is None or not self._can_access(patient_id, user_id):
            return None
        stamp = self._deleted_at.get(patient_id)
        if stamp is None:
            return None
        if window_days is not None and stamp <= utc_now() - timedelta(days=window_days):
            return None
        del self._deleted_at[patient_id]
        return patient

    def close_chart(
        self, patient_id: str, user_id: str, closure_reason: str | None
    ) -> Patient | None:
        """Close a chart by stamping ``chart_closed_at`` (THERAPY-hek)."""
        patient = self.get(patient_id, user_id)
        if patient is None:
            return None
        patient.chart_closed_at = utc_now()
        patient.chart_closure_reason = closure_reason
        patient.updated_at = patient.chart_closed_at
        self._patients[patient.id] = patient
        return patient

    def reopen_chart(self, patient_id: str, user_id: str) -> Patient | None:
        """Reopen a previously-closed chart (THERAPY-hek)."""
        patient = self.get(patient_id, user_id)
        if patient is None:
            return None
        patient.chart_closed_at = None
        patient.chart_closure_reason = None
        patient.updated_at = utc_now()
        self._patients[patient.id] = patient
        return patient
