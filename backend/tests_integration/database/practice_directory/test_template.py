# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Template behavior."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

from .catalog import (
    _directory_access,
)
from .helpers import (
    _ROLE,
    _drop,
    _new_schema,
)

_DB_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _DB_URL or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason=(
        "PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres "
        "or run via make test-integration."
    ),
)


class TestTheTemplateCarriesTheAccess:
    """Provisioning applies the template and runs nothing else for the directory."""

    def test_a_new_practice_has_all_of_it_and_the_access_pass_finds_nothing_to_change(
        self, engine: Engine
    ) -> None:
        from app.claims.visit_coding import CODED_FIELDS
        from app.db.practice_directory import (
            APPOINTMENT_COLUMNS,
            PATIENT_COLUMNS,
            apply_practice_directory_access,
        )
        from app.db.practice_directory_definitions import (
            BILLING_CLIENT_PATIENT_COLUMNS,
            CLAIM_APPOINTMENT_COLUMNS,
            CLAIM_APPOINTMENT_TYPE_COLUMNS,
            CLAIM_CHARGE_COLUMNS,
            CLAIM_CLINICIAN_COLUMNS,
            CLAIM_COVERAGE_COLUMNS,
            CLAIM_PATIENT_COLUMNS,
            SUMMARY_CHARGE_COLUMNS,
            SUMMARY_CLAIM_COLUMNS,
            SUMMARY_CLAIM_LINE_COLUMNS,
            SUMMARY_GRANT_COLUMNS,
            SUMMARY_NOTE_COLUMNS,
            SUMMARY_SESSION_COLUMNS,
        )

        schema = _new_schema(engine, "dir_template")
        try:
            provisioned = _directory_access(engine, schema)

            path = [f"search_path=pg_catalog, {schema}, pg_temp"]
            assert provisioned["functions"] == [
                ("practice_bill_visit_codes", "pablo_visit_coder", path),
                ("practice_billing_client", _ROLE, path),
                ("practice_calendar", _ROLE, path),
                ("practice_caller_bills", _ROLE, path),
                ("practice_claim_source", _ROLE, path),
                ("practice_client_directory", _ROLE, path),
                ("practice_clinician_summary", _ROLE, path),
                ("practice_code_visit", "pablo_visit_coder", path),
                ("practice_enrollment_status", _ROLE, path),
                ("practice_outside_appointment", _ROLE, path),
                ("practice_staff_guard", _ROLE, path),
                ("practice_visit_codes", _ROLE, path),
            ]
            assert provisioned["columns"] == sorted(
                {
                    (table, column, "SELECT")
                    for table, columns in (
                        # The calendar and summary read nothing on these three
                        # beyond end_at and a grant's role.
                        (
                            "appointments",
                            (*APPOINTMENT_COLUMNS, *CLAIM_APPOINTMENT_COLUMNS, "end_at"),
                        ),
                        ("patient_clinicians", SUMMARY_GRANT_COLUMNS),
                        (
                            "patients",
                            (
                                *PATIENT_COLUMNS,
                                *CLAIM_PATIENT_COLUMNS,
                                *BILLING_CLIENT_PATIENT_COLUMNS,
                            ),
                        ),
                        ("notes", SUMMARY_NOTE_COLUMNS),
                        ("therapy_sessions", SUMMARY_SESSION_COLUMNS),
                        ("claims", SUMMARY_CLAIM_COLUMNS),
                        ("claim_lines", SUMMARY_CLAIM_LINE_COLUMNS),
                        ("patient_charges", SUMMARY_CHARGE_COLUMNS),
                        ("patient_coverage", CLAIM_COVERAGE_COLUMNS),
                        ("appointment_types", CLAIM_APPOINTMENT_TYPE_COLUMNS),
                        ("clinician_profiles", CLAIM_CLINICIAN_COLUMNS),
                        ("patient_charges", CLAIM_CHARGE_COLUMNS),
                        # Read by the billing policy, which the role evaluates.
                        ("practice_admins", ("user_id",)),
                        # For the policies that name a per-practice role.
                        ("practice_member_roles", ("user_id", "role")),
                    )
                    for column in columns
                }
            )
            # It may use the schema, and it kept none of the right to create in it.
            assert provisioned["schema"] == (True, False)
            policies = provisioned["policies"]
            assert isinstance(policies, list)
            assert [(table, cmd, roles) for table, cmd, roles, _ in policies] == [
                ("appointment_types", "SELECT", [_ROLE]),
                ("appointments", "SELECT", [_ROLE]),
                ("appointments", "SELECT", ["pablo_visit_coder"]),
                ("appointments", "UPDATE", ["pablo_visit_coder"]),
                ("claim_lines", "SELECT", [_ROLE]),
                ("claims", "SELECT", [_ROLE]),
                ("clinician_profiles", "SELECT", [_ROLE]),
                ("notes", "SELECT", [_ROLE]),
                ("patient_charges", "SELECT", [_ROLE]),
                ("patient_clinicians", "SELECT", [_ROLE]),
                ("patient_coverage", "SELECT", [_ROLE]),
                ("patients", "SELECT", [_ROLE]),
                ("therapy_sessions", "SELECT", [_ROLE]),
            ]

            # The visit coder reads what its function and the tables' own
            # policies read, writes the codes, and holds no other right.
            coder = _directory_access(engine, schema, "pablo_visit_coder")
            assert coder["columns"] == sorted(
                {
                    (table, column, "SELECT")
                    for table, columns in (
                        ("appointments", ("id", "user_id", "patient_id", "session_id")),
                        ("appointments", CODED_FIELDS),
                        ("patient_clinicians", SUMMARY_GRANT_COLUMNS),
                        ("patients", ("id", "deleted_at")),
                    )
                    for column in columns
                }
                | {("appointments", column, "UPDATE") for column in CODED_FIELDS}
            )
            assert coder["schema"] == (True, False)

            # The code that does the same work, run over it: nothing differs.
            with engine.begin() as conn:
                apply_practice_directory_access(conn, schema)
            assert _directory_access(engine, schema) == provisioned
            assert _directory_access(engine, schema, "pablo_visit_coder") == coder
        finally:
            _drop(engine, schema)
