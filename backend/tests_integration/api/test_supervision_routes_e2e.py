# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""``/api/supervision`` on the real app, repository and Postgres, under row-level security.

The route tests in ``tests/test_routes_supervision.py`` swap in the in-memory
repository, so a route calling ``PostgresSupervisionRepository`` with a name or
argument it no longer takes would pass them and answer 500 in production. Here
``get_supervision_repository`` is not overridden: every request goes through
the real repository on the request session, armed as the caller.

What each test would catch: a create or hours read that 500s through the real
repository; hours that do not sum or order through real SQL; a review date that
does not create and link its review task; an edit or delete that does not reach
the row, or a delete that leaves hours behind; and one clinician reaching
another's relationship.

Run: ``make test-integration``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from tests_integration.api import test_patient_clinicians_routes as practice
from tests_integration.api.test_coverage import _scoped

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

pytestmark = practice.pytestmark
tenant_schema = practice.tenant_schema
_OWNER, _A, _B = practice._OWNER, practice._A, practice._B  # _OWNER: acting starts as them
_CLINICIANS = practice._CLINICIANS  # read by the api conftest's acting

_PAYLOAD = {"relationship_type": "pre_licensure", "supervisor_name": "Dr. Rowan Vale"}


def _create(api: TestClient, **fields: Any) -> dict[str, Any]:
    response = api.post("/api/supervision", json={**_PAYLOAD, **fields})
    assert response.status_code == 201, response.text
    return response.json()


def _hours(api: TestClient, rel_id: str) -> dict[str, Any]:
    response = api.get(f"/api/supervision/{rel_id}/hours")
    assert response.status_code == 200, response.text
    return response.json()


def _log(api: TestClient, rel_id: str, logged_date: str, hours: str) -> dict[str, Any]:
    response = api.post(
        f"/api/supervision/{rel_id}/hours",
        json={"logged_date": logged_date, "hours": hours, "kind": "individual"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _rows(engine: Engine, schema: str, user_id: str, sql: str, **params: str) -> list[Any]:
    """*sql*'s rows as *user_id* reads them under the row policy."""
    with engine.begin() as conn:
        _scoped(conn, schema, user_id)
        return list(conn.execute(text(sql), params).mappings())


class TestCreateThenHours:
    def test_a_new_relationship_reads_back_with_no_hours(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        acting["id"] = _A
        created = _create(api, state="OR", supervisor_credential="LPC-S")

        assert created["relationship_type"] == "pre_licensure"
        assert created["supervisor_name"] == "Dr. Rowan Vale"
        assert (created["state"], created["supervisor_credential"]) == ("OR", "LPC-S")
        assert created["status"] == "active"
        assert created["compliance_item_id"] is None
        stored = _rows(
            engine,
            tenant_schema,
            _A,
            "SELECT user_id FROM supervision_relationships WHERE id = :id",
            id=created["id"],
        )
        assert [str(r["user_id"]) for r in stored] == [_A]

        assert _hours(api, created["id"]) == {
            "supervision_relationship_id": created["id"],
            "total_hours": "0",
            "entry_count": 0,
            "entries": [],
        }

    def test_logged_hours_sum_and_order_by_date(
        self, api: TestClient, acting: dict[str, str]
    ) -> None:
        acting["id"] = _A
        rel_id = _create(api)["id"]
        later = _log(api, rel_id, "2026-03-10", "2.25")
        earlier = _log(api, rel_id, "2026-03-03", "1.5")
        assert later["supervision_relationship_id"] == rel_id

        accrual = _hours(api, rel_id)
        assert accrual["total_hours"] == "3.75"
        assert accrual["entry_count"] == 2
        assert [e["id"] for e in accrual["entries"]] == [earlier["id"], later["id"]]


class TestReviewDate:
    def test_a_review_date_creates_and_links_a_review_task(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        acting["id"] = _A
        created = _create(api, next_review_date="2027-02-01")

        assert created["compliance_item_id"] is not None
        task = _rows(
            engine,
            tenant_schema,
            _A,
            "SELECT item_type, label, due_date::text AS due FROM tasks WHERE id = :id",
            id=created["compliance_item_id"],
        )
        assert [dict(t) for t in task] == [
            {
                "item_type": "supervision_review",
                "label": "Dr. Rowan Vale supervision review",
                "due": "2027-02-01",
            }
        ]


class TestEditAndDelete:
    def test_edit_lists_and_delete_takes_the_hours_with_it(
        self, api: TestClient, acting: dict[str, str], engine: Engine, tenant_schema: str
    ) -> None:
        acting["id"] = _A
        rel_id = _create(api)["id"]
        _log(api, rel_id, "2026-04-01", "1")

        edited = api.put(
            f"/api/supervision/{rel_id}", json={**_PAYLOAD, "status": "ended", "notes": "Moved"}
        )
        assert edited.status_code == 200, edited.text
        assert (edited.json()["status"], edited.json()["notes"]) == ("ended", "Moved")
        listed = {r["id"]: r["status"] for r in api.get("/api/supervision").json()}
        assert listed[rel_id] == "ended"

        assert api.delete(f"/api/supervision/{rel_id}").status_code == 204
        assert api.get(f"/api/supervision/{rel_id}/hours").status_code == 404
        left = _rows(
            engine,
            tenant_schema,
            _A,
            "SELECT id FROM supervision_hours WHERE supervision_relationship_id = :id",
            id=rel_id,
        )
        assert left == []


class TestAnotherClinician:
    def test_a_colleague_cannot_list_read_log_edit_or_delete(
        self, api: TestClient, acting: dict[str, str]
    ) -> None:
        acting["id"] = _A
        rel_id = _create(api)["id"]
        _log(api, rel_id, "2026-05-01", "1")

        acting["id"] = _B
        assert rel_id not in {r["id"] for r in api.get("/api/supervision").json()}
        path = f"/api/supervision/{rel_id}"
        assert api.get(f"{path}/hours").status_code == 404
        hours = {"logged_date": "2026-05-02", "hours": "1", "kind": "individual"}
        assert api.post(f"{path}/hours", json=hours).status_code == 404
        assert api.put(path, json=_PAYLOAD).status_code == 404
        assert api.delete(path).status_code == 404

        acting["id"] = _A
        assert _hours(api, rel_id)["entry_count"] == 1
