# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Whoever bills sets a colleague's visit codes, grant or not, and never reads the note.

The practice and the seeded visit of ``test_biller_claims_routes``: C's client, a
coded visit nobody else holds a grant on, run as the app's NOBYPASSRLS role.

What each test would catch: ``practice_caller_bills`` or the visit coder's policies
missing an arm (owner, admin, biller role); the writer taking the note's source or
keeping the question; a member who may not bill getting through the route, the
appointment edit or the function itself; a reopened visit written; a write unaudited.

Run: ``make test-integration``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from tests_integration.api import test_biller_claims_routes as claims
from tests_integration.api import test_remove_practice_member as removal
from tests_integration.api.test_coverage import _scoped
from tests_integration.api.test_practice_roles_routes import _as

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import Engine

pytestmark = removal.pytestmark

practice = removal.practice
acting = removal.acting
joiners = claims.joiners
billed = claims.billed

_OWNER, _ADMIN, _C, _E = removal._OWNER, removal._ADMIN, removal._C, removal._E
_STAFF_BILLER, _CLINICIAN_BILLER = claims._STAFF_BILLER, claims._CLINICIAN_BILLER
_CODES = (
    "service_code",
    "add_on_code",
    "codes_source",
    "note_em_code",
    "note_add_on_code",
    "billing_question",
    "billing_question_codes",
    "codes_reopened",
)
_NOTE_CODED = {"service_code": "99214", "codes_source": "note", "note_em_code": "99214"}
_SET = "SELECT * FROM practice_bill_visit_codes(CAST(:v AS uuid), '99213', NULL, now())"


def _set_columns(engine: Engine, schema: str, visit: str, **columns: Any) -> None:
    """Code C's visit as signing would, through C's own row policy."""
    assignments = ", ".join(
        f"{k} = CAST(:{k} AS jsonb)" if k == "billing_question_codes" else f"{k} = :{k}"
        for k in columns
    )
    with engine.begin() as conn:
        _scoped(conn, schema, _C)
        conn.execute(
            text(f"UPDATE appointments SET {assignments} WHERE id = CAST(:v AS uuid)"),  # noqa: S608 — fixed names
            {**columns, "v": visit},
        )


def _codes(engine: Engine, schema: str, visit: str) -> dict[str, Any]:
    with engine.begin() as conn:
        _scoped(conn, schema, _C)
        row = conn.execute(
            text(f"SELECT {', '.join(_CODES)} FROM appointments WHERE id = CAST(:v AS uuid)"),  # noqa: S608 — fixed names
            {"v": visit},
        ).one()
    return dict(row._mapping)


def _grant(engine: Engine, schema: str, user_id: str, client: str, *, ended: bool) -> None:
    with engine.begin() as conn:
        _scoped(conn, schema, user_id)
        conn.execute(
            text(
                "INSERT INTO patient_clinicians (patient_id, user_id, granted_by, role, expires_at)"
                " VALUES (CAST(:p AS uuid), :u, :u, 'co_treating',"
                " CASE WHEN :ended THEN now() - interval '1 day' END)"
            ),
            {"p": client, "u": user_id, "ended": ended},
        )


def _updates(engine: Engine, schema: str, visit: str, actor: str) -> list[dict[str, Any]]:
    """The changes of each APPOINTMENT_UPDATED row ``actor`` wrote about the visit."""
    with engine.connect() as conn:
        conn.execute(text("SET LOCAL app.allow_audit_purge = 'on'"))
        rows = conn.execute(
            text(
                f"SELECT changes FROM {schema}.audit_logs WHERE resource_id = :v"  # noqa: S608 — schema name
                " AND user_id = :u AND action = 'appointment_updated' ORDER BY timestamp"
            ),
            {"v": visit, "u": actor},
        ).all()
        conn.rollback()
    return [dict(r.changes) for r in rows]


_CHOSEN = sorted(
    (
        "service_code",
        "add_on_code",
        "codes_source",
        "billing_question",
        "billing_question_codes",
        "codes_changed_at",
    )
)


