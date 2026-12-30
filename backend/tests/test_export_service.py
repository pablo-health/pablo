# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Tests for ExportService."""

import io
import json
import zipfile
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from app.models import Note, Patient, TherapySession, Transcript
from app.problems.models import Problem, ProblemStatus
from app.services import ExportService


@pytest.fixture
def mock_patient():
    """Create a mock patient."""
    return Patient(
        id="patient-123",
        first_name="John",
        last_name="Doe",
        date_of_birth="1980-01-15",
        diagnosis="Generalized Anxiety Disorder",
        session_count=2,
        last_session_date=datetime.fromisoformat("2024-01-15T00:00:00+00:00"),
        created_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        updated_at=datetime.fromisoformat("2024-01-15T00:00:00+00:00"),
    )


@pytest.fixture
def mock_sessions():
    """Create mock therapy sessions (recording-only after pa-0nx.2)."""
    return [
        TherapySession(
            id="session-1",
            user_id="user-456",
            patient_id="patient-123",
            session_date=datetime.fromisoformat("2024-01-15T00:00:00+00:00"),
            session_number=2,
            status="finalized",
            transcript=Transcript(format="txt", content="Patient discussed anxiety."),
            created_at=datetime.fromisoformat("2024-01-15T10:00:00+00:00"),
            processing_started_at=datetime.fromisoformat("2024-01-15T10:01:00+00:00"),
            processing_completed_at=datetime.fromisoformat("2024-01-15T10:05:00+00:00"),
        ),
        TherapySession(
            id="session-2",
            user_id="user-456",
            patient_id="patient-123",
            session_date=datetime.fromisoformat("2024-01-08T00:00:00+00:00"),
            session_number=1,
            status="finalized",
            transcript=Transcript(format="txt", content="Initial intake session."),
            created_at=datetime.fromisoformat("2024-01-08T10:00:00+00:00"),
            processing_started_at=datetime.fromisoformat("2024-01-08T10:01:00+00:00"),
            processing_completed_at=datetime.fromisoformat("2024-01-08T10:05:00+00:00"),
        ),
    ]


@pytest.fixture
def mock_notes():
    """Create mock notes — one unedited, one edited."""
    return {
        "session-1": Note(
            id="note-1",
            patient_id="patient-123",
            session_id="session-1",
            note_type="soap",
            content={
                "subjective": "Patient reports feeling anxious.",
                "objective": "Patient appeared nervous.",
                "assessment": "Anxiety symptoms present.",
                "plan": "Continue therapy.",
            },
            content_edited=None,
            quality_rating=4,
            finalized_at=datetime.fromisoformat("2024-01-15T10:10:00+00:00"),
            created_at=datetime.fromisoformat("2024-01-15T10:00:00+00:00"),
            updated_at=datetime.fromisoformat("2024-01-15T10:10:00+00:00"),
        ),
        "session-2": Note(
            id="note-2",
            patient_id="patient-123",
            session_id="session-2",
            note_type="soap",
            content={
                "subjective": "Patient seeking help for anxiety.",
                "objective": "Patient calm during intake.",
                "assessment": "Initial assessment complete.",
                "plan": "Schedule regular sessions.",
            },
            content_edited={
                "subjective": "Patient seeking help for anxiety (edited).",
                "objective": "Patient calm during intake (edited).",
                "assessment": "Initial assessment complete (edited).",
                "plan": "Schedule regular sessions (edited).",
            },
            quality_rating=5,
            finalized_at=datetime.fromisoformat("2024-01-08T10:10:00+00:00"),
            created_at=datetime.fromisoformat("2024-01-08T10:00:00+00:00"),
            updated_at=datetime.fromisoformat("2024-01-08T10:10:00+00:00"),
        ),
    }


@pytest.fixture
def mock_patient_repo(mock_patient):
    """Create a mock patient repository."""
    repo = Mock()
    repo.get.return_value = mock_patient
    return repo


@pytest.fixture
def mock_session_repo(mock_sessions):
    """Create a mock session repository."""
    repo = Mock()
    repo.list_by_patient.return_value = mock_sessions
    return repo


@pytest.fixture
def mock_notes_repo(mock_notes):
    """Create a mock notes repository.

    Export now loads the patient's notes in one ``list_by_patient`` call
    and indexes them by session, rather than a per-session round-trip.
    """
    repo = Mock()
    repo.list_by_patient.return_value = list(mock_notes.values())
    return repo


