# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Soft-delete cascade + atomicity (THERAPY-nyb).

End-to-end tests against a real PostgreSQL backend (provided by the
testcontainers harness in ``tests_integration/conftest.py``):

  * patient delete soft-deletes the parent and cascades to therapy
    sessions and notes (transcripts ride along on therapy_sessions.JSONB)
  * session-level and note-level ``delete()`` set ``deleted_at`` and
    leave the row on disk for the day-30 purge cron (THERAPY-cgy)
  * read paths (``get`` / ``list_by_*``) hide soft-deleted rows
  * the audit row and the soft-delete share one transaction — if audit
    raises, the soft-delete rolls back and ``deleted_at`` stays NULL

The fixture materializes tables via ORM ``create_all``, mirroring the
pattern in ``test_audit_writes.py``. Migration correctness lives in
``test_alembic_idempotency.py``.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from app.db import (
    DEFAULT_PRACTICE_SCHEMA,
    PLATFORM_SCHEMA,
    _current_tenant_schema,
    set_tenant_schema,
)
from app.db.models import Base, NoteRow, PatientRow, TherapySessionRow
from app.db.platform_models import PlatformBase
from app.models import Patient, User
from app.models.audit import AuditAction
from app.models.note import Note
from app.models.session import TherapySession, Transcript
from app.repositories.postgres.audit import PostgresAuditRepository
from app.repositories.postgres.note import PostgresNotesRepository
from app.repositories.postgres.patient import PostgresPatientRepository
from app.repositories.postgres.session import PostgresTherapySessionRepository
from app.services.audit_service import AuditService
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Engine
    from sqlalchemy.orm import Session


# ─── Fixtures ────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    db_url = os.environ["DATABASE_URL"]
    eng = create_engine(db_url, pool_pre_ping=True)
    with eng.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {PLATFORM_SCHEMA}"))
        conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {DEFAULT_PRACTICE_SCHEMA}"))
        conn.execute(
            text(f"SET search_path = {DEFAULT_PRACTICE_SCHEMA}, {PLATFORM_SCHEMA}, public")
        )
        PlatformBase.metadata.create_all(conn)
        Base.metadata.create_all(conn)
        # ``close_chart``/``reopen_chart`` gate on the ``has_patient_access``
        # SQL function, which normally ships via the provisioned tenant
        # template (``app/db/tenant_template.sql``) rather than the ORM
        # metadata ``create_all`` materializes here — so it must be created
        # explicitly for this lighter-weight fixture.
        conn.execute(
            text(
                f"""
                CREATE OR REPLACE FUNCTION
                    {DEFAULT_PRACTICE_SCHEMA}.has_patient_access(
                        p_patient_id uuid, p_user_id character varying
                    ) RETURNS boolean
                    LANGUAGE sql STABLE
                    AS $$
                        SELECT EXISTS (
                            SELECT 1 FROM {DEFAULT_PRACTICE_SCHEMA}.patient_clinicians
                            WHERE patient_id = p_patient_id
                              AND user_id::text = p_user_id
                              AND (expires_at IS NULL OR expires_at > now())
                        );
                    $$
                """  # noqa: S608 — fixed schema constant, not user input
            )
        )
    yield eng
    eng.dispose()


@pytest.fixture
def pg_session(engine: Engine) -> Iterator[Session]:
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    session = factory()
    set_tenant_schema(session)
    # Wipe everything we touch so row counts are deterministic. CASCADE so
    # new FK-referencing tables (e.g. prescribing_encounters → patients)
    # don't have to be hand-added here every time one lands.
    # audit_logs is append-only: arm the purge GUC so the BEFORE TRUNCATE
    # trigger allows this authorized fixture reset.
    session.execute(text("SET LOCAL app.allow_audit_purge = 'on'"))
    session.execute(
        text(
            "TRUNCATE TABLE "
            "practice.audit_logs, "
            "practice.notes, "
            "practice.patient_clinicians, "
            "practice.patient_documents, "
            "practice.therapy_sessions, "
            "practice.patients "
            "CASCADE"
        )
    )
    session.commit()
    try:
        yield session
    finally:
        _current_tenant_schema.set(None)
        session.rollback()
        session.close()


# ─── Builders ────────────────────────────────────────────────────────────


_USER_ID = "99999999-9999-4999-8999-999999999999"
_NOW = datetime(2026, 5, 5, 12, 0, tzinfo=UTC)


