# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Tests for AuditReviewService — composes signals on top of the audit repo."""

import json
import re
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import app.services.audit_review_service as audit_review_service_mod
import pytest
from app.jobs.log_review_practice import report_header
from app.models import Patient, User
from app.models.audit import AuditAction, AuditLogEntry, ResourceType
from app.repositories.audit import InMemoryAuditRepository
from app.repositories.patient import InMemoryPatientRepository
from app.repositories.session import InMemoryTherapySessionRepository
from app.repositories.user import InMemoryUserRepository
from app.scheduling_engine.models.appointment import Appointment
from app.scheduling_engine.repositories.appointment import InMemoryAppointmentRepository
from app.services.audit_review_service import (
    BULK_DELETE_THRESHOLD,
    MIN_APPOINTMENTS_FOR_CARETEAM_CHECK,
    AuditReviewService,
    _extract_surname,
    _parse_iso,
    _percentile,
)


def _iso(ts: datetime) -> str:
    return ts.isoformat().replace("+00:00", "Z")


@pytest.fixture
def patient_repo() -> InMemoryPatientRepository:
    return InMemoryPatientRepository()


@pytest.fixture
def user_repo() -> InMemoryUserRepository:
    return InMemoryUserRepository()


@pytest.fixture
def appointment_repo() -> InMemoryAppointmentRepository:
    return InMemoryAppointmentRepository()


@pytest.fixture
def session_repo() -> InMemoryTherapySessionRepository:
    return InMemoryTherapySessionRepository()


@pytest.fixture
def service(
    audit_repo: InMemoryAuditRepository,
    patient_repo: InMemoryPatientRepository,
    user_repo: InMemoryUserRepository,
    appointment_repo: InMemoryAppointmentRepository,
    session_repo: InMemoryTherapySessionRepository,
) -> AuditReviewService:
    return AuditReviewService(
        audit_repo=audit_repo,
        patient_repo=patient_repo,
        user_repo=user_repo,
        appointment_repo=appointment_repo,
        session_repo=session_repo,
    )


def _seed_seasoned_user(audit_repo: InMemoryAuditRepository, user_id: str) -> None:
    """Give a user >= 7d of audit history so novelty checks engage."""
    audit_repo.append(
        AuditLogEntry(
            user_id=user_id,
            action=AuditAction.PATIENT_VIEWED.value,
            resource_type=ResourceType.PATIENT.value,
            resource_id="seed",
            timestamp=_iso(datetime.now(UTC) - timedelta(days=30)),
        )
    )


def _seed_min_appointments(
    appt_repo: InMemoryAppointmentRepository, user_id: str, count: int
) -> None:
    now = datetime.now(UTC)
    for i in range(count):
        appt_repo.create(
            Appointment(
                id=f"appt-warmup-{i}",
                user_id=user_id,
                patient_id=f"other-patient-{i}",
                title="warmup",
                start_at=now - timedelta(days=30 + i),
                end_at=now - timedelta(days=30 + i) + timedelta(hours=1),
                duration_minutes=60,
                status="completed",
                session_type="individual",
            )
        )


# ---------- #1 same-last-name ----------


class TestSameLastNameFlag:
    def test_fires_when_surnames_match(self, service, audit_repo, patient_repo, user_repo) -> None:
        user_repo.update(
            User(
                id="u1",
                email="jane@example.com",
                name="Jane Smith",
                created_at=datetime.now(UTC),
            )
        )
        patient_repo.create(
            Patient(
                id="p1",
                first_name="Robert",
                last_name="Smith",  # matches user's surname
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            ),
            "u1",
        )
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
            )
        )
        payload = service.compute_payload()
        assert payload.entries[0]["is_same_last_name"] is True

    def test_does_not_fire_when_surnames_differ(
        self, service, audit_repo, patient_repo, user_repo
    ) -> None:
        user_repo.update(
            User(
                id="u1",
                email="jane@example.com",
                name="Jane Smith",
                created_at=datetime.now(UTC),
            )
        )
        patient_repo.create(
            Patient(
                id="p1",
                first_name="Robert",
                last_name="Jones",
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            ),
            "u1",
        )
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
            )
        )
        payload = service.compute_payload()
        assert payload.entries[0]["is_same_last_name"] is False

    def test_extract_surname_handles_edge_cases(self) -> None:
        assert _extract_surname("Jane Smith") == "smith"
        assert _extract_surname("Jane Elizabeth Smith") == "smith"
        assert _extract_surname("Smith") == "smith"
        assert _extract_surname("") is None
        assert _extract_surname(None) is None


# ---------- #7 no-treatment-relationship ----------


