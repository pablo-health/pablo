# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The tenant template's row-level security section, checked without a database.

``tenant_template.sql`` ends with the row-level security a practice schema
gets, after a marker line provisioning splits on. These pin the parts of that
arrangement a database is not needed to see: the regen script and provisioning
spell the marker the same way, the committed section names no schema of its
own, every policy in it is fingerprinted, and the capture's extraction keeps
what it should and nothing else. Whether the section equals what
``enable_rls_on_schema`` produces is
``tests_integration/database/test_rls_template_parity.py``; whether it is
current is the ``Tenant template matches alembic head`` CI job.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from app.claims.visit_coding import CODED_FIELDS
from app.db.practice_directory import (
    DIRECTORY_POLICY,
    DIRECTORY_ROLE,
    VISIT_CODER_POLICY,
    VISIT_CODER_READ_POLICY,
    VISIT_CODER_ROLE,
    directory_access_sql,
)
from app.db.provisioning import (
    _TENANT_TEMPLATE_SQL_PATH,
    TEMPLATE_ROW_SECURITY_MARKER,
)
from app.db.rls_capture import row_security_section
from app.db.rls_state import FINGERPRINT_PREFIX

if TYPE_CHECKING:
    from types import ModuleType

_BACKEND = Path(__file__).resolve().parents[1]
_REGEN = _BACKEND / "scripts" / "regen_tenant_template.py"
_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "tenant_template"


@pytest.fixture(scope="module")
def regen() -> ModuleType:
    spec = importlib.util.spec_from_file_location("regen_tenant_template", _REGEN)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sections() -> tuple[str, str]:
    body, marker, row_security = _TENANT_TEMPLATE_SQL_PATH.read_text().partition(
        TEMPLATE_ROW_SECURITY_MARKER
    )
    assert marker, "tenant_template.sql has no row-level security section; regenerate it"
    return body, row_security


def _fixture(name: str) -> str:
    return (_FIXTURES / name).read_text()


def test_the_regen_script_and_provisioning_agree_on_the_marker(regen: ModuleType) -> None:
    assert regen.ROW_SECURITY_MARKER == TEMPLATE_ROW_SECURITY_MARKER


def test_the_row_security_section_names_no_schema_of_its_own(regen: ModuleType) -> None:
    """Every practice-schema reference is the placeholder, never a real name."""
    _, row_security = _sections()
    assert regen.CAPTURE_SCHEMA not in row_security
    assert re.findall(r"(?<![A-Za-z0-9_])practice[a-z0-9_]*\.", row_security) == []


def test_every_policy_in_the_section_is_forced_and_fingerprinted() -> None:
    _, row_security = _sections()
    created = set(re.findall(r"^CREATE POLICY (\w+) ON (\S+) ", row_security, re.MULTILINE))
    commented = set(
        re.findall(
            rf"^COMMENT ON POLICY (\w+) ON (\S+) IS '{FINGERPRINT_PREFIX}[0-9a-f]{{64}}';$",
            row_security,
            re.MULTILINE,
        )
    )
    assert created, "the section carries no policies"
    # The definer roles' policies are the exception: the reconcile
    # does not manage them, so it wrote no fingerprint to capture.
    coder = (VISIT_CODER_POLICY, VISIT_CODER_READ_POLICY)
    written = {(name, table) for name, table in created if name in coder}
    assert written == {(name, "__TENANT_SCHEMA__.appointments") for name in coder}
    assert re.search(
        rf"^CREATE POLICY {VISIT_CODER_POLICY} ON \S+ FOR UPDATE TO {VISIT_CODER_ROLE} USING",
        row_security,
        re.MULTILINE,
    )
    assert re.search(
        rf"^CREATE POLICY {VISIT_CODER_READ_POLICY} ON \S+ FOR SELECT TO {VISIT_CODER_ROLE} USING",
        row_security,
        re.MULTILINE,
    )
    directory = {(name, table) for name, table in created if name == DIRECTORY_POLICY}
    assert {table for _, table in directory} == {
        "__TENANT_SCHEMA__.appointment_types",
        "__TENANT_SCHEMA__.appointments",
        "__TENANT_SCHEMA__.claim_lines",
        "__TENANT_SCHEMA__.claims",
        "__TENANT_SCHEMA__.clinician_profiles",
        "__TENANT_SCHEMA__.notes",
        "__TENANT_SCHEMA__.patient_charges",
        "__TENANT_SCHEMA__.patient_clinicians",
        "__TENANT_SCHEMA__.patient_coverage",
        "__TENANT_SCHEMA__.patients",
        "__TENANT_SCHEMA__.therapy_sessions",
    }
    assert created - directory - written <= commented
    forced = set(
        re.findall(
            r"^ALTER TABLE ONLY (\S+) FORCE ROW LEVEL SECURITY;$", row_security, re.MULTILINE
        )
    )
    enabled = set(
        re.findall(r"^ALTER TABLE (\S+) ENABLE ROW LEVEL SECURITY;$", row_security, re.MULTILINE)
    )
    assert forced == enabled
    assert {table for _, table in created} <= forced


