# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The practice's offices through ``/api/practice/locations``.

Every clinician lists them; only the owner or an admin the owner named adds,
renames, archives or restores one. Offices are archived, never deleted. The
owner-or-admin check runs for real against a stand-in practice row, as in
``test_practice_billing_routes.py``; the table is proven against Postgres in
``tests_integration/database/test_practice_locations_db.py``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import pytest
from app.api_errors import register_exception_handlers
from app.auth.service import (
    TenantContext,
    get_current_user,
    get_tenant_context,
    require_active_subscription,
)
from app.routes import practice_locations as location_routes
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.user_fakes import clinician

if TYPE_CHECKING:
    from app.models import User
    from app.practice_locations.repository import InMemoryPracticeLocationRepository
    from app.repositories.practice_admin import InMemoryPracticeAdminRepository

URL = "/api/practice/locations"
OWNER = clinician("11111111-1111-1111-1111-111111111111", "owner@example.com")
COLLEAGUE = clinician("22222222-2222-2222-2222-222222222222", "colleague@example.com")
ADDRESS = {
    "address_line1": "12 Elm St",
    "address_line2": "Suite 3",
    "city": "Springfield",
    "state": "IL",
    "postal_code": "62701",
}


def _act_as(client: TestClient, user: User) -> None:
    overrides = cast("FastAPI", client.app).dependency_overrides
    overrides[get_current_user] = lambda: user
    overrides[require_active_subscription] = lambda: user
    overrides[get_tenant_context] = lambda: TenantContext(
        user_id=user.id, practice_id="practice-1", practice_schema="practice_1"
    )


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    application = FastAPI()
    register_exception_handlers(application)
    application.include_router(location_routes.router)
    session = MagicMock()
    session.get.return_value = SimpleNamespace(
        id="practice-1", owner_user_id=None, owner_email=OWNER.email, schema_name="practice_1"
    )
    monkeypatch.setattr(
        "app.auth.service._resolve_practice", lambda *_a: ("practice-1", "practice_1")
    )
    monkeypatch.setattr("app.db.get_db_session", lambda: session)
    test_client = TestClient(application)
    _act_as(test_client, OWNER)
    return test_client


def _add(client: TestClient, name: str, **fields: Any) -> dict[str, Any]:
    resp = client.post(URL, json={"name": name, **fields})
    assert resp.status_code == 201, resp.text
    body: dict[str, Any] = resp.json()
    return body


class TestTheFirstOffice:
    def test_a_practice_with_none_gets_one_at_its_billing_address_on_first_read(
        self, client: TestClient, practice_locations: InMemoryPracticeLocationRepository
    ) -> None:
        practice_locations.address = ADDRESS
        body = client.get(URL).json()
        assert body["total"] == 1
        (office,) = body["data"]
        assert office["name"] == "Office"
        assert office["position"] == 1
        assert {key: office[key] for key in ADDRESS} == ADDRESS
        assert office["color"] is None
        assert office["icon"] is None

    def test_a_second_read_creates_nothing(
        self, client: TestClient, practice_locations: InMemoryPracticeLocationRepository
    ) -> None:
        first = client.get(URL).json()["data"]
        second = client.get(URL).json()["data"]
        assert second == first
        assert len(practice_locations.list(include_archived=True)) == 1

    def test_renaming_or_archiving_office_one_never_brings_a_second(
        self, client: TestClient
    ) -> None:
        (office,) = client.get(URL).json()["data"]
        client.patch(f"{URL}/{office['id']}", json={"name": "Main"})
        client.post(f"{URL}/{office['id']}/archive")
        assert client.get(URL, params={"include_archived": "true"}).json()["total"] == 1

    def test_no_billing_profile_leaves_the_address_empty(self, client: TestClient) -> None:
        (office,) = client.get(URL).json()["data"]
        assert all(office[key] is None for key in ADDRESS)

    def test_video_is_built_in_never_listed(self, client: TestClient) -> None:
        body = client.get(URL).json()
        assert [office["name"] for office in body["data"]] == ["Office"]
        assert "video" not in str(body).lower()