class TestNoTreatmentRelationshipFlag:
    def test_fires_for_established_patient_without_appointment(
        self, service, audit_repo, patient_repo, user_repo, appointment_repo
    ) -> None:
        """Seasoned user + established patient + no appointment → flagged."""
        user_repo.update(User(id="u1", email="u@e.com", name="U", created_at=datetime.now(UTC)))
        # Patient created 30 days ago (past intake suppression window)
        patient_created_ts = datetime.now(UTC) - timedelta(days=30)
        patient_repo.create(
            Patient(
                id="p1",
                first_name="X",
                last_name="Y",
                created_at=patient_created_ts,
                updated_at=patient_created_ts,
            ),
            "u1",
        )
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_CREATED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
                timestamp=_iso(patient_created_ts),
            )
        )
        _seed_min_appointments(appointment_repo, "u1", MIN_APPOINTMENTS_FOR_CARETEAM_CHECK)
        _seed_seasoned_user(audit_repo, "u1")

        # The access itself — no appointment for this patient
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
            )
        )
        payload = service.compute_payload()
        recent = [
            e
            for e in payload.entries
            if e["patient_id"] == "p1" and e["action"] == "patient_viewed"
        ]
        assert recent[-1]["is_no_treatment_relationship"] is True

    def test_suppressed_during_patient_intake_window(
        self, service, audit_repo, patient_repo, user_repo, appointment_repo
    ) -> None:
        """Access to a just-created patient must NOT fire — intake has no
        appointments yet by definition."""
        user_repo.update(User(id="u1", email="u@e.com", name="U", created_at=datetime.now(UTC)))
        # Patient created today (inside intake suppression window)
        now = datetime.now(UTC)
        patient_repo.create(
            Patient(
                id="p1",
                first_name="X",
                last_name="Y",
                created_at=now,
                updated_at=now,
            ),
            "u1",
        )
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_CREATED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
            )
        )
        _seed_min_appointments(appointment_repo, "u1", MIN_APPOINTMENTS_FOR_CARETEAM_CHECK)
        _seed_seasoned_user(audit_repo, "u1")

        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
            )
        )
        payload = service.compute_payload()
        recent = next(
            e
            for e in payload.entries
            if e["patient_id"] == "p1" and e["action"] == "patient_viewed"
        )
        assert recent["is_no_treatment_relationship"] is False

    def test_suppressed_when_appointment_exists_nearby(
        self, service, audit_repo, patient_repo, user_repo, appointment_repo
    ) -> None:
        """Access with a scheduled appointment nearby should NOT fire."""
        user_repo.update(User(id="u1", email="u@e.com", name="U", created_at=datetime.now(UTC)))
        created = datetime.now(UTC) - timedelta(days=30)
        patient_repo.create(
            Patient(
                id="p1",
                first_name="X",
                last_name="Y",
                created_at=created,
                updated_at=created,
            ),
            "u1",
        )
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_CREATED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
                timestamp=_iso(created),
            )
        )
        _seed_min_appointments(appointment_repo, "u1", MIN_APPOINTMENTS_FOR_CARETEAM_CHECK)
        _seed_seasoned_user(audit_repo, "u1")
        # Appointment within ±7 days of now
        appointment_repo.create(
            Appointment(
                id="a-today",
                user_id="u1",
                patient_id="p1",
                title="session",
                start_at=datetime.now(UTC) + timedelta(hours=2),
                end_at=datetime.now(UTC) + timedelta(hours=3),
                duration_minutes=60,
                status="scheduled",
                session_type="individual",
            )
        )
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
            )
        )
        payload = service.compute_payload()
        recent = next(
            e
            for e in payload.entries
            if e["patient_id"] == "p1" and e["action"] == "patient_viewed"
        )
        assert recent["is_no_treatment_relationship"] is False

    def test_suppressed_during_system_warmup(
        self, service, audit_repo, patient_repo, user_repo, appointment_repo
    ) -> None:
        """If the user has < MIN_APPOINTMENTS_FOR_CARETEAM_CHECK total
        appointments, flag must NOT fire."""
        user_repo.update(User(id="u1", email="u@e.com", name="U", created_at=datetime.now(UTC)))
        created = datetime.now(UTC) - timedelta(days=30)
        patient_repo.create(
            Patient(
                id="p1",
                first_name="X",
                last_name="Y",
                created_at=created,
                updated_at=created,
            ),
            "u1",
        )
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_CREATED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
                timestamp=_iso(created),
            )
        )
        _seed_seasoned_user(audit_repo, "u1")
        # NOTE: no appointments seeded — system is cold
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
            )
        )
        payload = service.compute_payload()
        recent = next(
            e
            for e in payload.entries
            if e["patient_id"] == "p1" and e["action"] == "patient_viewed"
        )
        assert recent["is_no_treatment_relationship"] is False


# ---------- #5 bulk delete ----------


