# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""An automated actor registered for some practices is internal there only.

Registration is by authenticated id: a caller that names itself in a header
is still judged on behaviour. The same actor in any other practice raises an
``internal_actor_out_of_scope`` alert, and the report is never rated below
MEDIUM for it.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from app.jobs import hipaa_log_review, log_review_windows
from app.jobs.review_severity import hold_at_medium, parse_severity
from app.models import User
from app.models.audit import AuditAction, AuditLogEntry, ResourceType
from app.repositories.audit import InMemoryAuditRepository
from app.repositories.patient import InMemoryPatientRepository
from app.repositories.session import InMemoryTherapySessionRepository
from app.repositories.user import InMemoryUserRepository
from app.scheduling_engine.repositories.appointment import InMemoryAppointmentRepository
from app.services.audit_review_service import AuditReviewService
from app.services.internal_actor_scope import OUT_OF_SCOPE_ALERT, actors_for

HARNESS = "6f50d6df-1dc6-4ce1-861e-eb2aed7b029e"
TEST_PRACTICE = "practice_smoke"
REAL_PRACTICE = "practice_clinic"
_DAY = log_review_windows.ReviewWindow(
    datetime(2026, 12, 7, 12, tzinfo=UTC), datetime(2026, 12, 8, 12, tzinfo=UTC)
)


class TestActorsFor:
    def test_a_bare_id_is_internal_everywhere(self) -> None:
        assert actors_for(f" {HARNESS} ,, ", REAL_PRACTICE) == ({HARNESS}, set())

    def test_a_scoped_id_is_internal_in_its_practice(self) -> None:
        assert actors_for(f"{HARNESS}@{TEST_PRACTICE}", TEST_PRACTICE) == ({HARNESS}, set())

    def test_a_scoped_id_is_out_of_scope_anywhere_else(self) -> None:
        assert actors_for(f"{HARNESS}@{TEST_PRACTICE}", REAL_PRACTICE) == (set(), {HARNESS})

    def test_each_entry_adds_a_practice(self) -> None:
        raw = f"{HARNESS}@{TEST_PRACTICE}, {HARNESS} @ practice_second"
        assert actors_for(raw, "practice_second") == ({HARNESS}, set())
        assert actors_for(raw, REAL_PRACTICE) == (set(), {HARNESS})

    def test_an_empty_scope_is_internal_nowhere(self) -> None:
        assert actors_for(f"{HARNESS}@", REAL_PRACTICE) == (set(), {HARNESS})

    def test_a_bare_entry_beside_a_scoped_one_wins(self) -> None:
        assert actors_for(f"{HARNESS}@{TEST_PRACTICE},{HARNESS}", REAL_PRACTICE) == (
            {HARNESS},
            set(),
        )


def _payload(
    user_id: str,
    schema: str,
    *,
    roster: set[str] | None = None,
    pattern: re.Pattern[str] | None = None,
) -> dict:  # type: ignore[type-arg]
    """Review one patient created and viewed by ``user_id``, as the job does for ``schema``."""
    audit, users = InMemoryAuditRepository(), InMemoryUserRepository()
    users.update(User(id=user_id, email="runner@example.com", name="R", created_at=_DAY.start))
    for action in (AuditAction.PATIENT_CREATED, AuditAction.PATIENT_VIEWED):
        audit.append(
            AuditLogEntry(
                user_id=user_id,
                action=action.value,
                resource_type=ResourceType.PATIENT.value,
                resource_id="p1",
                patient_id="p1",
                user_agent="practice-harness",
            )
        )
    internal, out_of_scope = actors_for(f"{HARNESS}@{TEST_PRACTICE}", schema)
    service = AuditReviewService(
        audit_repo=audit,
        patient_repo=InMemoryPatientRepository(),
        user_repo=users,
        appointment_repo=InMemoryAppointmentRepository(),
        session_repo=InMemoryTherapySessionRepository(),
    )
    return service.compute_payload(
        internal_actor_user_ids=internal,
        out_of_scope_actor_ids=out_of_scope,
        authorized_user_ids=roster,
        internal_actor_email_pattern=pattern,
    ).to_dict()