@pytest.fixture
def export_service(mock_patient_repo, mock_session_repo, mock_notes_repo):
    """Create an ExportService instance."""
    return ExportService(mock_patient_repo, mock_session_repo, mock_notes_repo)


def test_export_json_format(export_service, mock_patient_repo, mock_session_repo):
    """Test exporting patient data in JSON format."""
    result = export_service.get_patient_export_data("patient-123", "user-456", "json")

    # Verify repository calls
    mock_patient_repo.get.assert_called_once_with("patient-123", "user-456")
    mock_session_repo.list_by_patient.assert_called_once_with("patient-123", "user-456")

    # Verify result structure
    assert result["export_format"] == "json"
    assert "patient" in result
    assert "sessions" in result
    assert "exported_at" in result

    # Verify patient data
    patient_data = result["patient"]
    assert patient_data["id"] == "patient-123"
    assert patient_data["first_name"] == "John"
    assert patient_data["last_name"] == "Doe"

    # Verify sessions data
    sessions_data = result["sessions"]
    assert len(sessions_data) == 2
    assert sessions_data[0]["id"] == "session-1"
    assert sessions_data[0]["session_number"] == 2
    assert sessions_data[0]["was_edited"] is False
    assert sessions_data[1]["was_edited"] is True


def test_export_pdf_format(export_service, mock_patient_repo, mock_session_repo):
    """Test exporting patient data in PDF format."""
    result = export_service.get_patient_export_data("patient-123", "user-456", "pdf")

    # Verify repository calls
    mock_patient_repo.get.assert_called_once_with("patient-123", "user-456")
    mock_session_repo.list_by_patient.assert_called_once_with("patient-123", "user-456")

    # Verify result structure
    assert "content" in result
    assert "content_type" in result
    assert "filename" in result
    assert result["content_type"] == "application/pdf"
    assert result["filename"].startswith("patient_patient-123_export_")
    assert result["filename"].endswith(".pdf")

    # Verify PDF content is bytes
    assert isinstance(result["content"], bytes)
    assert len(result["content"]) > 0
    # PDF files start with %PDF
    assert result["content"].startswith(b"%PDF")


def _problem(label: str, code: str | None, problem_status: str) -> Problem:
    at = datetime(2024, 1, 2, tzinfo=UTC)
    return Problem(
        id=f"problem-{label}",
        patient_id="patient-123",
        label=label,
        icd10_code=code,
        status=problem_status,
        position=0,
        added_at=at,
        updated_at=at,
    )


def test_the_diagnosis_comes_from_the_problem_list_not_the_patient_row(
    mock_patient, mock_patient_repo, mock_session_repo, mock_notes_repo
):
    """The JSON and the archive both read the list, so a row with no line still exports it."""
    mock_patient.diagnosis = None
    listed = [
        _problem("Generalized anxiety disorder", "F41.1", ProblemStatus.ACTIVE),
        _problem("Insomnia", None, ProblemStatus.RESOLVED),
    ]
    service = ExportService(
        mock_patient_repo, mock_session_repo, mock_notes_repo, problems=lambda _id: listed
    )

    as_json = service.get_patient_export_data("patient-123", "user-456", "json")
    as_zip = service.get_patient_export_data("patient-123", "user-456", "zip")
    with zipfile.ZipFile(io.BytesIO(as_zip["content"])) as archive:
        archived = json.loads(archive.read("patient.json"))

    expected = "Generalized anxiety disorder (F41.1)"
    assert as_json["patient"]["diagnosis"] == expected
    assert archived["patient"]["diagnosis"] == expected


def test_a_line_left_on_the_patient_row_with_an_empty_list_is_not_exported(export_service):
    result = export_service.get_patient_export_data("patient-123", "user-456", "json")

    assert result["patient"]["diagnosis"] is None


def test_export_patient_not_found(export_service, mock_patient_repo):
    """Test export fails when patient not found."""
    mock_patient_repo.get.return_value = None

    with pytest.raises(ValueError, match="Patient patient-999 not found"):
        export_service.get_patient_export_data("patient-999", "user-456", "json")


def test_export_unsupported_format(export_service):
    """Test export fails with unsupported format."""
    with pytest.raises(ValueError, match="Unsupported export format: xml"):
        export_service.get_patient_export_data("patient-123", "user-456", "xml")


def test_export_with_no_sessions(export_service, mock_patient_repo, mock_session_repo):
    """Test exporting patient with no sessions."""
    mock_session_repo.list_by_patient.return_value = []

    result = export_service.get_patient_export_data("patient-123", "user-456", "json")

    assert result["export_format"] == "json"
    assert len(result["sessions"]) == 0