class TestBulkDelete:
    def test_fires_above_threshold(self, service, audit_repo, user_repo) -> None:
        user_repo.update(User(id="u1", email="u@e.com", name="U", created_at=datetime.now(UTC)))
        for i in range(BULK_DELETE_THRESHOLD + 1):
            audit_repo.append(
                AuditLogEntry(
                    user_id="u1",
                    action=AuditAction.PATIENT_DELETED.value,
                    resource_type=ResourceType.PATIENT.value,
                    resource_id=f"p{i}",
                    patient_id=f"p{i}",
                )
            )
        payload = service.compute_payload()
        alerts = [a for a in payload.user_aggregates if a["alert"] == "bulk_delete"]
        assert len(alerts) == 1
        assert alerts[0]["user_id"] == "u1"
        assert alerts[0]["count"] == BULK_DELETE_THRESHOLD + 1

    def test_does_not_fire_below_threshold(self, service, audit_repo, user_repo) -> None:
        user_repo.update(User(id="u1", email="u@e.com", name="U", created_at=datetime.now(UTC)))
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_DELETED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
            )
        )
        payload = service.compute_payload()
        assert all(a["alert"] != "bulk_delete" for a in payload.user_aggregates)


# ---------- #4 export rate ----------


class TestExportRateAlert:
    def test_fires_when_today_exceeds_p95(self, service, audit_repo, user_repo) -> None:
        user_repo.update(User(id="u1", email="u@e.com", name="U", created_at=datetime.now(UTC)))
        # Baseline: 20 days of 0-1 exports/day (P95 should be ~1)
        now = datetime.now(UTC)
        for d in range(2, 22):
            if d % 4 == 0:  # one export every 4 days
                audit_repo.append(
                    AuditLogEntry(
                        user_id="u1",
                        action=AuditAction.PATIENT_EXPORTED.value,
                        resource_type=ResourceType.PATIENT.value,
                        resource_id="p",
                        patient_id="p",
                        timestamp=_iso(now - timedelta(days=d)),
                    )
                )
        # Today: 10 exports — way above P95
        for _ in range(10):
            audit_repo.append(
                AuditLogEntry(
                    user_id="u1",
                    action=AuditAction.PATIENT_EXPORTED.value,
                    resource_type=ResourceType.PATIENT.value,
                    resource_id="p",
                    patient_id="p",
                )
            )
        payload = service.compute_payload()
        alerts = [a for a in payload.user_aggregates if a["alert"] == "high_export_rate"]
        assert len(alerts) == 1
        assert alerts[0]["count"] == 10

    def test_suppressed_during_user_warmup(self, service, audit_repo, user_repo) -> None:
        """User whose first activity is < MIN_BASELINE_DAYS_FOR_EXPORT_RATE
        ago must not trigger an export-rate alert — not enough history."""
        user_repo.update(User(id="u1", email="u@e.com", name="U", created_at=datetime.now(UTC)))
        now = datetime.now(UTC)
        # First activity 3 days ago — well inside warmup
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p",
                patient_id="p",
                timestamp=_iso(now - timedelta(days=3)),
            )
        )
        for _ in range(10):
            audit_repo.append(
                AuditLogEntry(
                    user_id="u1",
                    action=AuditAction.PATIENT_EXPORTED.value,
                    resource_type=ResourceType.PATIENT.value,
                    resource_id="p",
                    patient_id="p",
                )
            )
        payload = service.compute_payload()
        assert all(a["alert"] != "high_export_rate" for a in payload.user_aggregates)


# ---------- helpers ----------


class TestPercentile:
    def test_p95_of_empty_is_zero(self) -> None:
        assert _percentile([], 95) == 0.0

    def test_p95_of_single(self) -> None:
        assert _percentile([7], 95) == 7.0

    def test_p95_returns_upper_bound(self) -> None:
        values = [1, 1, 1, 2, 2, 2, 3, 3, 4, 10]
        result = _percentile(values, 95)
        assert result >= 4  # well above the median


# ---------- internal-actor annotation ----------


class TestInternalActorAnnotation:
    def test_entries_flagged_for_listed_user(self, service, audit_repo, user_repo) -> None:
        user_repo.update(
            User(id="bot", email="bot@e.com", name="Bot", created_at=datetime.now(UTC))
        )
        audit_repo.append(
            AuditLogEntry(
                user_id="bot",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
            )
        )
        payload = service.compute_payload(internal_actor_user_ids={"bot"})
        assert payload.entries[0]["is_internal_actor"] is True

    def test_entries_not_flagged_for_unlisted_user(self, service, audit_repo, user_repo) -> None:
        user_repo.update(User(id="u1", email="u@e.com", name="U", created_at=datetime.now(UTC)))
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
            )
        )
        payload = service.compute_payload(internal_actor_user_ids={"bot"})
        assert payload.entries[0]["is_internal_actor"] is False

    def test_default_marks_every_actor_external(self, service, audit_repo, user_repo) -> None:
        user_repo.update(User(id="u1", email="u@e.com", name="U", created_at=datetime.now(UTC)))
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
            )
        )
        payload = service.compute_payload()
        assert payload.entries[0]["is_internal_actor"] is False

    def test_aggregates_flagged_for_listed_user(self, service, audit_repo, user_repo) -> None:
        user_repo.update(
            User(id="bot", email="bot@e.com", name="Bot", created_at=datetime.now(UTC))
        )
        for i in range(BULK_DELETE_THRESHOLD + 1):
            audit_repo.append(
                AuditLogEntry(
                    user_id="bot",
                    action=AuditAction.PATIENT_DELETED.value,
                    resource_type=ResourceType.PATIENT.value,
                    resource_id=f"p{i}",
                    patient_id=f"p{i}",
                )
            )
        payload = service.compute_payload(internal_actor_user_ids={"bot"})
        alerts = [a for a in payload.user_aggregates if a["alert"] == "bulk_delete"]
        assert len(alerts) == 1
        assert alerts[0]["is_internal_actor"] is True