class TestOwnerOrAdminWrites:
    def test_offices_are_added_after_the_first(self, client: TestClient) -> None:
        a = _add(client, "Downtown")
        b = _add(client, "Uptown")
        assert (a["position"], b["position"]) == (2, 3)

    def test_the_first_two_an_admin_adds_to_an_empty_practice_are_one_and_two(
        self, client: TestClient, practice_locations: InMemoryPracticeLocationRepository
    ) -> None:
        practice_locations.address = ADDRESS
        a = _add(client, "Downtown")
        assert a["position"] == 2
        assert [o.position for o in practice_locations.list()] == [1, 2]

    def test_rename_and_address_change_persist(self, client: TestClient) -> None:
        office = _add(client, "Downtown")
        resp = client.patch(f"{URL}/{office['id']}", json={"name": "Midtown", **ADDRESS})
        assert resp.status_code == 200
        (stored,) = [o for o in client.get(URL).json()["data"] if o["id"] == office["id"]]
        assert stored["name"] == "Midtown"
        assert {key: stored[key] for key in ADDRESS} == ADDRESS

    def test_a_patch_leaves_what_it_does_not_send(self, client: TestClient) -> None:
        office = _add(client, "Downtown", city="Springfield", color="#2563eb")
        resp = client.patch(f"{URL}/{office['id']}", json={"icon": "trees"})
        assert (resp.json()["city"], resp.json()["color"]) == ("Springfield", "#2563eb")

    def test_a_patch_cannot_clear_the_name(self, client: TestClient) -> None:
        office = _add(client, "Downtown")
        assert client.patch(f"{URL}/{office['id']}", json={"name": None}).status_code == 422
        assert client.patch(f"{URL}/{office['id']}", json={"name": "  "}).status_code == 422

    def test_archive_hides_it_unless_asked_and_unarchive_restores_it(
        self, client: TestClient
    ) -> None:
        office = _add(client, "Downtown")
        archived = client.post(f"{URL}/{office['id']}/archive")
        assert archived.status_code == 200
        assert archived.json()["archived_at"] is not None
        assert office["id"] not in [o["id"] for o in client.get(URL).json()["data"]]
        listed = client.get(URL, params={"include_archived": "true"}).json()["data"]
        assert office["id"] in [o["id"] for o in listed]

        restored = client.post(f"{URL}/{office['id']}/unarchive")
        assert restored.status_code == 200
        assert restored.json()["archived_at"] is None
        assert office["id"] in [o["id"] for o in client.get(URL).json()["data"]]

    def test_an_active_name_in_another_letter_case_is_409(self, client: TestClient) -> None:
        _add(client, "Downtown")
        resp = client.post(URL, json={"name": "DOWNTOWN"})
        assert resp.status_code == 409
        other = _add(client, "Uptown")
        assert client.patch(f"{URL}/{other['id']}", json={"name": "downtown"}).status_code == 409

    def test_an_archived_offices_name_may_be_reused_but_not_restored_over(
        self, client: TestClient
    ) -> None:
        old = _add(client, "Downtown")
        client.post(f"{URL}/{old['id']}/archive")
        _add(client, "downtown")
        assert client.post(f"{URL}/{old['id']}/unarchive").status_code == 409

    @pytest.mark.parametrize("verb", ["patch", "archive", "unarchive"])
    def test_an_unknown_office_is_404(self, client: TestClient, verb: str) -> None:
        unknown = f"{URL}/{uuid.uuid4()}"
        resp = (
            client.patch(unknown, json={"name": "X"})
            if verb == "patch"
            else client.post(f"{unknown}/{verb}")
        )
        assert resp.status_code == 404

    def test_there_is_no_delete(self, client: TestClient) -> None:
        office = _add(client, "Downtown")
        assert client.delete(f"{URL}/{office['id']}").status_code == 405


class TestColourAndIcon:
    def test_create_and_patch_take_a_palette_colour_and_an_icon(self, client: TestClient) -> None:
        office = _add(client, "Downtown", color="#0d9488", icon="building")
        assert (office["color"], office["icon"]) == ("#0d9488", "building")
        resp = client.patch(f"{URL}/{office['id']}", json={"color": "#475569", "icon": "house"})
        assert (resp.json()["color"], resp.json()["icon"]) == ("#475569", "house")
        resp = client.patch(f"{URL}/{office['id']}", json={"color": None, "icon": None})
        assert (resp.json()["color"], resp.json()["icon"]) == (None, None)

    @pytest.mark.parametrize(
        "fields", [{"color": "#123456"}, {"color": "teal"}, {"icon": "rocket"}]
    )
    def test_outside_the_palette_or_icon_set_is_422(
        self, client: TestClient, fields: dict[str, str]
    ) -> None:
        assert client.post(URL, json={"name": "Downtown", **fields}).status_code == 422
        office = _add(client, "Uptown")
        assert client.patch(f"{URL}/{office['id']}", json=fields).status_code == 422


class TestOnlyTheOwnerOrAnAdminWrites:
    def test_a_colleague_reads_but_cannot_write(self, client: TestClient) -> None:
        office = _add(client, "Downtown")
        _act_as(client, COLLEAGUE)
        assert client.get(URL).status_code == 200
        refused = [
            client.post(URL, json={"name": "Uptown"}),
            client.patch(f"{URL}/{office['id']}", json={"name": "Midtown"}),
            client.post(f"{URL}/{office['id']}/archive"),
            client.post(f"{URL}/{office['id']}/unarchive"),
        ]
        assert [r.status_code for r in refused] == [403] * 4
        assert {r.json()["error"]["code"] for r in refused} == {"NOT_PRACTICE_ADMIN"}
        _act_as(client, OWNER)
        assert [o["name"] for o in client.get(URL).json()["data"]] == ["Office", "Downtown"]

    def test_an_admin_the_owner_named_writes(
        self,
        client: TestClient,
        practice_admins: InMemoryPracticeAdminRepository,
    ) -> None:
        practice_admins.grant(COLLEAGUE.id, OWNER.id, datetime(2026, 1, 2, tzinfo=UTC))
        _act_as(client, COLLEAGUE)
        office = _add(client, "Downtown")
        assert client.post(f"{URL}/{office['id']}/archive").status_code == 200


class TestChooseOffice:
    def test_only_two_active_offices_offer_a_choice(self, client: TestClient) -> None:
        assert client.get(URL).json()["choose_office"] is False
        second = _add(client, "Downtown")
        assert client.get(URL).json()["choose_office"] is True
        client.post(f"{URL}/{second['id']}/archive")
        assert client.get(URL).json()["choose_office"] is False
        assert client.get(URL, params={"include_archived": "true"}).json()["choose_office"] is False
