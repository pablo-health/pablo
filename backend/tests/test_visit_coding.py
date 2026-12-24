# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Signing writes a visit's billing codes and any open question; unlocking reopens them.

``signed_codes`` runs on the built-in note types. The route tests drive sign,
finalize, unlock and addenda with a ``VisitCoding`` that records what it would
write; the SQL itself runs in ``tests_integration`` (``test_visit_codes.py``).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from app.claims.reviewed_codes import ADD_ON_UNDECIDED, CODE_UNDECIDED, SignedCodes, signed_codes
from app.claims.visit_coding import CLEARED_FIELDS, CODED_FIELDS, VisitCoding, get_visit_coding
from app.main import app
from app.models import Note
from app.models.audit import AuditAction

from tests.conftest import audited_entries
from tests.test_mdm_review import MODERATE, builtins  # noqa: F401 — the note types' fixture

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.repositories import InMemoryNotesRepository
    from app.services import AuditService
    from fastapi.testclient import TestClient

pytestmark = pytest.mark.usefixtures("builtins")

_NOW = datetime(2026, 10, 8, tzinfo=UTC)
_THERAPY = {"psychotherapy_time": "", "modality_interventions": "CBT for worry."}


def _content(visit_details: str = "Follow-up.", *, therapy: bool = True) -> dict[str, Any]:
    content: dict[str, Any] = {"encounter": {"visit_details": visit_details}}
    if therapy:
        content["psychotherapy"] = _THERAPY
    return content


def _codes(
    *,
    inputs: dict[str, str] | None = MODERATE,
    minutes: int | None = 40,
    content: dict[str, Any] | None = None,
    note_type: str = "psychiatric_follow_up",
) -> SignedCodes | None:
    window = {"confirmed": {"minutes": minutes}} if minutes is not None else None
    return signed_codes(note_type, None, inputs, content or _content(), window)


class TestSignedCodes:
    def test_confirmed_minutes_give_the_add_on_and_no_question(self) -> None:
        assert _codes(minutes=40) == SignedCodes("99214", "90836", None, None)

    def test_thirty_minutes_give_the_shorter_add_on(self) -> None:
        assert _codes(minutes=30) == SignedCodes("99214", "90833", None, None)

    def test_therapy_with_no_confirmed_minutes_leaves_the_add_on_undecided(self) -> None:
        assert _codes(minutes=None) == SignedCodes("99214", None, ADD_ON_UNDECIDED, None)

    def test_a_stated_code_unlike_the_computed_one_holds_both(self) -> None:
        stated = _content("E/M code: 99215.")
        assert _codes(content=stated) == SignedCodes(
            "99214", "90836", CODE_UNDECIDED, ("99214", "99215")
        )

    def test_a_stated_code_that_agrees_raises_nothing(self) -> None:
        assert _codes(content=_content("E/M code: 99214.")) == SignedCodes(
            "99214", "90836", None, None
        )

    def test_under_sixteen_minutes_there_is_no_add_on_and_no_question(self) -> None:
        assert _codes(minutes=12) == SignedCodes("99214", None, None, None)

    def test_a_medication_check_without_therapy_has_no_add_on_and_no_question(self) -> None:
        assert _codes(minutes=None, content=_content(therapy=False)) == SignedCodes(
            "99214", None, None, None
        )

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"inputs": {"mdm_problems": "moderate", "mdm_data": "limited"}},
            {"inputs": None},
            {"note_type": "soap"},
            {"note_type": "retired_type"},
        ],
        ids=["two-levels", "no-review", "therapy-note", "unregistered-type"],
    )
    def test_no_complete_review_gives_no_codes(self, kwargs: dict[str, Any]) -> None:
        assert _codes(**kwargs) is None


class _Recording(VisitCoding):
    """Records each write instead of running it, and names one visit."""

    def __init__(self) -> None:
        self.writes: list[tuple[dict[str, object], tuple[str, ...]]] = []

    def _write(  # type: ignore[override]
        self, note: Note, values: dict[str, object], fields: tuple[str, ...], *only_if: Any
    ) -> tuple[str, tuple[str, ...]]:
        self.writes.append((values, fields))
        return "appointment-1", fields


@pytest.fixture
def coding() -> Iterator[_Recording]:
    recording = _Recording()
    app.dependency_overrides[get_visit_coding] = lambda: recording
    yield recording
    app.dependency_overrides.pop(get_visit_coding, None)


def _visit_note(
    repo: InMemoryNotesRepository, *, session_id: str | None = "session-1", **extra: Any
) -> Note:
    fields: dict[str, Any] = {
        "note_type": "psychiatric_follow_up",
        "note_inputs": MODERATE,
        "content": _content(),
        "psychotherapy_window": {"confirmed": {"minutes": 40}},
        **extra,
    }
    return repo.add(
        Note(
            id=str(uuid.uuid4()),
            patient_id="patient-1",
            session_id=session_id,
            created_at=_NOW,
            updated_at=_NOW,
            **fields,
        )
    )


