# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""How an audit row says a record was reached, and how that keeps a chart open.

A list screen writes one row naming every record it showed (``via`` list,
search or calendar); opening one record writes ``via`` record. Read
coalescing keys on ``via`` too, so a chart opened right after the list that
showed it keeps its own row.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from app.models.audit import AuditAction, ResourceType
from app.models.audit_via import LIST_READ_IDS_PER_ROW
from app.models.patient import Patient
from app.repositories.audit import InMemoryAuditRepository
from app.routes import tasks as tasks_routes
from app.routes.patient_export_audit import record_exported_files
from app.services import recording_consent
from app.services.audit_service import AuditService
from app.settings import get_settings

from .conftest import audited_entries
from .test_audit_registered_coalescing import _FakeRedis

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.models import User
    from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def coalescing_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    get_settings.cache_clear()
    monkeypatch.setenv("AUDIT_READ_COALESCE_SECONDS", "300")
    fake = _FakeRedis()
    monkeypatch.setattr("app.redis_client.get_redis_client", lambda: fake)
    yield
    get_settings.cache_clear()


@pytest.fixture
def repo() -> InMemoryAuditRepository:
    return InMemoryAuditRepository()


@pytest.fixture
def audit(repo: InMemoryAuditRepository) -> AuditService:
    return AuditService(repo)


def _read(
    audit: AuditService, user: User, action: AuditAction, patient_id: str = "p-1", **kw: Any
) -> None:
    audit.log(
        action,
        user,
        None,
        resource_type=ResourceType.PATIENT,
        resource_id=patient_id,
        patient_id=patient_id,
        **kw,
    )


# ---------------------------------------------------------------------------
# The route: a list load, then a chart open
# ---------------------------------------------------------------------------


def test_a_chart_opened_after_the_list_keeps_its_own_row(
    client: TestClient,
    sample_patient_data: dict[str, Any],
    mock_audit_service: AuditService,
) -> None:
    ids = [
        client.post("/api/patients", json={**sample_patient_data, "last_name": name}).json()["id"]
        for name in ("Avery", "Blake", "Casey")
    ]

    assert client.get("/api/patients").status_code == 200
    assert client.get(f"/api/patients/{ids[1]}").status_code == 200
    # A second look at the list and the chart inside the window adds no chart row.
    assert client.get(f"/api/patients/{ids[1]}").status_code == 200

    reads = [
        e
        for e in audited_entries(mock_audit_service)
        if e.action in {AuditAction.PATIENT_LISTED.value, AuditAction.PATIENT_VIEWED.value}
    ]
    assert [(e.action, e.via) for e in reads] == [
        ("patient_listed", "list"),
        ("patient_viewed", "record"),
    ]
    assert reads[0].changes == {"screen": "client_list", "count": 3, "patient_ids": sorted(ids)}
    assert reads[1].patient_id == ids[1]


def test_a_chart_opened_after_a_search_keeps_its_own_row(
    client: TestClient,
    sample_patient_data: dict[str, Any],
    mock_audit_service: AuditService,
) -> None:
    """A search row and a chart open share patient_viewed; via keeps them apart."""
    patient_id = client.post("/api/patients", json=sample_patient_data).json()["id"]

    assert client.get("/api/patients", params={"search": "Doe"}).status_code == 200
    assert client.get(f"/api/patients/{patient_id}").status_code == 200

    reads = [
        (e.via, e.patient_id)
        for e in audited_entries(mock_audit_service)
        if e.action == AuditAction.PATIENT_VIEWED.value
    ]
    assert sorted(reads) == [("record", patient_id), ("search", patient_id)]


# ---------------------------------------------------------------------------
# The service
# ---------------------------------------------------------------------------


def test_a_read_names_record_and_a_write_names_nothing(
    audit: AuditService, repo: InMemoryAuditRepository, mock_user: User
) -> None:
    _read(audit, mock_user, AuditAction.PATIENT_VIEWED)
    _read(audit, mock_user, AuditAction.PATIENT_UPDATED)

    assert [(e.action, e.via) for e in repo._entries] == [
        ("patient_viewed", "record"),
        ("patient_updated", None),
    ]


def test_a_chart_read_is_not_swallowed_by_a_list_read_of_the_same_client(
    audit: AuditService, repo: InMemoryAuditRepository, mock_user: User
) -> None:
    with audit.batched(via="list"):
        _read(audit, mock_user, AuditAction.PATIENT_VIEWED)
    _read(audit, mock_user, AuditAction.PATIENT_VIEWED)
    _read(audit, mock_user, AuditAction.PATIENT_VIEWED)

    assert [e.via for e in repo._entries] == ["list", "record"]


def test_a_batch_names_its_via_and_an_inner_batch_its_own(
    audit: AuditService, repo: InMemoryAuditRepository, mock_user: User
) -> None:
    with audit.batched(via="list"):
        _read(audit, mock_user, AuditAction.PATIENT_VIEWED, "p-1")
        with audit.batched(via="calendar"):
            _read(audit, mock_user, AuditAction.PATIENT_VIEWED, "p-2")
        _read(audit, mock_user, AuditAction.PATIENT_VIEWED, "p-3")
    _read(audit, mock_user, AuditAction.PATIENT_VIEWED, "p-4")

    assert [(e.resource_id, e.via) for e in repo._entries] == [
        ("p-1", "list"),
        ("p-2", "calendar"),
        ("p-3", "list"),
        ("p-4", "record"),
    ]


def test_an_unknown_via_is_refused(audit: AuditService, mock_user: User) -> None:
    with pytest.raises(ValueError, match="unknown audit via"):
        _read(audit, mock_user, AuditAction.PATIENT_VIEWED, via="header")