class TestBillersSetCodes:
    @pytest.mark.parametrize(
        "who", [_STAFF_BILLER, _CLINICIAN_BILLER], ids=["staff_biller", "clinician_biller"]
    )
    def test_a_biller_without_a_grant_overrides_the_notes_code(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: claims._Billed,
        engine: Engine,
        practice: tuple[str, str],
        who: str,
    ) -> None:
        schema = practice[1]
        _set_columns(engine, schema, billed.visit, **_NOTE_CODED)

        response = _as(api, acting, who).put(
            f"/api/appointments/{billed.visit}/billing-codes", json={"service_code": "99213"}
        )

        assert response.status_code == 200, response.text
        assert set(response.json()) == {*_CODES, "may_choose"}
        codes = _codes(engine, schema, billed.visit)
        assert (codes["service_code"], codes["codes_source"], codes["note_em_code"]) == (
            "99213",
            "hand",
            "99214",
        )
        assert _updates(engine, schema, billed.visit, who) == [{"changed_fields": _CHOSEN}]

    def test_a_biller_with_a_grant_answers_the_code_question_as_hand_set(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: claims._Billed,
        engine: Engine,
        practice: tuple[str, str],
    ) -> None:
        schema = practice[1]
        _grant(engine, schema, _CLINICIAN_BILLER, billed.client, ended=False)
        _set_columns(
            engine,
            schema,
            billed.visit,
            **_NOTE_CODED,
            billing_question="code_undecided",
            billing_question_codes='["99214", "99215"]',
        )

        response = _as(api, acting, _CLINICIAN_BILLER).put(
            f"/api/appointments/{billed.visit}/billing-codes", json={"service_code": "99215"}
        )

        assert response.status_code == 200, response.text
        codes = _codes(engine, schema, billed.visit)
        assert (codes["service_code"], codes["codes_source"]) == ("99215", "hand")
        assert (codes["billing_question"], codes["billing_question_codes"]) == (None, None)

    @pytest.mark.parametrize(
        ("who", "ended_grant"),
        [(_OWNER, False), (_ADMIN, False), (_CLINICIAN_BILLER, True)],
        ids=["owner", "admin", "biller_with_an_ended_grant"],
    )
    def test_the_owner_an_admin_and_a_biller_whose_grant_ended_set_codes(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: claims._Billed,
        engine: Engine,
        practice: tuple[str, str],
        who: str,
        ended_grant: bool,
    ) -> None:
        schema = practice[1]
        if ended_grant:
            _grant(engine, schema, who, billed.client, ended=True)

        response = _as(api, acting, who).put(
            f"/api/appointments/{billed.visit}/billing-codes",
            json={"service_code": "99214", "add_on_code": "90836"},
        )

        assert response.status_code == 200, response.text
        codes = _codes(engine, schema, billed.visit)
        assert (codes["service_code"], codes["add_on_code"]) == ("99214", "90836")

    def test_two_biller_saves_the_last_wins_and_both_are_audited(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: claims._Billed,
        engine: Engine,
        practice: tuple[str, str],
    ) -> None:
        schema = practice[1]
        client = _as(api, acting, _STAFF_BILLER)
        path = f"/api/appointments/{billed.visit}/billing-codes"

        first = client.put(path, json={"service_code": "99213"})
        second = client.put(path, json={"service_code": "99215"})

        assert (first.status_code, second.status_code) == (200, 200)
        assert _codes(engine, schema, billed.visit)["service_code"] == "99215"
        changes = _updates(engine, schema, billed.visit, _STAFF_BILLER)
        assert changes == [{"changed_fields": _CHOSEN}] * 2
        assert "99215" not in str(changes)

    def test_a_reopened_visit_is_a_conflict_and_keeps_its_codes(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: claims._Billed,
        engine: Engine,
        practice: tuple[str, str],
    ) -> None:
        schema = practice[1]
        _set_columns(engine, schema, billed.visit, **_NOTE_CODED, codes_reopened=True)

        response = _as(api, acting, _STAFF_BILLER).put(
            f"/api/appointments/{billed.visit}/billing-codes", json={"service_code": "99213"}
        )

        assert response.status_code == 409, response.text
        assert _codes(engine, schema, billed.visit)["service_code"] == "99214"
        assert _updates(engine, schema, billed.visit, _STAFF_BILLER) == []


class TestBillersReadCodes:
    def test_a_biller_without_a_grant_reads_the_codes_and_question(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: claims._Billed,
        engine: Engine,
        practice: tuple[str, str],
    ) -> None:
        _set_columns(
            engine,
            practice[1],
            billed.visit,
            **_NOTE_CODED,
            billing_question="code_undecided",
            billing_question_codes='["99214", "99215"]',
        )

        response = _as(api, acting, _STAFF_BILLER).get(
            f"/api/appointments/{billed.visit}/billing-codes"
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["service_code"], body["billing_question"], body["may_choose"]) == (
            "99214",
            "code_undecided",
            True,
        )
        assert body["billing_question_codes"] == ["99214", "99215"]

    def test_a_colleague_who_may_not_bill_is_refused_as_before(
        self, api: TestClient, acting: dict[str, str], billed: claims._Billed
    ) -> None:
        response = _as(api, acting, _E).get(f"/api/appointments/{billed.visit}/billing-codes")
        assert response.status_code == 404, response.text