def _sign(client: TestClient, note: Note) -> None:
    response = client.post(f"/api/notes/{note.id}/sign", json={"signer_name": "Sam"})
    assert response.status_code == 200


def _visit_updates(audit: AuditService) -> list[Any]:
    return [e for e in audited_entries(audit) if e.action == AuditAction.APPOINTMENT_UPDATED.value]


class TestRoutes:
    def test_signing_writes_the_reviewed_codes_and_audits_field_names(
        self,
        client: TestClient,
        mock_notes_repo: InMemoryNotesRepository,
        mock_audit_service: AuditService,
        coding: _Recording,
    ) -> None:
        _sign(client, _visit_note(mock_notes_repo))

        [(values, fields)] = coding.writes
        assert fields == CODED_FIELDS
        assert {k: v for k, v in values.items() if k != "codes_changed_at"} == {
            "service_code": "99214",
            "add_on_code": "90836",
            "codes_source": "note",
            "note_em_code": "99214",
            "note_add_on_code": "90836",
            "billing_question": None,
            "billing_question_codes": None,
            "codes_reopened": False,
        }
        [entry] = _visit_updates(mock_audit_service)
        assert entry.resource_id == "appointment-1"
        assert entry.changes == {"changed_fields": sorted(CODED_FIELDS)}

    def test_finalizing_writes_them_too(
        self, client: TestClient, mock_notes_repo: InMemoryNotesRepository, coding: _Recording
    ) -> None:
        note = _visit_note(mock_notes_repo)
        assert client.post(f"/api/notes/{note.id}/finalize", json={}).status_code == 200
        [(values, _)] = coding.writes
        assert values["service_code"] == "99214"

    def test_an_open_question_is_recorded_and_the_signature_stands(
        self, client: TestClient, mock_notes_repo: InMemoryNotesRepository, coding: _Recording
    ) -> None:
        note = _visit_note(mock_notes_repo, content=_content("E/M code: 99215."))
        _sign(client, note)
        [(values, _)] = coding.writes
        assert values["billing_question"] == CODE_UNDECIDED
        assert values["billing_question_codes"] == ["99214", "99215"]
        assert mock_notes_repo.get(note.id).finalized_at is not None  # type: ignore[union-attr]

    @pytest.mark.parametrize(
        ("draft", "edits", "question"),
        [
            ("Follow-up.", "E/M code: 99215.", CODE_UNDECIDED),
            ("E/M code: 99215.", "Follow-up.", None),
        ],
        ids=["edits-state-another-code", "only-the-draft-did"],
    )
    def test_the_codes_come_from_the_edits_not_the_draft(
        self,
        client: TestClient,
        mock_notes_repo: InMemoryNotesRepository,
        coding: _Recording,
        draft: str,
        edits: str,
        question: str | None,
    ) -> None:
        note = _visit_note(mock_notes_repo, content=_content(draft), content_edited=_content(edits))
        _sign(client, note)
        [(values, _)] = coding.writes
        assert values["billing_question"] == question

    def test_a_note_without_a_review_only_clears_a_reopening(
        self, client: TestClient, mock_notes_repo: InMemoryNotesRepository, coding: _Recording
    ) -> None:
        _sign(client, _visit_note(mock_notes_repo, note_inputs=None))
        [(values, fields)] = coding.writes
        assert fields == CLEARED_FIELDS
        assert values == {
            "codes_reopened": False,
            "billing_question": None,
            "billing_question_codes": None,
        }

    def test_a_note_with_no_session_codes_no_visit(
        self,
        client: TestClient,
        mock_notes_repo: InMemoryNotesRepository,
        mock_audit_service: AuditService,
        coding: _Recording,
    ) -> None:
        note = _visit_note(mock_notes_repo, session_id=None)
        _sign(client, note)
        client.post(f"/api/notes/{note.id}/unlock", json={"reason": "Fixing it"})
        assert coding.writes == []
        assert _visit_updates(mock_audit_service) == []

    def test_unlock_reopens_the_codes_and_an_addendum_changes_nothing(
        self,
        client: TestClient,
        mock_notes_repo: InMemoryNotesRepository,
        mock_audit_service: AuditService,
        coding: _Recording,
    ) -> None:
        note = _visit_note(mock_notes_repo)
        _sign(client, note)
        added = client.post(
            f"/api/notes/{note.id}/addenda", json={"text": "Called after.", "signer_name": "Sam"}
        )
        assert added.status_code == 201
        assert len(coding.writes) == 1

        unlocked = client.post(f"/api/notes/{note.id}/unlock", json={"reason": "Fixing it"})

        assert unlocked.status_code == 200
        assert coding.writes[-1] == ({"codes_reopened": True}, ("codes_reopened",))
        assert _visit_updates(mock_audit_service)[-1].changes == {
            "changed_fields": ["codes_reopened"]
        }
