# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Therapy session repository implementations."""

from abc import ABC, abstractmethod
from collections.abc import Callable, Collection
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from ..models import TherapySession
from ..models.enums import SessionStatus
from ..notes.builtin import NEVER_SIGNED_NOTE_TYPES
from ..utcnow import utc_now


class TherapySessionRepository(ABC):
    """Abstract base class for therapy session data access."""

    @abstractmethod
    def get(self, session_id: str, user_id: str) -> TherapySession | None:
        """Get session by ID, ensuring it belongs to the user."""
        pass

    @abstractmethod
    def list_by_patient(self, patient_id: str, user_id: str) -> list[TherapySession]:
        """List all therapy sessions for a patient, ensuring user has access."""
        pass

    @abstractmethod
    def get_multiple(self, session_ids: list[str], user_id: str) -> dict[str, TherapySession]:
        """Get multiple sessions by ID, ensuring the user has patient access.

        One query for many sessions, matching ``PatientRepository.get_multiple``.
        Sessions the user cannot access are simply absent from the result.
        """
        pass

    def session_dates_by_patient(self, patient_id: str, user_id: str) -> list[datetime]:
        """Session dates only, same access gate as :meth:`list_by_patient`.

        For callers that only correlate timestamps (the audit reviewer's
        recent-session check) — backends can answer this without loading
        transcript or note content. Default delegates to
        ``list_by_patient``.
        """
        return [s.session_date for s in self.list_by_patient(patient_id, user_id)]

    @abstractmethod
    def list_by_user(
        self,
        user_id: str,
        *,
        page: int = 1,
        page_size: int = 20,
        patient_id: str | None = None,
    ) -> tuple[list[TherapySession], int]:
        """List therapy sessions for a user with pagination.

        ``patient_id`` narrows the listing to one patient; the access gate
        is unchanged. Returns a tuple of (paginated_sessions, total_count).
        """
        pass

    @abstractmethod
    def create(self, session: TherapySession) -> TherapySession:
        """Create a new therapy session."""
        pass

    @abstractmethod
    def update(self, session: TherapySession) -> TherapySession:
        """Update an existing therapy session."""
        pass

    @abstractmethod
    def take_generation_lease(
        self, session_id: str, *, now: datetime, stale_before: datetime, queued_after: datetime
    ) -> bool:
        """Claim a ``PROCESSING`` session for one drafting attempt.

        Stamps ``processing_started_at = now`` only when the session is
        ``PROCESSING`` and no attempt holds it: the stamp is unset, older than
        ``stale_before``, or the one older releases wrote when they queued the
        job (no later than the session's last write, ``updated_at`` else
        ``created_at``, and no earlier than ``queued_after``). One conditional
        write, so of two concurrent callers exactly one wins. Returns whether
        this caller won.
        """

    @abstractmethod
    def list_today_by_user(self, user_id: str, tz_name: str = "UTC") -> list[TherapySession]:
        """List today's sessions for a user, using the given IANA timezone for day boundaries."""
        pass

    @abstractmethod
    def count_by_status(self, user_id: str) -> dict[str, int]:
        """Count non-deleted sessions for accessible patients, grouped by status.

        Powers dashboard aggregates (transcripts in flight, notes awaiting
        review) over the full set without paging every session into the app.
        """
        pass

    @abstractmethod
    def list_awaiting_signature(self, user_id: str, *, limit: int) -> list[TherapySession]:
        """Most-recent accessible sessions (session_date desc) whose note waits to be signed.

        A session in ``pending_review`` whose note type is never signed
        (meeting minutes) is left out.
        """
        pass

    @abstractmethod
    def count_awaiting_signature(self, user_id: str) -> int:
        """How many sessions :meth:`list_awaiting_signature` would list without a limit."""
        pass

    @abstractmethod
    def get_next_session_date(
        self,
        patient_id: str,
        user_id: str,
        *,
        after: datetime,
        exclude_statuses: Collection[str],
    ) -> datetime | None:
        """Earliest upcoming session datetime for a patient, or ``None``.

        Returns ``MIN(COALESCE(scheduled_at, session_date))`` over the
        patient's accessible, non-deleted sessions whose status is not in
        ``exclude_statuses`` and whose effective date is strictly after
        ``after``. Computed in the store so recomputing a patient's next
        appointment on every status change doesn't page their entire
        session history into the app just to take one MIN.
        """
        pass

    @abstractmethod
    def get_session_number_for_patient(self, patient_id: str) -> int:
        """Get the next session number for a patient."""
        pass

    @abstractmethod
    def delete(self, session_id: str, user_id: str) -> bool:
        """Soft-delete one session and the note written for it (THERAPY-nyb).

        Stamps ``deleted_at`` on the session and, with the same stamp, on
        its note, so :meth:`restore` can tell the pair apart from rows a
        later patient delete cascaded onto. Returns ``False`` if the row is
        gone, already soft-deleted, or ``user_id`` has no grant on the
        patient.
        """
        pass

    @abstractmethod
    def get_recently_deleted(
        self, session_id: str, user_id: str, *, window_days: int = 30
    ) -> tuple[TherapySession, datetime] | None:
        """Fetch one soft-deleted session still inside the undo window.

        ``None`` if the row is live, absent, past the window, or not
        accessible to ``user_id`` — indistinguishable on purpose, the same
        contract as :meth:`get`. ``deleted_at`` is returned out-of-band
        because it does not live on the ``TherapySession`` dataclass.
        """
        pass

    @abstractmethod
    def list_recently_deleted(
        self,
        user_id: str,
        *,
        patient_id: str | None = None,
        window_days: int = 30,
    ) -> list[tuple[TherapySession, datetime]]:
        """Soft-deleted sessions inside the undo window, newest first.

        Returns ``(session, deleted_at)`` pairs for sessions on patients
        ``user_id`` is granted on, optionally narrowed to one patient. Only
        the session's own tombstone is consulted: a session whose patient is
        also soft-deleted is listed too, and the restore route is what
        refuses it (restore the patient first). After ``window_days`` the
        rows stay on disk until the hard-purge cron (THERAPY-cgy) removes
        them, but they no longer appear here.
        """
        pass

    @abstractmethod
    def restore(
        self, session_id: str, user_id: str, *, window_days: int = 30
    ) -> TherapySession | None:
        """Undo a session's soft-delete by clearing ``deleted_at`` (PABLO-ocvu).

        Returns the restored session, or ``None`` under the same conditions
        :meth:`get_recently_deleted` returns ``None``. Clears the note whose
        stamp matches the session's — the one :meth:`delete` tombstoned with
        it — and leaves every other tombstone alone. The session keeps its
        ``session_number``: numbering ignores ``deleted_at`` (THERAPY-nyb).
        """
        pass