def test_the_section_ends_with_the_directory_access_the_code_would_apply(
    regen: ModuleType,
) -> None:
    """The grants, paths and ownership in the file are ``directory_access_sql``'s.

    The capture cannot dump them, so the regen writes them out from the code.
    Held here without a database: change the columns a directory function
    reads and this fails until the template is regenerated.
    """
    _, row_security = _sections()
    heading, found, access = row_security.partition(regen.DIRECTORY_ACCESS_HEADING)
    assert found, "the section has no practice directory access; regenerate it"
    assert access.lstrip("\n") == directory_access_sql("__TENANT_SCHEMA__")
    assert "GRANT " not in heading
    assert "OWNER TO" not in heading


def test_the_directory_access_names_every_table_and_function_once() -> None:
    sql = directory_access_sql("practice_x")
    for table in (
        "patients",
        "patient_clinicians",
        "appointments",
        "patient_coverage",
        "appointment_types",
        "clinician_profiles",
        "notes",
        "therapy_sessions",
        "claims",
        "claim_lines",
        "patient_charges",
        "practice_admins",
        "practice_member_roles",
    ):
        reads = [line for line in sql.splitlines() if line.startswith("GRANT SELECT")]
        assert (
            sum(line.endswith(f" ON practice_x.{table} TO {DIRECTORY_ROLE};") for line in reads)
            == 1
        )
    for function in (
        "practice_client_directory()",
        "practice_outside_appointment(text, text, text)",
        "practice_claim_source(uuid)",
        "practice_enrollment_status(uuid, uuid)",
        "practice_calendar(timestamp with time zone, timestamp with time zone)",
        "practice_clinician_summary(timestamp with time zone, timestamp with time zone, "
        "timestamp with time zone)",
        "practice_staff_guard()",
        "practice_billing_client(uuid)",
        "practice_caller_bills()",
        "practice_visit_codes(uuid)",
    ):
        assert f"ALTER FUNCTION practice_x.{function} OWNER TO {DIRECTORY_ROLE};" in sql
        assert (
            f"ALTER FUNCTION practice_x.{function} "
            "SET search_path = pg_catalog, practice_x, pg_temp;" in sql
        )
    code_visit = (
        "practice_code_visit(uuid, uuid, text, character varying, character varying, "
        "character varying, character varying, character varying, character varying, jsonb, "
        "boolean, timestamp with time zone)"
    )
    bill_visit = (
        "practice_bill_visit_codes(uuid, character varying, character varying, "
        "timestamp with time zone)"
    )
    for function in (code_visit, bill_visit):
        assert f"ALTER FUNCTION practice_x.{function} OWNER TO {VISIT_CODER_ROLE};" in sql
    # Each role may create in the schema only while it is being made an owner.
    assert sql.count("GRANT CREATE ON SCHEMA") == sql.count("REVOKE CREATE ON SCHEMA") == 12
    # As each new owner: only the app's role may call the billing reads and the writers,
    # and the visit coder the bills check its policies and writer call.
    assert sql.count("FROM PUBLIC;") == 5
    for function in ("practice_billing_client(uuid)", "practice_visit_codes(uuid)"):
        assert (
            f"SET LOCAL ROLE {DIRECTORY_ROLE};\n"
            f"    REVOKE ALL ON FUNCTION practice_x.{function} FROM PUBLIC;\n"
        ) in sql
    assert (
        f"    GRANT EXECUTE ON FUNCTION practice_x.practice_caller_bills() TO {VISIT_CODER_ROLE};\n"
    ) in sql
    assert sql.count("GRANT EXECUTE ON FUNCTION practice_x.") == 6
    assert sql.rstrip().endswith(
        f"SET LOCAL ROLE {VISIT_CODER_ROLE};\n"
        f"    REVOKE ALL ON FUNCTION practice_x.{bill_visit} FROM PUBLIC;\n"
        f"    EXECUTE 'GRANT EXECUTE ON FUNCTION practice_x.{bill_visit} TO ' "
        "|| quote_ident(caller);\n"
        "    EXECUTE 'SET LOCAL ROLE ' || quote_ident(caller);\n"
        "END\n$$;"
    )


def test_the_directory_role_writes_nothing_and_the_visit_coder_only_the_codes() -> None:
    sql = directory_access_sql("practice_x")
    [write] = [line for line in sql.splitlines() if line.startswith("GRANT UPDATE")]
    assert write == (
        f"GRANT UPDATE ({', '.join(CODED_FIELDS)}) ON practice_x.appointments "
        f"TO {VISIT_CODER_ROLE};"
    )
    coder = sorted(
        line for line in sql.splitlines() if line.startswith("GRANT ") and VISIT_CODER_ROLE in line
    )
    assert coder == sorted(
        [
            f"GRANT USAGE ON SCHEMA practice_x TO {VISIT_CODER_ROLE};",
            "GRANT SELECT (id, user_id, patient_id, session_id, "
            f"{', '.join(CODED_FIELDS)}) ON practice_x.appointments TO {VISIT_CODER_ROLE};",
            "GRANT SELECT (patient_id, user_id, role, starts_at, expires_at) "
            f"ON practice_x.patient_clinicians TO {VISIT_CODER_ROLE};",
            f"GRANT SELECT (id, deleted_at) ON practice_x.patients TO {VISIT_CODER_ROLE};",
            write,
            # Once for each function it is made owner of.
            *[f"GRANT CREATE ON SCHEMA practice_x TO {VISIT_CODER_ROLE};"] * 2,
        ]
    )