def test_session_to_export_dict_includes_all_fields(export_service, mock_sessions, mock_notes):
    """Test that session export includes all relevant fields."""
    session_dict = export_service._session_to_export_dict(
        mock_sessions[0], mock_notes["session-1"], transcript=mock_sessions[0].transcript
    )

    # Verify all expected fields are present (excluding internal metadata)
    assert "id" in session_dict
    assert "session_date" in session_dict
    assert "session_number" in session_dict
    assert "status" in session_dict
    assert "transcript" in session_dict
    assert "soap_note" in session_dict
    assert "soap_note_edited" in session_dict
    assert "final_soap_note" in session_dict
    assert "was_edited" in session_dict
    assert "created_at" in session_dict
    assert "finalized_at" in session_dict

    # Verify internal metadata is NOT included (HIPAA compliance)
    assert "quality_rating" not in session_dict
    assert "processing_started_at" not in session_dict
    assert "processing_completed_at" not in session_dict

    # Verify transcript structure
    assert session_dict["transcript"]["format"] == "txt"
    assert session_dict["transcript"]["content"] == "Patient discussed anxiety."


def test_session_to_export_dict_with_no_note(export_service, mock_sessions):
    """A session without a Note exports gracefully (all SOAP fields None)."""
    session_dict = export_service._session_to_export_dict(
        mock_sessions[0], None, transcript=mock_sessions[0].transcript
    )
    assert session_dict["soap_note"] is None
    assert session_dict["soap_note_edited"] is None
    assert session_dict["final_soap_note"] is None
    assert session_dict["was_edited"] is False
    assert session_dict["finalized_at"] is None


def test_multi_tenant_security(
    export_service, mock_patient_repo, mock_session_repo, mock_notes_repo
):
    """Test that export enforces multi-tenant security."""
    export_service.get_patient_export_data("patient-123", "user-456", "json")

    # Verify user_id is passed to every repository call, including notes —
    # a regression that fetches notes via an unscoped call (e.g. dropping
    # user_id, or a lookup keyed only on session_id) would leak another
    # clinician's notes into the export.
    mock_patient_repo.get.assert_called_once_with("patient-123", "user-456")
    mock_session_repo.list_by_patient.assert_called_once_with("patient-123", "user-456")
    mock_notes_repo.list_by_patient.assert_called_once_with("patient-123", "user-456")


# Avoid unused-fixture warnings.
_ = UTC


# ---------------------------------------------------------------------------
# Export options: transcripts and psychotherapy notes are out by default
# ---------------------------------------------------------------------------


def _standalone(note_id: str, *, restricted: bool, body: str) -> Note:
    ts = datetime.fromisoformat("2024-01-20T10:00:00+00:00")
    return Note(
        id=note_id,
        patient_id="patient-123",
        session_id=None,
        note_type="psychotherapy" if restricted else "narrative",
        content={"note": {"body": body}},
        created_at=ts,
        updated_at=ts,
        restricted=restricted,
    )


@pytest.fixture
def notes_with_standalone(mock_notes):
    return [
        *mock_notes.values(),
        _standalone("narrative-1", restricted=False, body="Intake without a recording."),
        _standalone("psychotherapy-1", restricted=True, body="Private working hypothesis."),
    ]


def test_default_json_omits_transcripts_and_restricted_notes(
    export_service, mock_session_repo, mock_sessions, mock_notes_repo, notes_with_standalone
):
    mock_session_repo.list_by_patient.return_value = mock_sessions
    mock_notes_repo.list_by_patient.return_value = notes_with_standalone

    result = export_service.get_patient_export_data("patient-123", "user-456", "json")

    assert result["options"] == {
        "include_transcripts": False,
        "include_psychotherapy_notes": False,
    }
    assert len(result["sessions"]) == 2
    assert all("transcript" not in s for s in result["sessions"])
    assert [n["id"] for n in result["standalone_notes"]] == ["narrative-1"]


def test_both_options_include_transcripts_and_restricted_notes(
    export_service, mock_session_repo, mock_sessions, mock_notes_repo, notes_with_standalone
):
    mock_session_repo.list_by_patient.return_value = mock_sessions
    mock_notes_repo.list_by_patient.return_value = notes_with_standalone

    result = export_service.get_patient_export_data(
        "patient-123",
        "user-456",
        "json",
        include_transcripts=True,
        include_psychotherapy_notes=True,
    )

    assert result["options"] == {
        "include_transcripts": True,
        "include_psychotherapy_notes": True,
    }
    assert [s["transcript"]["content"] for s in result["sessions"]] == [
        "Patient discussed anxiety.",
        "Initial intake session.",
    ]
    by_id = {n["id"]: n for n in result["standalone_notes"]}
    assert set(by_id) == {"narrative-1", "psychotherapy-1"}
    assert by_id["psychotherapy-1"]["restricted"] is True
    assert by_id["psychotherapy-1"]["final_content"] == {
        "note": {"body": "Private working hypothesis."}
    }


