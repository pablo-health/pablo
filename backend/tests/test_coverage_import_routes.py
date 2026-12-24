# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The coverage CSV import routes (``app.routes.coverage_import``).

In-memory repositories; the owner-or-admin check runs for real against a
stood-in practice row, as in ``test_coverage_routes.py``. The matching and
replace rules on real Postgres are in
``tests_integration/database/test_coverage_import_db.py``.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from app.api_errors import register_exception_handlers
from app.auth.service import (
    get_current_user,
    require_active_subscription,
    require_baa_acceptance,
)
from app.migration.readers.coverage_csv import COLUMNS
from app.models.patient import Patient
from app.repositories import (
    get_patient_coverage_repository,
    get_patient_repository,
    get_payer_repository,
)
from app.repositories.audit import InMemoryAuditRepository
from app.repositories.coverage import InMemoryPatientCoverageRepository, InMemoryPayerRepository
from app.repositories.patient import InMemoryPatientRepository
from app.routes import coverage_import
from app.services import AuditService, get_audit_service
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.user_fakes import clinician

_OWNER_ID = "user-1"
_COLLEAGUE_ID = "user-2"
_MEMBER_ID = "W55544433"
_SUBSCRIBER_LAST = "Guardianson"
_URL = "/api/patients/coverage/import"
_AN_UPLOAD = "00000000-0000-4000-8000-000000000001"