class TestInternalActorByEmailPattern:
    """A reserved identity is minted per run, so an id list can never name it.

    Registering by address shape is what makes an ephemeral automated actor
    recognisable at all; without it every run of a test suite reads as a
    brand-new account doing machine-paced work against fresh records, which
    is indistinguishable from the insider-threat shape the review exists to
    catch.
    """

    E2E = re.compile(r"^e2etest-[0-9a-f]{8}@pablo\.health$")

    def _viewed(self, audit_repo, user_id: str) -> None:
        audit_repo.append(
            AuditLogEntry(
                user_id=user_id,
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
            )
        )

    def test_matching_address_is_an_internal_actor(self, service, audit_repo, user_repo) -> None:
        user_repo.update(
            User(
                id="runner",
                email="e2etest-deadbeef@pablo.health",
                name="Runner",
                created_at=datetime.now(UTC),
            )
        )
        self._viewed(audit_repo, "runner")

        payload = service.compute_payload(internal_actor_email_pattern=self.E2E)

        assert payload.entries[0]["is_internal_actor"] is True

    def test_a_real_address_is_never_matched(self, service, audit_repo, user_repo) -> None:
        user_repo.update(
            User(
                id="u1",
                email="therapist@example.com",
                name="U",
                created_at=datetime.now(UTC),
            )
        )
        self._viewed(audit_repo, "u1")

        payload = service.compute_payload(internal_actor_email_pattern=self.E2E)

        assert payload.entries[0]["is_internal_actor"] is False

    def test_a_lookalike_address_is_never_matched(self, service, audit_repo, user_repo) -> None:
        """The pattern is anchored and names a domain the deployment owns.

        An address that merely starts the same, or wears the prefix on some
        other domain, must not inherit the exemption — that is the whole
        reason this is a pinned pattern and not a substring test.
        """
        for index, address in enumerate(
            (
                "e2etest-deadbeef@attacker.example",
                "not-e2etest-deadbeef@pablo.health",
                "e2etest-deadbeef@pablo.health.attacker.example",
                "e2etest-zzzzzzzz@pablo.health",
            )
        ):
            user_id = f"look{index}"
            user_repo.update(
                User(id=user_id, email=address, name="L", created_at=datetime.now(UTC))
            )
            self._viewed(audit_repo, user_id)

        payload = service.compute_payload(internal_actor_email_pattern=self.E2E)

        assert [entry["is_internal_actor"] for entry in payload.entries] == [False] * 4

    def test_withholding_the_pattern_registers_nobody(self, service, audit_repo, user_repo) -> None:
        """Production withholds the pattern, so the same address is ordinary."""
        user_repo.update(
            User(
                id="runner",
                email="e2etest-deadbeef@pablo.health",
                name="Runner",
                created_at=datetime.now(UTC),
            )
        )
        self._viewed(audit_repo, "runner")

        payload = service.compute_payload(internal_actor_email_pattern=None)

        assert payload.entries[0]["is_internal_actor"] is False


# A wide window so fixed-date rows below are always in-range; baseline stays
# thin (single row) so novelty self-suppresses and doesn't add noise.
_WIDE_WINDOW = 24 * 3650


def _ts(hour: int) -> str:
    return _iso(datetime(2026, 6, 1, hour, 0, tzinfo=UTC))


def _recent(hour: int) -> str:
    """A timestamp ~2 days old at a fixed UTC ``hour``. Recent enough that the
    user stays under the 7-day baseline (novelty self-suppresses), while the
    hour is controlled so off-hours is deterministic regardless of wall clock.
    Pair with a window of a few days so the row stays in range."""
    base = (datetime.now(UTC) - timedelta(days=2)).replace(
        hour=hour, minute=0, second=0, microsecond=0
    )
    return _iso(base)


_FEW_DAYS = 24 * 5