def test_pdf_escapes_markup_in_transcripts_and_notes(
    export_service, mock_session_repo, mock_sessions, mock_notes_repo
):
    """Paragraph parses its text as markup; a transcript line with an angle
    bracket must not break the build."""
    mock_sessions[0].transcript = Transcript(format="txt", content="a < b & c\n\n<unclosed")
    mock_session_repo.list_by_patient.return_value = mock_sessions
    mock_notes_repo.list_by_patient.return_value = [
        _standalone("narrative-1", restricted=False, body="x <y> & z")
    ]

    result = export_service.get_patient_export_data(
        "patient-123", "user-456", "pdf", include_transcripts=True
    )

    assert result["content"].startswith(b"%PDF")


class TestARoleThatDoesNotSeeAmounts:
    """``include_billing=False``: the chart still exports, without the client's amounts."""

    @pytest.fixture
    def billing_reader(self) -> Mock:
        from app.services.export_billing import BillingRecord

        return Mock(return_value=BillingRecord(balance_cents=4200, statement=b"%PDF statement"))

    @pytest.fixture
    def service(
        self, mock_patient, mock_patient_repo, mock_session_repo, mock_notes_repo, billing_reader
    ) -> ExportService:
        mock_patient_repo.get.return_value = replace(
            mock_patient, rate_cents=9000, sliding_scale_note="half fee"
        )
        return ExportService(
            mock_patient_repo, mock_session_repo, mock_notes_repo, billing_record=billing_reader
        )

    def test_json_blanks_the_rate_fields(self, service: ExportService) -> None:
        shown = service.get_patient_export_data("patient-123", "user-456", "json")
        hidden = service.get_patient_export_data(
            "patient-123", "user-456", "json", include_billing=False
        )

        assert shown["patient"]["rate_cents"] == 9000
        assert hidden["patient"]["rate_cents"] is None
        assert hidden["patient"]["sliding_scale_note"] is None

    def test_the_archive_leaves_the_billing_record_out_and_says_so(
        self, service: ExportService, billing_reader: Mock
    ) -> None:
        from app.services.export_billing import LEFT_OUT

        result = service.get_patient_export_data(
            "patient-123", "user-456", "zip", include_billing=False
        )

        billing_reader.assert_not_called()
        with zipfile.ZipFile(io.BytesIO(result["content"])) as archive:
            names = archive.namelist()
            readme = archive.read("README.txt").decode()
            chart = json.loads(archive.read("patient.json"))
        assert not [name for name in names if name.startswith("billing/")]
        assert LEFT_OUT in readme
        assert (chart["charges"], chart["coverage"], chart["claims"]) == ([], [], [])
        assert (result["charge_ids"], result["statement"], result["balance_cents"]) == (
            [],
            False,
            0,
        )

    def test_control_the_archive_carries_the_record_where_the_role_shows_it(
        self, service: ExportService, billing_reader: Mock
    ) -> None:
        from app.services.export_billing import LEFT_OUT

        result = service.get_patient_export_data("patient-123", "user-456", "zip")

        billing_reader.assert_called_once()
        with zipfile.ZipFile(io.BytesIO(result["content"])) as archive:
            assert "billing/statement.pdf" in archive.namelist()
            assert LEFT_OUT not in archive.read("README.txt").decode()
        assert result["balance_cents"] == 4200


def test_the_pdf_billing_section_says_it_was_left_out() -> None:
    from app.services.export_billing import LEFT_OUT, BillingRecord
    from app.services.export_pdf_billing import billing_flowables
    from reportlab.lib.styles import getSampleStyleSheet

    styles = getSampleStyleSheet()
    left_out = billing_flowables(BillingRecord(left_out=True), styles["Heading2"], styles)
    shown = billing_flowables(BillingRecord(balance_cents=4200), styles["Heading2"], styles)

    texts = [getattr(f, "text", "") for f in left_out]
    assert LEFT_OUT in texts
    assert not any("Balance" in t for t in texts)
    assert any("Balance: $42.00" in getattr(f, "text", "") for f in shown)