def _patient(patient_id: str, first: str, last: str, dob: str) -> Patient:
    now = datetime.now(UTC)
    return Patient(
        id=patient_id,
        first_name=first,
        last_name=last,
        date_of_birth=dob,
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    patients = InMemoryPatientRepository()
    patients.create(_patient("p-own", "Ada", "Lovelace", "1990-01-31"), _OWNER_ID)
    # The colleague's client: the owner holds no grant on it.
    patients.create(_patient("p-theirs", "Grace", "Hopper", "1985-12-09"), _COLLEAGUE_ID)
    payers = InMemoryPayerRepository()
    coverage = InMemoryPatientCoverageRepository()
    audit_repo = InMemoryAuditRepository()
    acting = {"user": clinician(_OWNER_ID, "owner@example.com")}

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(coverage_import.router)
    app.dependency_overrides[require_baa_acceptance] = lambda: acting["user"]
    app.dependency_overrides[get_current_user] = lambda: acting["user"]
    app.dependency_overrides[require_active_subscription] = lambda: acting["user"]
    practice_session = MagicMock()
    practice_session.get.return_value = SimpleNamespace(
        id="practice-1",
        owner_user_id=None,
        owner_email="owner@example.com",
        schema_name="practice_x",
    )
    monkeypatch.setattr(
        "app.auth.service._resolve_practice", lambda *_a: ("practice-1", "practice_x")
    )
    monkeypatch.setattr("app.db.get_db_session", lambda: practice_session)
    app.dependency_overrides[get_payer_repository] = lambda: payers
    app.dependency_overrides[get_patient_coverage_repository] = lambda: coverage
    app.dependency_overrides[get_patient_repository] = lambda: patients
    app.dependency_overrides[get_audit_service] = lambda: AuditService(audit_repo)
    # No documents bucket: nothing is kept. The kept-file paths run on Postgres in
    # tests_integration/database/test_coverage_uploads_db.py.
    app.dependency_overrides[coverage_import.get_coverage_upload_store] = lambda: None
    return {
        "client": TestClient(app, raise_server_exceptions=False),
        "coverage": coverage,
        "audit": audit_repo,
        "acting": acting,
    }


def _upload(harness: dict[str, Any], *rows: dict[str, str], filename: str = "plans.csv") -> Any:
    lines = [",".join(COLUMNS)]
    lines += [",".join(row.get(column, "") for column in COLUMNS) for row in rows]
    body = "\r\n".join(lines).encode()
    return harness["client"].post(_URL, files={"file": (filename, body, "text/csv")})


def _row(first: str, last: str, dob: str, **extra: str) -> dict[str, str]:
    return {
        "First Name": first,
        "Last Name": last,
        "Date of Birth": dob,
        "Payer Name": "Aetna",
        "Member ID": _MEMBER_ID,
        **extra,
    }


def test_rows_land_on_visible_clients_and_the_rest_say_what_to_fix(
    harness: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    resp = _upload(
        harness,
        _row(
            "ada",
            " LOVELACE ",
            "01/31/1990",
            Relationship="child",
            **{
                "Subscriber First Name": "Parent",
                "Subscriber Last Name": _SUBSCRIBER_LAST,
                "Subscriber Date of Birth": "1960-02-02",
            },
        ),
        _row("Grace", "Hopper", "1985-12-09"),
        _row("Ada", "Lovelace", "1990-01-31", **{"Member ID": ""}),
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body == {
        "created": 1,
        "updated": 0,
        "unchanged": 0,
        "rejected": 2,
        "rows": [
            {"row_number": 3, "problem": "No client with this name and date of birth."},
            {"row_number": 4, "problem": "Member ID is blank."},
        ],
    }
    active = harness["coverage"].get_active("p-own")
    assert active is not None
    assert active.member_id == _MEMBER_ID
    assert active.subscriber_last_name == _SUBSCRIBER_LAST
    # The colleague's same-named client is not touched, and not named.
    assert harness["coverage"].get_active("p-theirs") is None

    rows = harness["audit"].list_for_user(_OWNER_ID)
    by_action = {r.action: r for r in rows}
    assert sorted(by_action) == ["clients_coverage_imported", "patient_coverage_created"]
    assert by_action["patient_coverage_created"].resource_id == "p-own"
    assert by_action["clients_coverage_imported"].changes == {
        "created": 1,
        "updated": 0,
        "unchanged": 0,
        "rejected": 2,
    }
    recorded = " ".join(str(vars(r)) for r in rows) + caplog.text
    for value in (_MEMBER_ID, _SUBSCRIBER_LAST, "Lovelace", "Hopper", "1990-01-31", "1960-02-02"):
        assert value.lower() not in recorded.lower()


def test_the_same_file_again_changes_nothing(harness: dict[str, Any]) -> None:
    row = _row("Ada", "Lovelace", "1990-01-31", **{"Group Number": "G-1"})
    assert _upload(harness, row).json()["created"] == 1
    first = harness["coverage"].get_active("p-own")

    again = _upload(harness, row).json()

    assert (again["created"], again["updated"], again["unchanged"]) == (0, 0, 1)
    assert harness["coverage"].get_active("p-own").id == first.id


def test_a_colleague_who_is_not_an_admin_is_refused(harness: dict[str, Any]) -> None:
    harness["acting"]["user"] = clinician(_COLLEAGUE_ID, "colleague@example.com")

    resp = _upload(harness, _row("Grace", "Hopper", "1985-12-09"))
    template = harness["client"].get(f"{_URL}/template")

    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "NOT_PRACTICE_ADMIN"
    assert template.status_code == 403
    assert harness["coverage"].get_active("p-theirs") is None
    client = harness["client"]
    for kept in (
        client.get(f"{_URL}/uploads"),
        client.delete(f"{_URL}/uploads/{_AN_UPLOAD}"),
        client.post(f"{_URL}/uploads/{_AN_UPLOAD}/import", json={}),
    ):
        assert kept.status_code == 403
    assert harness["audit"].list_for_user(_COLLEAGUE_ID) == []


def test_with_no_documents_bucket_nothing_is_kept(harness: dict[str, Any]) -> None:
    assert _upload(harness, _row("Ada", "Lovelace", "1990-01-31")).status_code == 200
    client = harness["client"]

    assert client.get(f"{_URL}/uploads").json() == []
    assert client.delete(f"{_URL}/uploads/{_AN_UPLOAD}").status_code == 404
    assert client.post(f"{_URL}/uploads/{_AN_UPLOAD}/import", json={}).status_code == 404
    imported = [
        r
        for r in harness["audit"].list_for_user(_OWNER_ID)
        if r.action == "clients_coverage_imported"
    ]
    assert "upload_id" not in imported[0].changes


@pytest.mark.parametrize(
    ("filename", "body", "status"),
    [
        ("plans.xlsx", b"x", 400),
        ("plans.csv", b"First Name,Last Name\r\nAda,Lovelace", 400),
    ],
)
def test_a_file_that_cannot_be_read_is_refused_whole(
    harness: dict[str, Any], filename: str, body: bytes, status: int
) -> None:
    resp = harness["client"].post(_URL, files={"file": (filename, body, "text/csv")})
    assert resp.status_code == status
    assert harness["audit"].list_for_user(_OWNER_ID) == []


def test_the_template_is_a_csv_to_fill_in(harness: dict[str, Any]) -> None:
    resp = harness["client"].get(f"{_URL}/template")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in resp.headers["content-disposition"]
    header = resp.text.splitlines()[0]
    assert header.split(",") == list(COLUMNS)