class TestReviewPayload:
    def test_the_harness_is_internal_in_its_test_practice(self) -> None:
        payload = _payload(HARNESS, TEST_PRACTICE)

        assert all(e["is_internal_actor"] for e in payload["entries"])
        assert payload["user_aggregates"] == []

    def test_the_harness_in_a_real_practice_raises_an_alert(self) -> None:
        payload = _payload(HARNESS, REAL_PRACTICE)

        assert not any(e["is_internal_actor"] for e in payload["entries"])
        assert [
            (a["alert"], a["count"], a["is_internal_actor"]) for a in payload["user_aggregates"]
        ] == [(OUT_OF_SCOPE_ALERT, 2, False)]
        assert payload["summary"]["needs_model_review"] is True

    def test_off_the_roster_it_is_a_foreign_actor_too(self) -> None:
        payload = _payload(HARNESS, REAL_PRACTICE, roster={"clinician"})

        alerts = {a["alert"] for a in payload["user_aggregates"]}
        assert alerts == {OUT_OF_SCOPE_ALERT, "foreign_actor"}

    def test_an_address_pattern_does_not_bring_it_back(self) -> None:
        payload = _payload(HARNESS, REAL_PRACTICE, pattern=re.compile("^runner@"))

        assert not any(e["is_internal_actor"] for e in payload["entries"])
        assert [a["alert"] for a in payload["user_aggregates"]] == [OUT_OF_SCOPE_ALERT]

    def test_the_harness_user_agent_alone_registers_nothing(self) -> None:
        payload = _payload("someone-else", TEST_PRACTICE, roster=set())

        assert not any(e["is_internal_actor"] for e in payload["entries"])
        assert [a["alert"] for a in payload["user_aggregates"]] == ["foreign_actor"]


_ALERT = [{"user_id": HARNESS, "alert": OUT_OF_SCOPE_ALERT, "count": 2}]


class TestHeldAtMedium:
    @pytest.mark.parametrize("model_says", ["LOW", "NONE"])
    def test_a_lower_rating_is_raised_to_medium(self, model_says: str) -> None:
        report, severity = hold_at_medium(f"Overall severity: {model_says}\n", model_says, _ALERT)

        assert severity == "MEDIUM"
        assert parse_severity(report) == "MEDIUM"

    def test_a_high_rating_stays_high(self) -> None:
        assert hold_at_medium("Overall severity: HIGH\n", "HIGH", _ALERT)[1] == "HIGH"

    def test_without_the_alert_the_rating_stands(self) -> None:
        other = [{"user_id": "u", "alert": "bulk_delete"}]
        assert hold_at_medium("Overall severity: LOW\n", "LOW", other) == (
            "Overall severity: LOW\n",
            "LOW",
        )


class TestJobWiring:
    def test_the_job_scopes_actors_to_the_practice_it_reviews(self) -> None:
        with (
            patch("app.settings.get_settings") as get_settings,
            patch("app.db.create_standalone_session"),
            patch.object(hipaa_log_review, "practice_roster", return_value=None),
            patch.object(hipaa_log_review, "practice_record", return_value={"owner_email": None}),
            patch("app.services.refill_turnaround.owner_and_zone", return_value=(None, UTC)),
            patch("app.services.audit_review_service.AuditReviewService") as service_cls,
        ):
            get_settings.return_value.internal_actor_user_ids_raw = f"{HARNESS}@{TEST_PRACTICE}"
            hipaa_log_review._load_review_payload(REAL_PRACTICE, _DAY)

        kwargs = service_cls.return_value.compute_payload.call_args.kwargs
        assert (kwargs["internal_actor_user_ids"], kwargs["out_of_scope_actor_ids"]) == (
            set(),
            {HARNESS},
        )

    def test_a_low_model_report_on_the_alert_is_written_as_medium(self) -> None:
        payload = {
            "entries": [{"id": "x"}],
            "user_aggregates": _ALERT,
            "summary": {"total_entries": 2, "entries_sent": 2, "needs_model_review": True},
        }
        with (
            patch.object(hipaa_log_review, "_load_review_payload", return_value=payload),
            patch.object(hipaa_log_review, "_ask_model", return_value="Overall severity: LOW\n"),
            patch.object(hipaa_log_review, "_write_report", return_value="stdout://r") as write,
            patch.object(hipaa_log_review, "_notify_high_finding") as notify,
        ):
            hipaa_log_review._review_tenant(
                practice_schema=REAL_PRACTICE, window=_DAY, review_mode="daily", gcs_bucket=None
            )

        assert hipaa_log_review._parse_severity(write.call_args.args[0]) == "MEDIUM"
        notify.assert_not_called()