class TestTheRefused:
    def test_a_granted_colleague_who_may_not_bill_is_refused_everywhere(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: claims._Billed,
        engine: Engine,
        practice: tuple[str, str],
    ) -> None:
        schema = practice[1]
        _grant(engine, schema, _E, billed.client, ended=False)
        client = _as(api, acting, _E)

        put = client.put(
            f"/api/appointments/{billed.visit}/billing-codes", json={"service_code": "99213"}
        )
        patch = client.patch(f"/api/appointments/{billed.visit}", json={"service_code": "99213"})

        assert (put.status_code, patch.status_code) == (403, 403), (put.text, patch.text)
        assert _codes(engine, schema, billed.visit)["service_code"] == "90834"

    @pytest.mark.parametrize("armed", [_E, ""], ids=["clinician_who_may_not_bill", "unarmed"])
    def test_the_writer_itself_refuses_whoever_does_not_bill(
        self, engine: Engine, practice: tuple[str, str], billed: claims._Billed, armed: str
    ) -> None:
        with engine.connect() as conn:
            _scoped(conn, practice[1], armed)
            with pytest.raises(ProgrammingError, match="no caller armed who bills"):
                conn.execute(text(_SET), {"v": billed.visit})
            conn.rollback()
        assert _codes(engine, practice[1], billed.visit)["service_code"] == "90834"

    def test_control_the_writer_answers_a_biller(
        self, engine: Engine, practice: tuple[str, str], billed: claims._Billed
    ) -> None:
        with engine.begin() as conn:
            _scoped(conn, practice[1], _STAFF_BILLER)
            row = conn.execute(text(_SET), {"v": billed.visit}).one()
        assert (row.service_code, row.codes_source, str(row.patient_id)) == (
            "99213",
            "hand",
            billed.client,
        )


class TestTheAppointmentEdit:
    @pytest.mark.parametrize(
        ("code", "add_on"), [("99215", "90836"), ("90837", None)], ids=["em", "not_em"]
    )
    def test_a_biller_changes_a_colleagues_service_code_alone(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: claims._Billed,
        engine: Engine,
        practice: tuple[str, str],
        code: str,
        add_on: str | None,
    ) -> None:
        schema = practice[1]
        _set_columns(engine, schema, billed.visit, **_NOTE_CODED, add_on_code="90836")

        response = _as(api, acting, _STAFF_BILLER).patch(
            f"/api/appointments/{billed.visit}", json={"service_code": code}
        )

        assert response.status_code == 200, response.text
        codes = _codes(engine, schema, billed.visit)
        assert (codes["service_code"], codes["add_on_code"], codes["codes_source"]) == (
            code,
            add_on,
            "hand",
        )

    @pytest.mark.parametrize(
        "other",
        [{"modifiers": ["95"]}, {"start_at": "2031-01-01T10:00:00Z"}],
        ids=["modifiers", "start_at"],
    )
    def test_anything_beside_the_service_code_is_refused_and_nothing_changes(
        self,
        api: TestClient,
        acting: dict[str, str],
        billed: claims._Billed,
        engine: Engine,
        practice: tuple[str, str],
        other: dict[str, Any],
    ) -> None:
        response = _as(api, acting, _STAFF_BILLER).patch(
            f"/api/appointments/{billed.visit}", json={"service_code": "99213", **other}
        )

        assert response.status_code == 403, response.text
        codes = _codes(engine, practice[1], billed.visit)
        assert codes["service_code"] == "90834"


def test_a_deleted_clients_visit_is_not_found_and_keeps_its_codes(
    api: TestClient,
    acting: dict[str, str],
    billed: claims._Billed,
    engine: Engine,
    practice: tuple[str, str],
) -> None:
    schema = practice[1]
    with engine.begin() as conn:
        _scoped(conn, schema, _C)
        conn.execute(
            text("UPDATE patients SET deleted_at = now() WHERE id = CAST(:p AS uuid)"),
            {"p": billed.client},
        )
    client = _as(api, acting, _STAFF_BILLER)
    path = f"/api/appointments/{billed.visit}/billing-codes"

    read, write = client.get(path), client.put(path, json={"service_code": "99213"})

    assert (read.status_code, write.status_code) == (404, 404), (read.text, write.text)
    assert _codes(engine, schema, billed.visit)["service_code"] == "90834"