class TestUnauthorizedAccess:
    def test_flagged_when_no_live_grant(self, service, audit_repo, patient_repo) -> None:
        # Patient created/granted to the owner u_owner; u_snoop reads it.
        patient_repo.create(
            Patient(
                id="p1",
                first_name="A",
                last_name="B",
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            ),
            "u_owner",
        )
        audit_repo.append(
            AuditLogEntry(
                user_id="u_snoop",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
                timestamp=_ts(18),
            )
        )
        payload = service.compute_payload(window_hours=_WIDE_WINDOW)
        assert payload.entries[0]["is_unauthorized_access"] is True

    def test_not_flagged_when_grant_present(self, service, audit_repo, patient_repo) -> None:
        patient_repo.create(
            Patient(
                id="p1",
                first_name="A",
                last_name="B",
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            ),
            "u1",
        )
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
                timestamp=_ts(18),
            )
        )
        payload = service.compute_payload(window_hours=_WIDE_WINDOW)
        assert payload.entries[0]["is_unauthorized_access"] is False

    def test_live_grant_pairs_batches_the_grant_check(self, patient_repo) -> None:
        # Direct contract for the batched grant lookup the reviewer uses: only
        # pairs with a live grant come back; an empty input short-circuits.
        patient_repo.create(
            Patient(
                id="p1",
                first_name="A",
                last_name="B",
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            ),
            "u1",
        )
        result = patient_repo.live_grant_pairs({("u1", "p1"), ("u1", "p2"), ("u2", "p1")})
        assert result == {("u1", "p1")}
        assert patient_repo.live_grant_pairs(set()) == set()

    def test_internal_actor_is_exempt(self, service, audit_repo) -> None:
        # No grant anywhere, but the actor is a registered internal identity.
        audit_repo.append(
            AuditLogEntry(
                user_id="bot",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
                timestamp=_ts(18),
            )
        )
        payload = service.compute_payload(
            window_hours=_WIDE_WINDOW, internal_actor_user_ids={"bot"}
        )
        assert payload.entries[0]["is_unauthorized_access"] is False


class TestForeignActor:
    def test_alert_when_user_not_in_roster(self, service, audit_repo) -> None:
        audit_repo.append(
            AuditLogEntry(
                user_id="outsider",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
                timestamp=_ts(18),
            )
        )
        payload = service.compute_payload(window_hours=_WIDE_WINDOW, authorized_user_ids={"member"})
        foreign = [a for a in payload.user_aggregates if a["alert"] == "foreign_actor"]
        assert len(foreign) == 1
        assert foreign[0]["user_id"] == "outsider"

    def test_no_alert_for_roster_member(self, service, audit_repo) -> None:
        audit_repo.append(
            AuditLogEntry(
                user_id="member",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
                timestamp=_ts(18),
            )
        )
        payload = service.compute_payload(window_hours=_WIDE_WINDOW, authorized_user_ids={"member"})
        assert not [a for a in payload.user_aggregates if a["alert"] == "foreign_actor"]

    def test_skipped_when_no_roster(self, service, audit_repo) -> None:
        # None roster (self-hosted single-tenant) → never guesses.
        audit_repo.append(
            AuditLogEntry(
                user_id="whoever",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
                timestamp=_ts(18),
            )
        )
        payload = service.compute_payload(window_hours=_WIDE_WINDOW, authorized_user_ids=None)
        assert not [a for a in payload.user_aggregates if a["alert"] == "foreign_actor"]

    def test_internal_actor_not_foreign(self, service, audit_repo) -> None:
        audit_repo.append(
            AuditLogEntry(
                user_id="bot",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
                timestamp=_ts(18),
            )
        )
        payload = service.compute_payload(
            window_hours=_WIDE_WINDOW,
            authorized_user_ids={"member"},
            internal_actor_user_ids={"bot"},
        )
        assert not [a for a in payload.user_aggregates if a["alert"] == "foreign_actor"]