@pytest.mark.parametrize(
    "action",
    [
        AuditAction.WAITLIST_VIEWED,
        AuditAction.PATIENT_AI_CONSENT_VIEWED,
        AuditAction.PATIENT_CHARGES_VIEWED,
    ],
)
def test_the_chart_cards_coalesce(
    audit: AuditService, repo: InMemoryAuditRepository, mock_user: User, action: AuditAction
) -> None:
    for _ in range(3):
        _read(audit, mock_user, action)

    assert len(repo._entries) == 1


def test_a_refusal_to_record_is_written_every_time(
    audit: AuditService, repo: InMemoryAuditRepository, mock_user: User
) -> None:
    _read(audit, mock_user, AuditAction.PATIENT_AI_CONSENT_VIEWED)
    for _ in range(2):
        _read(
            audit,
            mock_user,
            AuditAction.PATIENT_AI_CONSENT_VIEWED,
            changes={"recording_refused": True},
            coalesce=False,
        )

    assert [e.changes for e in repo._entries] == [
        None,
        {"recording_refused": True},
        {"recording_refused": True},
    ]


def test_every_list_load_writes_its_row(
    audit: AuditService, repo: InMemoryAuditRepository, mock_user: User
) -> None:
    for _ in range(2):
        audit.log_list_read(
            AuditAction.PATIENT_LISTED,
            mock_user,
            None,  # type: ignore[arg-type]  # no request on this path; the row has no ip
            screen="client_list",
            via="list",
            resource_type=ResourceType.PATIENT,
            records=[("p-1", "p-1"), ("p-2", "p-2")],
        )

    assert len(repo._entries) == 2


def test_an_empty_list_writes_nothing(
    audit: AuditService, repo: InMemoryAuditRepository, mock_user: User
) -> None:
    audit.log_list_read(
        AuditAction.SESSION_LISTED,
        mock_user,
        None,  # type: ignore[arg-type]  # no request on this path
        screen="session_list",
        via="list",
        resource_type=ResourceType.SESSION,
        records=[],
    )

    assert repo._entries == []


def test_a_list_longer_than_a_row_splits_and_drops_no_id(
    audit: AuditService, repo: InMemoryAuditRepository, mock_user: User
) -> None:
    records = [(f"a-{i}", f"p-{i % 3}") for i in range(LIST_READ_IDS_PER_ROW + 2)]

    audit.log_list_read(
        AuditAction.APPOINTMENT_LISTED,
        mock_user,
        None,  # type: ignore[arg-type]  # no request on this path
        screen="calendar",
        via="calendar",
        resource_type=ResourceType.APPOINTMENT,
        records=records,
    )

    rows = repo._entries
    assert [len(e.changes["ids"]) for e in rows] == [LIST_READ_IDS_PER_ROW, 2]
    assert [i for e in rows for i in e.changes["ids"]] == [r for r, _p in records]
    assert {e.changes["count"] for e in rows} == {len(records)}


def test_a_coalesced_action_cannot_be_a_list_row(audit: AuditService, mock_user: User) -> None:
    with pytest.raises(ValueError, match="coalesced read"):
        audit.log_list_read(
            AuditAction.PATIENT_VIEWED,
            mock_user,
            None,  # type: ignore[arg-type]  # no request on this path
            screen="client_list",
            via="list",
            resource_type=ResourceType.PATIENT,
            records=[("p-1", "p-1")],
        )


def test_the_recording_refusal_writes_uncoalesced() -> None:
    audit = MagicMock(spec=AuditService)
    patient = MagicMock(id="p-1")
    recording_consent.RecordingConsentGate._audit_refusal(patient, MagicMock(), MagicMock(), audit)

    assert audit.log_patient_action.call_args.kwargs["coalesce"] is False


def test_a_chart_opened_after_the_tasks_list_keeps_its_own_row(
    audit: AuditService, repo: InMemoryAuditRepository, mock_user: User
) -> None:
    client = MagicMock(spec=Patient, id="p-1")
    screen = tasks_routes._tasks_screen({"p-1": client})
    audit.log_list_read(AuditAction.PATIENT_LISTED, mock_user, MagicMock(), **screen)
    audit.log_patient_action(AuditAction.PATIENT_VIEWED, mock_user, MagicMock(), client)

    assert [(e.action, e.via) for e in repo._entries] == [
        ("patient_listed", "list"),
        ("patient_viewed", "record"),
    ]


def test_a_batch_leaves_a_write_without_via(
    audit: AuditService, repo: InMemoryAuditRepository, mock_user: User
) -> None:
    with audit.batched(via="list"):
        _read(audit, mock_user, AuditAction.PATIENT_VIEWED)
        _read(audit, mock_user, AuditAction.PATIENT_UPDATED)

    assert [(e.action, e.via) for e in repo._entries] == [
        ("patient_viewed", "list"),
        ("patient_updated", None),
    ]


def test_an_uncoalesced_row_cannot_join_a_batch(audit: AuditService, mock_user: User) -> None:
    with pytest.raises(ValueError, match="can't join a batch"), audit.batched():
        _read(audit, mock_user, AuditAction.PATIENT_CHARGES_VIEWED, coalesce=False)


def test_an_export_after_the_charges_card_keeps_its_charges_row(
    audit: AuditService, repo: InMemoryAuditRepository, mock_user: User
) -> None:
    patient = MagicMock(spec=Patient, id="p-1")
    _read(audit, mock_user, AuditAction.PATIENT_CHARGES_VIEWED)
    record_exported_files(audit, mock_user, MagicMock(), patient, {"charge_ids": ["c-1"]})

    charges = [e for e in repo._entries if e.action == AuditAction.PATIENT_CHARGES_VIEWED.value]
    assert [e.changes for e in charges] == [None, {"charge_ids": ["c-1"]}]