def _compute_day_boundaries(tz_name: str) -> tuple[datetime, datetime]:
    """Compute start/end of today in the given timezone, returned as UTC datetimes."""
    tz = ZoneInfo(tz_name)
    now_local = datetime.now(tz)
    start_of_day = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    end_of_day = start_of_day + timedelta(days=1)
    return start_of_day.astimezone(UTC), end_of_day.astimezone(UTC)


class InMemoryTherapySessionRepository(TherapySessionRepository):
    """In-memory implementation of TherapySessionRepository.

    Maintains a per-(patient_id, user_id) access set mirroring
    ``patient_clinicians`` so tests exercise the same access boundary
    as production. ``session.user_id`` stays on the row as actor data
    (who recorded the session) but is not the access proxy.
    """

    def __init__(self) -> None:
        self._sessions: dict[str, TherapySession] = {}
        self._access: set[tuple[str, str]] = set()  # (patient_id, user_id)
        # Sessions soft-deleted on their own (PABLO-ocvu), keyed by id with
        # their tombstone. Kept out of ``_sessions`` so every live read path
        # hides them without a filter of its own, matching the Postgres
        # ``deleted_at IS NULL`` contract.
        self._deleted: dict[str, tuple[TherapySession, datetime]] = {}
        # Set by an InMemoryNotesRepository built on this repo, as the SQL
        # reads join the notes table.
        self._note_type_of: Callable[[str], str | None] = lambda _session_id: None

    def grant_access(self, patient_id: str, user_id: str) -> None:
        """Test helper: record that ``user_id`` can access ``patient_id``'s sessions."""
        self._access.add((patient_id, user_id))

    def _can_access(self, patient_id: str, user_id: str) -> bool:
        return (patient_id, user_id) in self._access

    def get(self, session_id: str, user_id: str) -> TherapySession | None:
        """Get session by ID; ``None`` if absent or user lacks patient access."""
        session = self._sessions.get(session_id)
        if session is None:
            return None
        if not self._can_access(session.patient_id, user_id):
            return None
        return session

    def list_by_patient(self, patient_id: str, user_id: str) -> list[TherapySession]:
        if not self._can_access(patient_id, user_id):
            return []
        sessions = [s for s in self._sessions.values() if s.patient_id == patient_id]
        sessions.sort(key=lambda s: s.session_date, reverse=True)
        return sessions

    def get_multiple(self, session_ids: list[str], user_id: str) -> dict[str, TherapySession]:
        wanted = set(session_ids)
        return {
            s.id: s
            for s in self._sessions.values()
            if s.id in wanted and self._can_access(s.patient_id, user_id)
        }

    def list_by_user(
        self,
        user_id: str,
        *,
        page: int = 1,
        page_size: int = 20,
        patient_id: str | None = None,
    ) -> tuple[list[TherapySession], int]:
        """List sessions for any patient the user has access to.

        Semantic match for ``PostgresTherapySessionRepository.list_by_user``
        after the access-table migration: returns sessions for *patients*
        the user is granted on, not sessions the user personally
        recorded.
        """
        sessions = [
            s
            for s in self._sessions.values()
            if self._can_access(s.patient_id, user_id)
            and (patient_id is None or s.patient_id == patient_id)
        ]
        sessions.sort(key=lambda s: s.session_date, reverse=True)
        total = len(sessions)
        offset = (page - 1) * page_size
        return sessions[offset : offset + page_size], total

    def create(self, session: TherapySession) -> TherapySession:
        """Insert a session.

        Auto-grants access to ``session.user_id`` for ``session.patient_id``
        if not already granted — matches the production guarantee that a
        clinician creating a session has been verified to have access to
        the patient (the calling service makes that check via
        ``patient_repo.get(patient_id, user_id)``).
        """
        self._sessions[session.id] = session
        self._access.add((session.patient_id, session.user_id))
        return session

    def update(self, session: TherapySession) -> TherapySession:
        self._sessions[session.id] = session
        return session

    def take_generation_lease(
        self, session_id: str, *, now: datetime, stale_before: datetime, queued_after: datetime
    ) -> bool:
        session = self._sessions.get(session_id)
        if session is None or session.status != SessionStatus.PROCESSING:
            return False
        stamp = session.processing_started_at
        queued_at = session.updated_at or session.created_at
        queue_stamp = stamp is not None and queued_after <= stamp <= queued_at
        if stamp is not None and stamp >= stale_before and not queue_stamp:
            return False
        session.processing_started_at = now
        return True

    def list_today_by_user(self, user_id: str, tz_name: str = "UTC") -> list[TherapySession]:
        start_utc, end_utc = _compute_day_boundaries(tz_name)
        sessions = [
            s
            for s in self._sessions.values()
            if self._can_access(s.patient_id, user_id)
            and s.scheduled_at is not None
            and start_utc <= s.scheduled_at < end_utc
        ]
        sessions.sort(key=lambda s: s.scheduled_at or datetime.min.replace(tzinfo=UTC))
        return sessions

    def count_by_status(self, user_id: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        for s in self._sessions.values():
            if self._can_access(s.patient_id, user_id):
                key = str(s.status)
                counts[key] = counts.get(key, 0) + 1
        return counts

    def _awaiting_signature(self, user_id: str) -> list[TherapySession]:
        return [
            s
            for s in self._sessions.values()
            if s.status == SessionStatus.PENDING_REVIEW
            and self._note_type_of(s.id) not in NEVER_SIGNED_NOTE_TYPES
            and self._can_access(s.patient_id, user_id)
        ]

    def list_awaiting_signature(self, user_id: str, *, limit: int) -> list[TherapySession]:
        sessions = self._awaiting_signature(user_id)
        sessions.sort(key=lambda s: s.session_date, reverse=True)
        return sessions[:limit]

    def count_awaiting_signature(self, user_id: str) -> int:
        return len(self._awaiting_signature(user_id))

    def get_next_session_date(
        self,
        patient_id: str,
        user_id: str,
        *,
        after: datetime,
        exclude_statuses: Collection[str],
    ) -> datetime | None:
        if not self._can_access(patient_id, user_id):
            return None
        candidates = [
            effective
            for s in self._sessions.values()
            if s.patient_id == patient_id and s.status not in exclude_statuses
            for effective in [s.scheduled_at or s.session_date]
            if effective > after
        ]
        return min(candidates) if candidates else None

    def get_session_number_for_patient(self, patient_id: str) -> int:
        """Get the next session number for a patient.

        Counts soft-deleted sessions too, so a restored session never
        collides with one numbered while it was tombstoned (THERAPY-nyb).
        """
        patient_sessions = [s for s in self._sessions.values() if s.patient_id == patient_id]
        patient_sessions.extend(
            s for s, _stamp in self._deleted.values() if s.patient_id == patient_id
        )
        if not patient_sessions:
            return 1
        return max(s.session_number for s in patient_sessions) + 1

    def delete(self, session_id: str, user_id: str) -> bool:
        """Soft-delete one session.

        The in-memory notes repository does not track tombstones, so the
        note cascade is proven against Postgres
        (``tests_integration/database/test_soft_delete.py``), not here.
        """
        session = self._sessions.get(session_id)
        if session is None or not self._can_access(session.patient_id, user_id):
            return False
        self._deleted[session_id] = (self._sessions.pop(session_id), utc_now())
        return True

    def get_recently_deleted(
        self, session_id: str, user_id: str, *, window_days: int = 30
    ) -> tuple[TherapySession, datetime] | None:
        found = self._deleted.get(session_id)
        if found is None:
            return None
        session, stamp = found
        if not self._can_access(session.patient_id, user_id):
            return None
        if stamp <= utc_now() - timedelta(days=window_days):
            return None
        return session, stamp

    def list_recently_deleted(
        self,
        user_id: str,
        *,
        patient_id: str | None = None,
        window_days: int = 30,
    ) -> list[tuple[TherapySession, datetime]]:
        cutoff = utc_now() - timedelta(days=window_days)
        rows = [
            (s, stamp)
            for s, stamp in self._deleted.values()
            if self._can_access(s.patient_id, user_id)
            and (patient_id is None or s.patient_id == patient_id)
            and stamp > cutoff
        ]
        rows.sort(key=lambda pair: pair[0].session_date, reverse=True)
        return rows

    def restore(
        self, session_id: str, user_id: str, *, window_days: int = 30
    ) -> TherapySession | None:
        found = self.get_recently_deleted(session_id, user_id, window_days=window_days)
        if found is None:
            return None
        session, _stamp = found
        del self._deleted[session_id]
        self._sessions[session_id] = session
        return session