class TestDeterministicGate:
    def test_routine_window_needs_no_model(self, service, audit_repo, patient_repo) -> None:
        # Grant-backed, normal-hours, ordinary read by an in-roster user.
        patient_repo.create(
            Patient(
                id="p1",
                first_name="A",
                last_name="B",
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            ),
            "u1",
        )
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
                timestamp=_recent(18),
            )
        )
        payload = service.compute_payload(window_hours=_FEW_DAYS, authorized_user_ids={"u1"})
        assert payload.summary["needs_model_review"] is False
        assert payload.summary["total_entries"] == 1

    def test_unauthorized_access_trips_gate(self, service, audit_repo) -> None:
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
                timestamp=_ts(18),
            )
        )
        payload = service.compute_payload(window_hours=_WIDE_WINDOW, authorized_user_ids={"u1"})
        # No grant → unauthorized → window must reach the model.
        assert payload.summary["needs_model_review"] is True

    def test_off_hours_detection(self, service) -> None:
        assert service._is_off_hours({"timestamp": _ts(8)}) is True  # in 6-11 UTC
        assert service._is_off_hours({"timestamp": _ts(18)}) is False

    def test_curation_caps_and_summarizes(
        self, service, audit_repo, patient_repo, monkeypatch
    ) -> None:
        monkeypatch.setattr(audit_review_service_mod, "MAX_MODEL_ENTRIES", 3)
        # 5 routine grant-backed reads + 1 unauthorized (flagged).
        patient_repo.create(
            Patient(
                id="p1",
                first_name="A",
                last_name="B",
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            ),
            "u1",
        )
        for i in range(5):
            audit_repo.append(
                AuditLogEntry(
                    user_id="u1",
                    action=AuditAction.PATIENT_VIEWED.value,
                    resource_type=ResourceType.PATIENT.value,
                    resource_id="p1",
                    patient_id="p1",
                    timestamp=_recent(12 + (i % 4)),
                ),
            )
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p_other",
                patient_id="p_other",
                timestamp=_recent(18),
            ),
        )
        payload = service.compute_payload(window_hours=_FEW_DAYS, authorized_user_ids={"u1"})
        # Full volume reported, payload capped, omitted tail accounted for.
        assert payload.summary["total_entries"] == 6
        assert payload.summary["entries_sent"] <= 3
        assert payload.summary["entries_omitted"] >= 1
        # The flagged (unauthorized) row on p_other survives curation.
        assert any(
            e.get("patient_id") == "p_other" and e["is_unauthorized_access"]
            for e in payload.entries
        )


class TestMonthlyDiscovery:
    def _seed_routine(self, audit_repo, patient_repo, n: int, patients: int) -> None:
        for p in range(patients):
            patient_repo.create(
                Patient(
                    id=f"p{p}",
                    first_name="A",
                    last_name="B",
                    created_at=datetime.now(UTC),
                    updated_at=datetime.now(UTC),
                ),
                "u1",
            )
        for i in range(n):
            audit_repo.append(
                AuditLogEntry(
                    user_id="u1",
                    action=AuditAction.PATIENT_VIEWED.value,
                    resource_type=ResourceType.PATIENT.value,
                    resource_id=f"p{i % patients}",
                    patient_id=f"p{i % patients}",
                    timestamp=_recent(15),
                )
            )

    def test_monthly_high_ratio_routes_to_model(self, service, audit_repo, patient_repo) -> None:
        # 60 routine reads over 1 patient → ratio 60, volume 60 — concentrated.
        self._seed_routine(audit_repo, patient_repo, n=60, patients=1)
        payload = service.compute_payload(
            window_hours=_FEW_DAYS, authorized_user_ids={"u1"}, review_mode="monthly"
        )
        assert payload.summary["needs_model_review"] is True
        assert payload.summary["model_review_reason"] == "monthly_discovery"

    def test_daily_does_not_escalate_on_volume(self, service, audit_repo, patient_repo) -> None:
        # Same activity, daily mode → routine, no model call.
        self._seed_routine(audit_repo, patient_repo, n=60, patients=1)
        payload = service.compute_payload(
            window_hours=_FEW_DAYS, authorized_user_ids={"u1"}, review_mode="daily"
        )
        assert payload.summary["needs_model_review"] is False

    def test_monthly_empty_stays_routine(self, service, audit_repo, patient_repo) -> None:
        # Zero activity → nothing to discover; the deterministic clean report
        # covers it, no model call.
        self._seed_routine(audit_repo, patient_repo, n=0, patients=1)
        payload = service.compute_payload(
            window_hours=_FEW_DAYS, authorized_user_ids={"u1"}, review_mode="monthly"
        )
        assert payload.summary["needs_model_review"] is False
        assert payload.summary["model_review_reason"] == "none"

    def test_monthly_distributed_activity_still_reviewed(
        self, service, audit_repo, patient_repo
    ) -> None:
        # All-substantive policy: distributed activity (60 reads over 60
        # patients, ratio 1) is still reviewed monthly — not only concentrated
        # tenants. ACCESS_RATIO=0 is the default; raising it would narrow this.
        self._seed_routine(audit_repo, patient_repo, n=60, patients=60)
        payload = service.compute_payload(
            window_hours=_FEW_DAYS, authorized_user_ids={"u1"}, review_mode="monthly"
        )
        assert payload.summary["needs_model_review"] is True
        assert payload.summary["model_review_reason"] == "monthly_discovery"

    def test_monthly_ratio_lever_narrows_when_raised(
        self, service, audit_repo, patient_repo, monkeypatch
    ) -> None:
        # Cost lever: raising ACCESS_RATIO narrows the monthly pass to
        # concentrated-access tenants. Distributed activity (ratio 1) then
        # stays routine.
        monkeypatch.setattr(audit_review_service_mod, "MONTHLY_REVIEW_ACCESS_RATIO", 20.0)
        self._seed_routine(audit_repo, patient_repo, n=60, patients=60)
        payload = service.compute_payload(
            window_hours=_FEW_DAYS, authorized_user_ids={"u1"}, review_mode="monthly"
        )
        assert payload.summary["needs_model_review"] is False

    def test_anomaly_reason_wins_over_monthly(self, service, audit_repo) -> None:
        # An unauthorized access in a monthly window → reason is the anomaly,
        # not the discovery pass.
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="px",
                patient_id="px",
                timestamp=_recent(15),
            )
        )
        payload = service.compute_payload(
            window_hours=_FEW_DAYS, authorized_user_ids={"u1"}, review_mode="monthly"
        )
        assert payload.summary["model_review_reason"] == "anomaly"