def test_the_schema_part_forces_nothing() -> None:
    """The template schema itself is built from the schema part, and must stay unforced."""
    body, _ = _sections()
    assert "ROW LEVEL SECURITY" not in body


def test_the_extraction_keeps_flags_and_fingerprinted_policies(regen: ModuleType) -> None:
    section = row_security_section(
        _fixture("row_security_capture.sql"), regen.CAPTURE_SCHEMA, _fixture("schema_part.sql")
    )

    assert "ALTER TABLE ONLY __TENANT_SCHEMA__.notes FORCE ROW LEVEL SECURITY;" in section
    assert "ALTER TABLE __TENANT_SCHEMA__.notes ENABLE ROW LEVEL SECURITY;" in section
    assert "CREATE POLICY rls_note_access ON __TENANT_SCHEMA__.notes USING" in section
    assert "__TENANT_SCHEMA__.has_patient_access(patient_id" in section
    assert (
        "COMMENT ON POLICY rls_note_access ON __TENANT_SCHEMA__.notes "
        "IS 'rls-fingerprint-v1-aaaa';" in section
    )
    # Not the reconcile's, so no fingerprint; kept all the same, role and all.
    assert (
        "CREATE POLICY rls_practice_directory_read ON __TENANT_SCHEMA__.patients "
        "FOR SELECT TO pablo_practice_directory USING" in section
    )
    assert "COMMENT ON POLICY rls_practice_directory_read" not in section
    # Already created, identically, by the schema part: fingerprint only.
    assert "CREATE POLICY rls_audit_owner_client_read" not in section
    assert "DROP POLICY" not in section
    assert "COMMENT ON POLICY rls_audit_owner_client_read" in section
    assert regen.CAPTURE_SCHEMA not in section


def test_a_policy_the_schema_part_has_differently_is_replaced(regen: ModuleType) -> None:
    schema_part = _fixture("schema_part.sql").replace("patient_id IS NOT NULL", "true")
    section = row_security_section(
        _fixture("row_security_capture.sql"), regen.CAPTURE_SCHEMA, schema_part
    )
    drop = "DROP POLICY rls_audit_owner_client_read ON __TENANT_SCHEMA__.audit_logs;"
    create = "CREATE POLICY rls_audit_owner_client_read ON __TENANT_SCHEMA__.audit_logs"
    assert section.index(drop) < section.index(create)


def test_the_extraction_refuses_a_section_that_still_names_the_capture(
    regen: ModuleType,
) -> None:
    leaky = _fixture("row_security_capture.sql").replace(
        "OR (restricted AND",
        "OR ('practice_template_capture' IS NOT NULL AND restricted AND",
    )
    with pytest.raises(ValueError, match="still names"):
        row_security_section(leaky, regen.CAPTURE_SCHEMA, _fixture("schema_part.sql"))


def test_a_table_filter_keeps_only_those_tables(regen: ModuleType) -> None:
    """A deployment capturing its own tables gets their statements and nothing else."""
    section = row_security_section(
        _fixture("row_security_capture.sql"),
        regen.CAPTURE_SCHEMA,
        _fixture("schema_part.sql"),
        tables={"notes"},
    )

    assert "ALTER TABLE ONLY __TENANT_SCHEMA__.notes FORCE ROW LEVEL SECURITY;" in section
    assert "ALTER TABLE __TENANT_SCHEMA__.notes ENABLE ROW LEVEL SECURITY;" in section
    assert "CREATE POLICY rls_note_access ON __TENANT_SCHEMA__.notes USING" in section
    assert "IS 'rls-fingerprint-v1-aaaa';" in section
    assert "audit_logs" not in section
    assert "patients" not in section


def test_a_filter_naming_no_captured_table_keeps_nothing(regen: ModuleType) -> None:
    """And a fingerprint on a table left out is not mistaken for one with no policy."""
    section = row_security_section(
        _fixture("row_security_capture.sql"),
        regen.CAPTURE_SCHEMA,
        _fixture("schema_part.sql"),
        tables={"some_other_table"},
    )

    assert section.strip() == ""


def test_no_filter_and_a_filter_naming_every_table_agree(regen: ModuleType) -> None:
    capture = _fixture("row_security_capture.sql")
    schema_part = _fixture("schema_part.sql")

    every = {"notes", "audit_logs", "patients"}

    assert row_security_section(capture, regen.CAPTURE_SCHEMA, schema_part) == row_security_section(
        capture, regen.CAPTURE_SCHEMA, schema_part, tables=every
    )