def _build_user() -> User:
    return User(
        id=_USER_ID,
        email="soft-delete@example.com",
        name="Soft Delete Test",
        created_at=_NOW,
        baa_accepted_at=_NOW,
        baa_version="2026-05-05",
    )


def _build_request() -> MagicMock:
    request = MagicMock()
    request.client = MagicMock()
    request.client.host = "198.51.100.7"
    request.headers = {"User-Agent": "pytest-soft-delete/1.0"}
    return request


def _seed_patient(pg: Session, patient_id: str = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa") -> Patient:
    patient = Patient(
        id=patient_id,
        first_name="Jane",
        last_name="Doe",
        created_at=_NOW,
        updated_at=_NOW,
    )
    PostgresPatientRepository(pg).create(patient, _USER_ID)
    return patient


def _seed_session(
    pg: Session,
    session_id: str = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    patient_id: str = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    *,
    transcript_text: str = "session transcript content",
) -> TherapySession:
    session_obj = TherapySession(
        id=session_id,
        user_id=_USER_ID,
        patient_id=patient_id,
        session_date=_NOW,
        session_number=1,
        status="pending_review",
        transcript=Transcript(format="text", content=transcript_text),
        created_at=_NOW,
    )
    PostgresTherapySessionRepository(pg).create(session_obj)
    return session_obj


def _seed_note(
    pg: Session,
    note_id: str = "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
    patient_id: str = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    session_id: str | None = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
) -> Note:
    note = Note(
        id=note_id,
        patient_id=patient_id,
        session_id=session_id,
        note_type="soap",
        content={"subjective": "stub"},
        created_at=_NOW,
        updated_at=_NOW,
    )
    PostgresNotesRepository(pg).add(note, _USER_ID)
    return note


# ─── 1. Patient delete soft-deletes parent + cascades ─────────────────────


class TestPatientSoftDeleteCascade:
    def test_soft_delete_sets_deleted_at_on_patient_session_and_note(
        self, pg_session: Session
    ) -> None:
        patient = _seed_patient(pg_session)
        _seed_session(pg_session)
        _seed_note(pg_session)
        pg_session.commit()

        repo = PostgresPatientRepository(pg_session)
        deleted = repo.delete(patient.id, _USER_ID)
        assert deleted is True
        pg_session.commit()

        # All three rows still on disk (not physically deleted).
        assert pg_session.get(PatientRow, "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa") is not None
        assert pg_session.get(TherapySessionRow, "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb") is not None
        assert pg_session.get(NoteRow, "cccccccc-cccc-4ccc-8ccc-cccccccccccc") is not None

        # And all three carry ``deleted_at``.
        for row in (
            pg_session.get(PatientRow, "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
            pg_session.get(TherapySessionRow, "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
            pg_session.get(NoteRow, "cccccccc-cccc-4ccc-8ccc-cccccccccccc"),
        ):
            assert row is not None
            assert row.deleted_at is not None

    def test_repeat_delete_is_a_noop(self, pg_session: Session) -> None:
        """Calling delete twice doesn't update the existing ``deleted_at`` stamp."""
        patient = _seed_patient(pg_session)
        pg_session.commit()
        repo = PostgresPatientRepository(pg_session)

        delete_result = repo.delete(patient.id, _USER_ID)
        assert delete_result is True
        pg_session.commit()
        first_stamp = pg_session.get(PatientRow, "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa").deleted_at

        # Second call returns False and does not bump the stamp.
        deleted_again = repo.delete(patient.id, _USER_ID)
        assert deleted_again is False
        pg_session.commit()
        second_stamp = pg_session.get(PatientRow, "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa").deleted_at
        assert first_stamp == second_stamp


# ─── 2. Per-resource soft-delete (session, note) ─────────────────────────


class TestTherapySessionSoftDelete:
    def test_session_delete_sets_deleted_at(self, pg_session: Session) -> None:
        _seed_patient(pg_session)
        session_obj = _seed_session(pg_session)
        pg_session.commit()

        repo = PostgresTherapySessionRepository(pg_session)
        deleted = repo.delete(session_obj.id, _USER_ID)
        assert deleted is True
        pg_session.commit()

        row = pg_session.get(TherapySessionRow, "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
        assert row is not None
        assert row.deleted_at is not None


class TestNoteSoftDelete:
    def test_note_delete_sets_deleted_at(self, pg_session: Session) -> None:
        _seed_patient(pg_session)
        _seed_session(pg_session)
        _seed_note(pg_session)
        pg_session.commit()

        repo = PostgresNotesRepository(pg_session)
        repo.delete("cccccccc-cccc-4ccc-8ccc-cccccccccccc", _USER_ID)
        pg_session.commit()

        row = pg_session.get(NoteRow, "cccccccc-cccc-4ccc-8ccc-cccccccccccc")
        assert row is not None
        assert row.deleted_at is not None


# ─── 3. Read paths hide soft-deleted rows (covers transcript JSONB) ───────


class TestReadPathsFilterSoftDeleted:
    def test_patient_get_and_list_hide_soft_deleted(self, pg_session: Session) -> None:
        patient = _seed_patient(pg_session)
        pg_session.commit()
        repo = PostgresPatientRepository(pg_session)
        assert repo.get(patient.id, _USER_ID) is not None

        repo.delete(patient.id, _USER_ID)
        pg_session.commit()

        assert repo.get(patient.id, _USER_ID) is None
        listed, total = repo.list_by_user(_USER_ID)
        assert listed == []
        assert total == 0
        assert repo.get_multiple([patient.id], _USER_ID) == {}

    def test_session_get_and_lists_hide_soft_deleted(self, pg_session: Session) -> None:
        """list_by_patient covers transcript visibility — transcripts live
        on therapy_sessions.transcript JSONB, so a session being hidden
        hides its transcript by construction."""
        _seed_patient(pg_session)
        session_obj = _seed_session(pg_session, transcript_text="visible-only-while-live")
        pg_session.commit()

        s_repo = PostgresTherapySessionRepository(pg_session)
        before = s_repo.list_by_patient("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", _USER_ID)
        assert len(before) == 1
        assert before[0].transcript.content == "visible-only-while-live"

        s_repo.delete(session_obj.id, _USER_ID)
        pg_session.commit()

        assert s_repo.get(session_obj.id, _USER_ID) is None
        assert s_repo.list_by_patient("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", _USER_ID) == []
        listed_user, total_user = s_repo.list_by_user(_USER_ID)
        assert listed_user == []
        assert total_user == 0

    def test_note_get_and_list_hide_soft_deleted(self, pg_session: Session) -> None:
        _seed_patient(pg_session)
        _seed_session(pg_session)
        _seed_note(pg_session)
        pg_session.commit()

        n_repo = PostgresNotesRepository(pg_session)
        assert n_repo.get("cccccccc-cccc-4ccc-8ccc-cccccccccccc", _USER_ID) is not None
        assert (
            n_repo.get_by_session_id("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", _USER_ID) is not None
        )
        assert len(n_repo.list_by_patient("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", _USER_ID)) == 1

        n_repo.delete("cccccccc-cccc-4ccc-8ccc-cccccccccccc", _USER_ID)
        pg_session.commit()

        assert n_repo.get("cccccccc-cccc-4ccc-8ccc-cccccccccccc", _USER_ID) is None
        assert n_repo.get_by_session_id("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", _USER_ID) is None
        assert n_repo.list_by_patient("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", _USER_ID) == []


# ─── 4. Atomicity: audit + soft-delete share the same transaction ────────


class TestAtomicity:
    def test_audit_and_soft_delete_commit_together(self, pg_session: Session) -> None:
        """Happy path: both the soft-delete and the audit row land in one txn."""
        patient = _seed_patient(pg_session)
        pg_session.commit()

        p_repo = PostgresPatientRepository(pg_session)
        audit = AuditService(PostgresAuditRepository(pg_session))

        # Mirror the route's order: soft-delete first, then audit.
        delete_ok = p_repo.delete(patient.id, _USER_ID)
        assert delete_ok is True
        audit.log_patient_action(
            AuditAction.PATIENT_DELETED, _build_user(), _build_request(), patient
        )
        pg_session.commit()

        # Patient row is soft-deleted, audit row is present, both visible after commit.
        row = pg_session.get(PatientRow, patient.id)
        assert row is not None
        assert row.deleted_at is not None
        audit_count = pg_session.execute(
            text("SELECT COUNT(*) FROM practice.audit_logs WHERE action='patient_deleted'")
        ).scalar()
        assert audit_count == 1

    def test_audit_failure_rolls_back_soft_delete(self, pg_session: Session) -> None:
        """If the audit insert raises mid-flow, the soft-delete UPDATE
        must roll back and ``deleted_at`` must remain NULL — the split
        state we explicitly reject."""
        patient = _seed_patient(pg_session)
        pg_session.commit()

        p_repo = PostgresPatientRepository(pg_session)

        # Build an audit service whose append() blows up — same shape as
        # an unexpected DB error from inside the audit path.
        broken_repo = MagicMock()
        broken_repo.append.side_effect = RuntimeError("audit DB is down")
        audit = AuditService(broken_repo)

        # Match the route's order: soft-delete first, then audit. The
        # audit raise propagates to the middleware, which rolls back.
        delete_ok = p_repo.delete(patient.id, _USER_ID)
        assert delete_ok is True
        with pytest.raises(RuntimeError, match="audit DB is down"):
            audit.log_patient_action(
                AuditAction.PATIENT_DELETED, _build_user(), _build_request(), patient
            )
        pg_session.rollback()  # what the middleware does on exception

        # Re-query after rollback. deleted_at must be NULL.
        row = pg_session.get(PatientRow, patient.id)
        assert row is not None
        assert row.deleted_at is None
        # And the audit row never landed.
        audit_count = pg_session.execute(
            text("SELECT COUNT(*) FROM practice.audit_logs WHERE action='patient_deleted'")
        ).scalar()
        assert audit_count == 0


# ─── 5. Archived listing + restore ───────────────────────────────────────


class TestArchivedListing:
    def test_lists_every_archived_patient_however_old(self, pg_session: Session) -> None:
        """``list_archived`` returns every soft-deleted patient, a 90-day-old
        one included, and no live ones."""
        live = _seed_patient(pg_session, "dddddddd-dddd-4ddd-8ddd-dddddddddddd")
        recent = _seed_patient(pg_session, "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee")
        old = _seed_patient(pg_session, "ffffffff-ffff-4fff-8fff-ffffffffffff")
        pg_session.commit()

        repo = PostgresPatientRepository(pg_session)
        repo.delete(recent.id, _USER_ID)
        repo.delete(old.id, _USER_ID)
        pg_session.commit()

        old_row = pg_session.get(PatientRow, old.id)
        assert old_row is not None
        old_row.deleted_at = datetime.now(UTC) - timedelta(days=90)
        pg_session.commit()

        results, total = repo.list_archived(_USER_ID)
        assert total == 2
        assert {p.id for p, _stamp in results} == {recent.id, old.id}
        assert all(stamp is not None for _p, stamp in results)
        live_listed, _ = repo.list_by_user(_USER_ID)
        assert [p.id for p in live_listed] == [live.id]

    def test_pages_through_archived_patients(self, pg_session: Session) -> None:
        ids = [
            "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
            "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
            "ffffffff-ffff-4fff-8fff-ffffffffffff",
        ]
        for patient_id in ids:
            _seed_patient(pg_session, patient_id)
        pg_session.commit()
        repo = PostgresPatientRepository(pg_session)
        for patient_id in ids:
            repo.delete(patient_id, _USER_ID)
        pg_session.commit()

        first, total = repo.list_archived(_USER_ID, page=1, page_size=2)
        second, total_again = repo.list_archived(_USER_ID, page=2, page_size=2)
        assert (total, total_again) == (3, 3)
        assert [len(first), len(second)] == [2, 1]
        assert {p.id for p, _ in first + second} == set(ids)

    def test_pages_through_same_name_live_patients_without_repeats(
        self, pg_session: Session
    ) -> None:
        # Six same-name charts straddle the 25-row page edge, among 300.
        repo = PostgresPatientRepository(pg_session)
        names = [f"a{n:03d}" for n in range(22)] + ["doe"] * 6 + [f"z{n:03d}" for n in range(272)]
        ids = [f"{n:08x}-0000-4000-8000-000000000000" for n in range(1, len(names) + 1)]
        for patient_id, last_name in zip(ids, names, strict=True):
            repo.create(
                Patient(
                    id=patient_id,
                    first_name="Jane",
                    last_name=last_name,
                    created_at=_NOW,
                    updated_at=_NOW,
                ),
                _USER_ID,
            )
        pg_session.commit()

        seen: list[str] = []
        for page in range(1, 13):
            rows, _ = repo.list_by_user(_USER_ID, page=page, page_size=25)
            seen.extend(p.id for p in rows)
        assert sorted(seen) == sorted(ids)


class TestSearchWithArchived:
    def test_finds_live_and_archived_matches_on_the_callers_grants_only(
        self, pg_session: Session
    ) -> None:
        repo = PostgresPatientRepository(pg_session)
        live = _seed_patient(pg_session, "dddddddd-dddd-4ddd-8ddd-dddddddddddd")
        archived = _seed_patient(pg_session, "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee")
        other_user = "88888888-8888-4888-8888-888888888888"
        for other_id in (
            "ffffffff-ffff-4fff-8fff-ffffffffffff",
            "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
        ):
            repo.create(
                Patient(
                    id=other_id,
                    first_name="Jane",
                    last_name="Doe",
                    created_at=_NOW,
                    updated_at=_NOW,
                ),
                other_user,
            )
        pg_session.commit()
        repo.delete(archived.id, _USER_ID)
        repo.delete("ffffffff-ffff-4fff-8fff-ffffffffffff", other_user)
        pg_session.commit()

        results, total = repo.search_with_archived(_USER_ID, "doe")

        assert total == 2
        assert {p.id: stamp is not None for p, stamp in results} == {
            live.id: False,
            archived.id: True,
        }
        live_only, live_total = repo.list_by_user(_USER_ID, search="doe")
        assert ([p.id for p in live_only], live_total) == ([live.id], 1)


class TestPatientRestore:
    def test_restore_clears_deleted_at_and_cascades(self, pg_session: Session) -> None:
        """Restore reverses ``delete``: patient + cascaded sessions/notes
        all return to ``deleted_at IS NULL``."""
        patient = _seed_patient(pg_session)
        _seed_session(pg_session)
        _seed_note(pg_session)
        pg_session.commit()

        repo = PostgresPatientRepository(pg_session)
        assert repo.delete(patient.id, _USER_ID) is True
        pg_session.commit()

        restored = repo.restore(patient.id, _USER_ID)
        assert restored is not None
        assert restored.id == patient.id
        pg_session.commit()

        for row in (
            pg_session.get(PatientRow, "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
            pg_session.get(TherapySessionRow, "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
            pg_session.get(NoteRow, "cccccccc-cccc-4ccc-8ccc-cccccccccccc"),
        ):
            assert row is not None
            assert row.deleted_at is None

        # Live read paths surface the patient again.
        assert repo.get(patient.id, _USER_ID) is not None
        listed, total = repo.list_by_user(_USER_ID)
        assert total == 1
        assert [p.id for p in listed] == [patient.id]

    def test_restore_preserves_session_number(self, pg_session: Session) -> None:
        """``session_number`` is monotonic across the soft-delete cycle —
        ``get_session_number_for_patient`` ignores ``deleted_at`` so a
        restored session keeps the number it had before deletion
        (THERAPY-nyb invariant guarded for THERAPY-yg2)."""
        _seed_patient(pg_session)
        session_obj = _seed_session(pg_session)
        pg_session.commit()
        original_number = session_obj.session_number

        repo = PostgresPatientRepository(pg_session)
        repo.delete("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", _USER_ID)
        pg_session.commit()
        repo.restore("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", _USER_ID)
        pg_session.commit()

        row = pg_session.get(TherapySessionRow, "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
        assert row is not None
        assert row.session_number == original_number

    def test_restore_reactivates_a_patient_archived_90_days_ago(self, pg_session: Session) -> None:
        patient = _seed_patient(pg_session)
        pg_session.commit()
        repo = PostgresPatientRepository(pg_session)
        repo.delete(patient.id, _USER_ID)
        pg_session.commit()
        row = pg_session.get(PatientRow, patient.id)
        assert row is not None
        row.deleted_at = datetime.now(UTC) - timedelta(days=90)
        pg_session.commit()

        assert repo.restore(patient.id, _USER_ID) is not None
        pg_session.commit()
        assert repo.get(patient.id, _USER_ID) is not None

    def test_restore_with_a_window_refuses_past_it(self, pg_session: Session) -> None:
        """A caller that passes ``window_days`` (the lapsed booking hold) keeps its window."""
        patient = _seed_patient(pg_session)
        pg_session.commit()
        repo = PostgresPatientRepository(pg_session)
        repo.delete(patient.id, _USER_ID)
        pg_session.commit()

        row = pg_session.get(PatientRow, patient.id)
        assert row is not None
        row.deleted_at = datetime.now(UTC) - timedelta(days=31)
        pg_session.commit()

        assert repo.restore(patient.id, _USER_ID, window_days=30) is None
        row = pg_session.get(PatientRow, patient.id)
        assert row is not None
        assert row.deleted_at is not None

    def test_restore_not_soft_deleted_returns_none(self, pg_session: Session) -> None:
        """Restoring a live (never-deleted) patient is a no-op None."""
        patient = _seed_patient(pg_session)
        pg_session.commit()
        repo = PostgresPatientRepository(pg_session)
        assert repo.restore(patient.id, _USER_ID) is None

    def test_restore_only_undoes_matching_cascade_stamp(self, pg_session: Session) -> None:
        """Independently soft-deleted sessions stay tombstoned after restore.

        Models the case where a single session was deleted earlier (per-row
        soft-delete), then later the whole patient was deleted. The patient
        delete cascades to the still-live sessions/notes, stamping them with
        the patient's own ``deleted_at``. ``restore`` must clear only the
        rows whose stamp matches that cascade — the older standalone
        soft-deletes keep their original stamps and stay hidden.
        """
        _seed_patient(pg_session)
        # Two sessions: one we'll delete on its own first.
        old = _seed_session(pg_session, session_id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
        _seed_session(pg_session, session_id="11111111-2222-4333-8444-555555555555")
        pg_session.commit()

        s_repo = PostgresTherapySessionRepository(pg_session)
        s_repo.delete(old.id, _USER_ID)
        pg_session.commit()
        old_stamp = pg_session.get(
            TherapySessionRow, "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        ).deleted_at
        assert old_stamp is not None

        p_repo = PostgresPatientRepository(pg_session)
        p_repo.delete("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", _USER_ID)
        pg_session.commit()

        p_repo.restore("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", _USER_ID)
        pg_session.commit()

        # session-2 was cascaded with the patient's stamp — now restored.
        s2 = pg_session.get(TherapySessionRow, "11111111-2222-4333-8444-555555555555")
        assert s2 is not None
        assert s2.deleted_at is None
        # session-1 had its own earlier stamp — stays soft-deleted.
        s1 = pg_session.get(TherapySessionRow, "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
        assert s1 is not None
        assert s1.deleted_at == old_stamp


# ─── 6. Chart closure is orthogonal to soft-delete (THERAPY-hek) ─────────


class TestChartClosure:
    """Chart closure stamps a separate pair of columns and is invisible
    to soft-delete / hard-purge logic. The same row may simultaneously
    be chart-closed and soft-deleted, but neither implies the other.
    """

    def test_close_chart_sets_timestamp_and_reason(self, pg_session: Session) -> None:
        patient = _seed_patient(pg_session)
        pg_session.commit()
        repo = PostgresPatientRepository(pg_session)

        result = repo.close_chart(patient.id, _USER_ID, "Care episode complete")
        assert result is not None
        assert result.chart_closed_at is not None
        assert result.chart_closure_reason == "Care episode complete"
        pg_session.commit()

        row = pg_session.get(PatientRow, patient.id)
        assert row is not None
        assert row.chart_closed_at is not None
        assert row.chart_closure_reason == "Care episode complete"
        # Soft-delete column is independent and untouched.
        assert row.deleted_at is None
        # Status enum unchanged (closure is orthogonal, not a status value).
        assert row.status == "active"

    def test_close_chart_without_reason(self, pg_session: Session) -> None:
        patient = _seed_patient(pg_session)
        pg_session.commit()
        repo = PostgresPatientRepository(pg_session)

        result = repo.close_chart(patient.id, _USER_ID, None)
        assert result is not None
        assert result.chart_closed_at is not None
        assert result.chart_closure_reason is None

    def test_reopen_chart_clears_fields(self, pg_session: Session) -> None:
        patient = _seed_patient(pg_session)
        pg_session.commit()
        repo = PostgresPatientRepository(pg_session)

        repo.close_chart(patient.id, _USER_ID, "x")
        pg_session.commit()

        result = repo.reopen_chart(patient.id, _USER_ID)
        assert result is not None
        assert result.chart_closed_at is None
        assert result.chart_closure_reason is None
        pg_session.commit()

        row = pg_session.get(PatientRow, patient.id)
        assert row is not None
        assert row.chart_closed_at is None
        assert row.chart_closure_reason is None

    def test_closed_chart_remains_visible_to_reads(self, pg_session: Session) -> None:
        """Chart closure must NOT hide the row from list/get (unlike soft-delete)."""
        patient = _seed_patient(pg_session)
        pg_session.commit()
        repo = PostgresPatientRepository(pg_session)

        repo.close_chart(patient.id, _USER_ID, None)
        pg_session.commit()

        # Single get
        fetched = repo.get(patient.id, _USER_ID)
        assert fetched is not None
        assert fetched.chart_closed_at is not None
        # Bulk get
        assert patient.id in repo.get_multiple([patient.id], _USER_ID)
        # List
        rows, total = repo.list_by_user(_USER_ID)
        assert total == 1
        assert rows[0].id == patient.id

    def test_close_chart_other_user_returns_none(self, pg_session: Session) -> None:
        patient = _seed_patient(pg_session)
        pg_session.commit()
        repo = PostgresPatientRepository(pg_session)

        result = repo.close_chart(patient.id, "ef98b3d0-8ec7-5752-ab84-de3027222762", None)
        assert result is None
        # Untouched.
        row = pg_session.get(PatientRow, patient.id)
        assert row is not None
        assert row.chart_closed_at is None

    def test_close_chart_on_soft_deleted_returns_none(self, pg_session: Session) -> None:
        """A soft-deleted row is no longer reachable via close_chart."""
        patient = _seed_patient(pg_session)
        pg_session.commit()
        repo = PostgresPatientRepository(pg_session)

        repo.delete(patient.id, _USER_ID)
        pg_session.commit()

        result = repo.close_chart(patient.id, _USER_ID, None)
        assert result is None

    def test_chart_closure_does_not_set_deleted_at(self, pg_session: Session) -> None:
        """Closing a chart must NOT advance the day-30 hard-purge clock."""
        patient = _seed_patient(pg_session)
        pg_session.commit()
        repo = PostgresPatientRepository(pg_session)

        repo.close_chart(patient.id, _USER_ID, "done")
        pg_session.commit()

        row = pg_session.get(PatientRow, patient.id)
        assert row is not None
        assert row.deleted_at is None  # Purge cron keys off this — must stay NULL.


# ─── 7. Restore a session soft-deleted on its own (PABLO-ocvu) ────────────


_OTHER_USER_ID = "88888888-8888-4888-8888-888888888888"


class TestSessionRestore:
    """``PostgresTherapySessionRepository.delete`` and ``restore`` are a pair:
    the note is tombstoned with the session's stamp and comes back with it,
    while rows stamped at any other moment are left alone."""

    def test_delete_tombstones_note_with_the_same_stamp(self, pg_session: Session) -> None:
        _seed_patient(pg_session)
        session_obj = _seed_session(pg_session)
        _seed_note(pg_session)
        pg_session.commit()
        pg_session.expire_all()

        assert PostgresTherapySessionRepository(pg_session).delete(session_obj.id, _USER_ID)
        pg_session.commit()
        pg_session.expire_all()

        s_row = pg_session.get(TherapySessionRow, session_obj.id)
        n_row = pg_session.get(NoteRow, "cccccccc-cccc-4ccc-8ccc-cccccccccccc")
        assert s_row is not None
        assert n_row is not None
        assert s_row.deleted_at is not None
        assert n_row.deleted_at == s_row.deleted_at
        # The patient is untouched: only the session and its note went.
        p_row = pg_session.get(PatientRow, "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
        assert p_row is not None
        assert p_row.deleted_at is None

    def test_restore_brings_session_and_note_back(self, pg_session: Session) -> None:
        _seed_patient(pg_session)
        session_obj = _seed_session(pg_session)
        _seed_note(pg_session)
        pg_session.commit()
        pg_session.expire_all()

        s_repo = PostgresTherapySessionRepository(pg_session)
        s_repo.delete(session_obj.id, _USER_ID)
        pg_session.commit()
        pg_session.expire_all()

        found = s_repo.get_recently_deleted(session_obj.id, _USER_ID, window_days=30)
        assert found is not None
        assert found[0].id == session_obj.id
        assert found[1] is not None

        restored = s_repo.restore(session_obj.id, _USER_ID, window_days=30)
        assert restored is not None
        assert restored.session_number == session_obj.session_number
        pg_session.commit()
        pg_session.expire_all()

        s_row = pg_session.get(TherapySessionRow, session_obj.id)
        n_row = pg_session.get(NoteRow, "cccccccc-cccc-4ccc-8ccc-cccccccccccc")
        assert s_row is not None
        assert n_row is not None
        assert s_row.deleted_at is None
        assert n_row.deleted_at is None
        # Live reads see both again.
        assert s_repo.get(session_obj.id, _USER_ID) is not None
        assert PostgresNotesRepository(pg_session).get_by_session_id(session_obj.id, _USER_ID)
        # And it has left the recently-deleted listing.
        assert s_repo.list_recently_deleted(_USER_ID, window_days=30) == []

    def test_restore_leaves_a_note_stamped_on_its_own_tombstoned(self, pg_session: Session) -> None:
        """A note deleted earlier on its own carries a different stamp and
        stays hidden when the session comes back."""
        _seed_patient(pg_session)
        session_obj = _seed_session(pg_session)
        _seed_note(pg_session)
        pg_session.commit()
        pg_session.expire_all()

        n_repo = PostgresNotesRepository(pg_session)
        n_repo.delete("cccccccc-cccc-4ccc-8ccc-cccccccccccc", _USER_ID)
        pg_session.commit()
        pg_session.expire_all()
        n_row = pg_session.get(NoteRow, "cccccccc-cccc-4ccc-8ccc-cccccccccccc")
        assert n_row is not None
        note_stamp = n_row.deleted_at
        assert note_stamp is not None

        s_repo = PostgresTherapySessionRepository(pg_session)
        s_repo.delete(session_obj.id, _USER_ID)
        pg_session.commit()
        pg_session.expire_all()
        assert s_repo.restore(session_obj.id, _USER_ID, window_days=30) is not None
        pg_session.commit()
        pg_session.expire_all()

        n_row = pg_session.get(NoteRow, "cccccccc-cccc-4ccc-8ccc-cccccccccccc")
        assert n_row is not None
        assert n_row.deleted_at == note_stamp

    def test_listing_filters_window_and_patient(self, pg_session: Session) -> None:
        _seed_patient(pg_session)
        _seed_patient(pg_session, "dddddddd-dddd-4ddd-8ddd-dddddddddddd")
        recent = _seed_session(pg_session)
        old = _seed_session(pg_session, session_id="11111111-2222-4333-8444-555555555555")
        other_chart = _seed_session(
            pg_session,
            session_id="22222222-2222-4222-8222-222222222222",
            patient_id="dddddddd-dddd-4ddd-8ddd-dddddddddddd",
        )
        pg_session.commit()
        pg_session.expire_all()

        s_repo = PostgresTherapySessionRepository(pg_session)
        for sid in (recent.id, old.id, other_chart.id):
            assert s_repo.delete(sid, _USER_ID)
        pg_session.commit()
        pg_session.expire_all()
        old_row = pg_session.get(TherapySessionRow, old.id)
        assert old_row is not None
        old_row.deleted_at = datetime.now(UTC) - timedelta(days=31)
        pg_session.commit()
        pg_session.expire_all()

        listed = s_repo.list_recently_deleted(_USER_ID, window_days=30)
        assert {s.id for s, _stamp in listed} == {recent.id, other_chart.id}
        on_chart = s_repo.list_recently_deleted(
            _USER_ID, patient_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", window_days=30
        )
        assert [s.id for s, _stamp in on_chart] == [recent.id]
        # Past the window: not listed, not fetchable, not restorable.
        assert s_repo.get_recently_deleted(old.id, _USER_ID, window_days=30) is None
        assert s_repo.restore(old.id, _USER_ID, window_days=30) is None
        old_row = pg_session.get(TherapySessionRow, old.id)
        assert old_row is not None
        assert old_row.deleted_at is not None

    def test_restore_is_scoped_to_the_patients_clinicians(self, pg_session: Session) -> None:
        _seed_patient(pg_session)
        session_obj = _seed_session(pg_session)
        pg_session.commit()
        pg_session.expire_all()
        s_repo = PostgresTherapySessionRepository(pg_session)
        s_repo.delete(session_obj.id, _USER_ID)
        pg_session.commit()
        pg_session.expire_all()

        assert s_repo.list_recently_deleted(_OTHER_USER_ID, window_days=30) == []
        assert s_repo.get_recently_deleted(session_obj.id, _OTHER_USER_ID, window_days=30) is None
        assert s_repo.restore(session_obj.id, _OTHER_USER_ID, window_days=30) is None
        row = pg_session.get(TherapySessionRow, session_obj.id)
        assert row is not None
        assert row.deleted_at is not None

    def test_restore_of_live_or_unknown_session_is_none(self, pg_session: Session) -> None:
        _seed_patient(pg_session)
        session_obj = _seed_session(pg_session)
        pg_session.commit()
        pg_session.expire_all()
        s_repo = PostgresTherapySessionRepository(pg_session)
        assert s_repo.restore(session_obj.id, _USER_ID, window_days=30) is None
        assert s_repo.restore("not-a-uuid", _USER_ID, window_days=30) is None
        assert s_repo.get_recently_deleted("not-a-uuid", _USER_ID, window_days=30) is None