class TestSingleClinicianRelationshipFlags:
    """In a one-clinician practice the relationship flags are evidence only."""

    def _seed_same_surname_view(self, audit_repo, patient_repo, user_repo) -> None:  # type: ignore[no-untyped-def]
        user_repo.update(
            User(id="u1", email="jane@example.com", name="Jane Smith", created_at=datetime.now(UTC))
        )
        patient_repo.create(
            Patient(
                id="p1",
                first_name="Robert",
                last_name="Smith",
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            ),
            "u1",
        )
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
                timestamp=_recent(18),
            )
        )

    @pytest.mark.parametrize(
        ("members", "internal", "single"),
        [
            ({"u1"}, set(), True),
            ({"u1", "e2e-bot"}, {"e2e-bot"}, True),
            ({"u1", "associate"}, set(), False),
            (None, set(), False),
        ],
    )
    def test_practice_shape_decides_whether_same_surname_alarms(  # type: ignore[no-untyped-def]
        self, service, audit_repo, patient_repo, user_repo, members, internal, single
    ) -> None:
        self._seed_same_surname_view(audit_repo, patient_repo, user_repo)
        payload = service.compute_payload(
            window_hours=_FEW_DAYS,
            authorized_user_ids={"u1", "associate", "e2e-bot"},
            internal_actor_user_ids=internal,
            practice_member_ids=members,
        )
        # The flag stays on the row, and the row is still shipped as evidence.
        assert payload.entries[0]["is_same_last_name"] is True
        assert payload.summary["single_clinician_practice"] is single
        assert payload.summary["needs_model_review"] is not single
        assert payload.summary["informational_flags"] == (
            {"is_same_last_name": 1} if single else {}
        )

    def test_no_treatment_relationship_is_informational_too(  # type: ignore[no-untyped-def]
        self, service, audit_repo, patient_repo, user_repo, monkeypatch
    ) -> None:
        self._seed_same_surname_view(audit_repo, patient_repo, user_repo)
        monkeypatch.setattr(service, "_has_no_treatment_relationship", lambda *_a, **_k: True)
        payload = service.compute_payload(
            window_hours=_FEW_DAYS, authorized_user_ids={"u1"}, practice_member_ids={"u1"}
        )
        assert payload.summary["needs_model_review"] is False
        assert payload.summary["informational_flags"] == {
            "is_same_last_name": 1,
            "is_no_treatment_relationship": 1,
        }

    def test_other_signals_still_alarm_in_a_single_clinician_practice(  # type: ignore[no-untyped-def]
        self, service, audit_repo, patient_repo, user_repo
    ) -> None:
        self._seed_same_surname_view(audit_repo, patient_repo, user_repo)
        audit_repo.append(
            AuditLogEntry(
                user_id="u1",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p-ungranted",
                patient_id="p-ungranted",
                timestamp=_recent(18),
            )
        )
        payload = service.compute_payload(
            window_hours=_FEW_DAYS, authorized_user_ids={"u1"}, practice_member_ids={"u1"}
        )
        assert payload.summary["needs_model_review"] is True
        assert payload.summary["model_review_reason"] == "anomaly"


class TestActorsAndWindow:
    """The payload names the workforce behind each user_id, never a client."""

    def _seed(self, audit_repo, patient_repo, user_repo) -> None:  # type: ignore[no-untyped-def]
        user_repo.update(
            User(id="u1", email="Jane@Example.com", name="Jane Smith", created_at=datetime.now(UTC))
        )
        patient_repo.create(
            Patient(
                id="p1",
                first_name="Zebulon",
                last_name="Smith",
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            ),
            "u1",
        )
        for hour in (14, 15):
            audit_repo.append(
                AuditLogEntry(
                    user_id="u1",
                    action=AuditAction.PATIENT_VIEWED.value,
                    resource_type=ResourceType.PATIENT.value,
                    resource_id="p1",
                    patient_id="p1",
                    timestamp=_recent(hour),
                )
            )
        # A user since deleted: their rows remain, their account does not.
        audit_repo.append(
            AuditLogEntry(
                user_id="gone",
                action=AuditAction.PATIENT_VIEWED.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
                timestamp=_recent(16),
            )
        )

    def test_actor_carries_name_email_role_owner_and_spans(  # type: ignore[no-untyped-def]
        self, service, audit_repo, patient_repo, user_repo
    ) -> None:
        self._seed(audit_repo, patient_repo, user_repo)
        payload = service.compute_payload(
            window_hours=_FEW_DAYS,
            authorized_user_ids={"u1", "u2"},
            practice_member_ids={"u1", "u2"},
            practice_owner_email="jane@example.com",
            display_timezone=ZoneInfo("America/New_York"),
        )
        jane = payload.actors["u1"]
        assert payload.people["u1"] == {"name": "Jane Smith", "email": "Jane@Example.com"}
        assert "name" not in jane
        assert jane["role"] == "practice member"
        assert jane["is_practice_owner"] is True
        start, end = (_parse_iso(_recent(h)) for h in (14, 15))
        ny = ZoneInfo("America/New_York")
        f = "%Y-%m-%d %H:%M"
        assert jane["flagged_span"] == (
            f"{start:{f}} → {end:{f}} UTC "
            f"({start.astimezone(ny):{f}} → {end.astimezone(ny):{f}} America/New_York)"
        )
        assert jane["activity_span"] == jane["flagged_span"]

    def test_informational_rows_do_not_flag_a_solo_clinician(  # type: ignore[no-untyped-def]
        self, service, audit_repo, patient_repo, user_repo
    ) -> None:
        self._seed(audit_repo, patient_repo, user_repo)
        payload = service.compute_payload(
            window_hours=_FEW_DAYS, authorized_user_ids={"u1"}, practice_member_ids={"u1"}
        )
        assert payload.summary["informational_flags"] == {"is_same_last_name": 2}
        assert payload.actors["u1"]["flagged_span"] is None
        assert payload.actors["u1"]["activity_span"] is not None
        assert payload.actors["gone"]["flagged_span"] is not None

    def test_deleted_account_is_named_as_such(  # type: ignore[no-untyped-def]
        self, service, audit_repo, patient_repo, user_repo
    ) -> None:
        self._seed(audit_repo, patient_repo, user_repo)
        payload = service.compute_payload(
            window_hours=_FEW_DAYS, authorized_user_ids={"u1"}, practice_member_ids={"u1"}
        )
        gone = payload.actors["gone"]
        assert payload.people["gone"] == {"name": None, "email": None}
        assert gone["role"] == "deleted or unknown account"
        assert gone["is_practice_owner"] is False
        # Off the roster, so flagged (foreign actor); shown in UTC only by default.
        assert gone["flagged_span"].endswith("UTC")

    def test_role_without_a_roster_says_so(
        self, service, audit_repo, patient_repo, user_repo
    ) -> None:  # type: ignore[no-untyped-def]
        self._seed(audit_repo, patient_repo, user_repo)
        payload = service.compute_payload(window_hours=_FEW_DAYS)
        assert payload.actors["u1"]["role"] == "roster unavailable"

    def test_monthly_window_states_thirty_days_of_dates(self, service) -> None:  # type: ignore[no-untyped-def]
        payload = service.compute_payload(window_hours=720, review_mode="monthly")
        window = payload.summary["review_window"]
        now = datetime.now(UTC)
        assert window["hours"] == 720
        assert window["span"].startswith(f"{(now - timedelta(hours=720)):%Y-%m-%d}")
        assert f"→ {now:%Y-%m-%d}" in window["span"]

    def test_no_name_in_the_payload_and_no_client_name_in_the_report(  # type: ignore[no-untyped-def]
        self, service, audit_repo, patient_repo, user_repo
    ) -> None:
        self._seed(audit_repo, patient_repo, user_repo)
        result = service.compute_payload(
            window_hours=_FEW_DAYS,
            authorized_user_ids={"u1", "u2"},
            practice_member_ids={"u1", "u2"},
        )
        payload = result.to_dict()
        # The model's input carries no person's name: with is_same_last_name,
        # the user's surname would be the client's.
        assert "Zebulon" not in json.dumps(payload)
        assert "Jane" not in json.dumps(payload)
        header = report_header({**payload, "people": result.people})
        assert "Jane Smith <Jane@Example.com>" in header
        assert "Zebulon" not in header

    @pytest.mark.parametrize(
        ("internal", "admin", "role"),
        [
            ({"u1"}, False, "internal actor"),
            (set(), True, "platform admin"),
            (set(), False, "not on this practice's roster"),
        ],
    )
    def test_role_for_users_who_are_not_members(  # type: ignore[no-untyped-def]
        self, service, audit_repo, patient_repo, user_repo, internal, admin, role
    ) -> None:
        self._seed(audit_repo, patient_repo, user_repo)
        user = user_repo.get("u1")
        user.is_platform_admin = admin
        user_repo.update(user)
        payload = service.compute_payload(
            window_hours=_FEW_DAYS,
            internal_actor_user_ids=internal,
            practice_member_ids={"someone-else"},
        )
        assert payload.actors["u1"]["role"] == role
