# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What a clinician sees when she asks where her panel applications stand.

The screen's whole argument is its order: what she owes comes first, soonest
deadline at the top, and everything Pablo is carrying follows. That ordering is
load-bearing rather than cosmetic — a board sorted by payer name makes her read
all of it to find the one thing she has to do, which is the process she was
trying to stop carrying. So it is asserted here rather than left to the
component.

``needs_you`` is asserted separately from the rows because a reminder built on
this endpoint and the screen rendering it must not be able to disagree about
whether she owes anything.

Runs the real router against a real provisioned practice schema. The query
under test crosses the tenant/platform line — ``payers`` is per-tenant,
``panel_applications`` is platform-scoped and row-secured — and neither half of
that survives a substitute database: the join resolves through the session's
``search_path``, what limits the rows to hers is a row-level-security policy,
and whether NULLs sort first or last is a backend decision rather than a
portable one.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from alembic import command
from alembic.config import Config
from app.api_errors import register_exception_handlers
from app.auth.route_access import subscription_exempt
from app.auth.service import TenantContext, get_current_user, get_tenant_context
from app.db import arm_current_user_id, get_db_session, set_tenant_schema
from app.db.models import PayerRow
from app.db.platform_models import PlatformPanelApplicationRow
from app.db.provisioning import create_practice_schema
from app.models import User
from app.routes import credentialing as credentialing_routes
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.engine import Engine

_DB_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not _DB_URL or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason=(
        "PostgreSQL not configured. Set DATABASE_URL and "
        "DATABASE_BACKEND=postgres; testcontainers should set both."
    ),
)

_SUFFIX = uuid.uuid4().hex[:8]
_SCHEMA = f"practice_test_panels_{_SUFFIX}"
_PRACTICE_ID = f"practice-panels-{_SUFFIX}"
_USER_ID = str(uuid.uuid4())
_URL = "/api/credentialing/panel-applications"

_NOW = datetime(2026, 9, 13, 12, 0, tzinfo=UTC)


def _user() -> User:
    return User(
        id=_USER_ID,
        email="therapist@example.com",
        name="Test Therapist",
        created_at=_NOW,
        baa_accepted_at=_NOW,
        baa_version="2024-01-01",
    )


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    command.upgrade(cfg, "head")
    eng = create_engine(_DB_URL, pool_pre_ping=True)
    create_practice_schema(eng, _SCHEMA)
    yield eng
    with eng.connect() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{_SCHEMA}" CASCADE'))
        conn.commit()
    eng.dispose()


@pytest.fixture
def harness(engine: Engine) -> Iterator[dict[str, Any]]:
    """A session scoped and armed the way a request arrives.

    Arming is not ceremony here: the app connects as a role that does not
    bypass row security, so an unarmed session reads the platform table as
    empty and every assertion below would be asserting about an empty board.
    """
    session = Session(engine)
    set_tenant_schema(session, _SCHEMA)
    arm_current_user_id(session, _USER_ID)

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(credentialing_routes.router)
    app.dependency_overrides[get_current_user] = _user
    app.dependency_overrides[get_tenant_context] = lambda: TenantContext(
        user_id=_USER_ID, practice_id=_PRACTICE_ID, practice_schema=_SCHEMA
    )
    app.dependency_overrides[subscription_exempt] = lambda: None
    app.dependency_overrides[get_db_session] = lambda: session
    client = TestClient(app, raise_server_exceptions=False)
    try:
        yield {"client": client, "session": session}
    finally:
        # The schema and the platform table outlive each test, so each one
        # clears up after itself rather than inheriting the last one's board.
        session.rollback()
        session.execute(text("DELETE FROM platform.panel_applications"))
        session.execute(text(f"DELETE FROM {_SCHEMA}.payers"))  # noqa: S608 — schema name, not user input
        session.commit()
        session.close()


def _payer(session: Session, name: str) -> str:
    payer_id = str(uuid.uuid4())
    session.add(
        PayerRow(id=payer_id, name=name, payer_id="60054", created_at=_NOW, updated_at=_NOW)
    )
    session.flush()
    return payer_id


def _application(session: Session, payer_name: str, **overrides: Any) -> str:
    """One application against a payer of its own, so names stay distinguishable."""
    row_id = str(uuid.uuid4())
    fields: dict[str, Any] = {
        "id": row_id,
        "user_id": _USER_ID,
        # Which practice the payer belongs to. The application is
        # platform-scoped now, so this is what says which schema to resolve
        # its payer in.
        "practice_id": _PRACTICE_ID,
        "payer_id": _payer(session, payer_name),
        "status": "submitted",
        "action_owner": "pablo",
        "created_at": _NOW,
        "updated_at": _NOW,
    }
    fields.update(overrides)
    session.add(PlatformPanelApplicationRow(**fields))
    session.commit()
    return row_id


def _colleagues_application(
    session: Session, colleague: str | None = None, **overrides: Any
) -> str:
    """A colleague's row, written by a session armed as the colleague."""
    colleague = colleague or str(uuid.uuid4())
    row_id = str(uuid.uuid4())
    with Session(session.get_bind()) as other:
        set_tenant_schema(other, _SCHEMA)
        arm_current_user_id(other, colleague)
        fields: dict[str, Any] = {
            "id": row_id,
            "user_id": colleague,
            "practice_id": _PRACTICE_ID,
            "payer_id": _payer(other, "Colleague's payer"),
            "status": "submitted",
            "action_owner": "therapist",
            "created_at": _NOW,
            "updated_at": _NOW,
        }
        fields.update(overrides)
        other.add(PlatformPanelApplicationRow(**fields))
        other.commit()
    return row_id


def _names(body: dict[str, Any]) -> list[str]:
    return [row["payer_name"] for row in body["data"]]


class TestWhenSheOwesNothing:
    def test_no_applications_at_all_is_an_answer_not_an_error(
        self, harness: dict[str, Any]
    ) -> None:
        body = harness["client"].get(_URL).json()

        assert body == {"data": [], "needs_you": 0}

    def test_applications_that_are_all_ours_report_nothing_owed(
        self, harness: dict[str, Any]
    ) -> None:
        """The case the screen has to say out loud rather than render as an empty table."""
        _application(harness["session"], "Aetna", action_owner="pablo")
        _application(harness["session"], "Cigna", action_owner="pablo")

        body = harness["client"].get(_URL).json()

        assert len(body["data"]) == 2
        assert body["needs_you"] == 0


class TestTheOrderIsTheArgument:
    def test_what_she_owes_comes_first_however_old_the_rest_is(
        self, harness: dict[str, Any]
    ) -> None:
        """Recency must not be able to bury the one row she has to act on."""
        _application(
            harness["session"],
            "Older, ours",
            action_owner="pablo",
            created_at=_NOW - timedelta(days=90),
        )
        _application(harness["session"], "Newer, hers", action_owner="therapist")

        assert _names(harness["client"].get(_URL).json()) == ["Newer, hers", "Older, ours"]

    def test_among_her_own_the_soonest_deadline_is_on_top(self, harness: dict[str, Any]) -> None:
        _application(
            harness["session"],
            "Due later",
            action_owner="therapist",
            due_at=_NOW + timedelta(days=30),
        )
        _application(
            harness["session"],
            "Due sooner",
            action_owner="therapist",
            due_at=_NOW + timedelta(days=3),
        )

        assert _names(harness["client"].get(_URL).json())[:2] == ["Due sooner", "Due later"]

    def test_an_undated_row_sorts_below_a_dated_one_rather_than_above_it(
        self, harness: dict[str, Any]
    ) -> None:
        """NULL due_at means no deadline WE set, not a deadline of zero.

        Postgres sorts NULLs LAST ascending by default — which happens to be
        what this screen wants — but the query says so explicitly, because the
        default is a backend's choice and the consequence of the other one is
        every undated row burying the deadline that kills an application when
        it passes.
        """
        _application(harness["session"], "No deadline", action_owner="therapist", due_at=None)
        _application(
            harness["session"],
            "Has a deadline",
            action_owner="therapist",
            due_at=_NOW + timedelta(days=45),
        )

        assert _names(harness["client"].get(_URL).json()) == ["Has a deadline", "No deadline"]

    @pytest.mark.parametrize("status", ["effective", "denied"])
    def test_a_finished_application_sinks_even_when_it_is_marked_hers(
        self, harness: dict[str, Any], status: str
    ) -> None:
        """Contracted or refused, it is history — and history does not owe her anything."""
        _application(harness["session"], "Finished", action_owner="therapist", status=status)
        _application(harness["session"], "Still running", action_owner="pablo")

        assert _names(harness["client"].get(_URL).json()) == ["Still running", "Finished"]


class TestNeedsYou:
    def test_it_counts_only_what_is_hers(self, harness: dict[str, Any]) -> None:
        _application(harness["session"], "Hers", action_owner="therapist")
        _application(harness["session"], "Ours", action_owner="pablo")

        assert harness["client"].get(_URL).json()["needs_you"] == 1

    def test_a_finished_application_is_not_something_she_still_owes(
        self, harness: dict[str, Any]
    ) -> None:
        """An application that went effective while marked hers is done, not outstanding."""
        _application(harness["session"], "Contracted", action_owner="therapist", status="effective")

        body = harness["client"].get(_URL).json()

        assert len(body["data"]) == 1
        assert body["needs_you"] == 0


class TestWhatEachRowSays:
    def test_the_waiting_time_answers_the_question_she_actually_has(
        self, harness: dict[str, Any]
    ) -> None:
        """ "In review" does not say whether the silence means something is wrong."""
        _application(
            harness["session"],
            "Aetna",
            status="in_review",
            submitted_at=_NOW - timedelta(days=42),
        )

        row = harness["client"].get(_URL).json()["data"][0]

        assert row["status"] == "in_review"
        assert row["days_since_submitted"] >= 42

    def test_an_unsubmitted_application_has_no_waiting_time_rather_than_zero(
        self, harness: dict[str, Any]
    ) -> None:
        _application(harness["session"], "Aetna", status="researching", submitted_at=None)

        assert harness["client"].get(_URL).json()["data"][0]["days_since_submitted"] is None

    def test_what_it_is_waiting_on_is_passed_through_in_her_words(
        self, harness: dict[str, Any]
    ) -> None:
        """``awaiting`` is written for her, so it is shown rather than mapped to a label."""
        _application(
            harness["session"],
            "Cigna",
            action_owner="therapist",
            status="info_requested",
            awaiting="Sign and return the W-9 they sent on the 3rd.",
        )

        row = harness["client"].get(_URL).json()["data"][0]

        assert row["awaiting"] == "Sign and return the W-9 they sent on the 3rd."

    def test_the_payer_name_is_joined_rather_than_copied(self, harness: dict[str, Any]) -> None:
        """An insurer renamed in Settings is renamed here too, with no backfill."""
        session = harness["session"]
        _application(session, "Blue Cross")
        payer = session.query(PayerRow).one()
        payer.name = "BCBS of Arizona"
        session.commit()

        assert _names(harness["client"].get(_URL).json()) == ["BCBS of Arizona"]


class TestSheSeesOnlyHerOwn:
    def test_a_colleagues_application_does_not_come_back(self, harness: dict[str, Any]) -> None:
        """The isolation claim, on a database that can actually refuse.

        It used to be asserted against an engine with no row security, where a
        filter the query no longer has and a policy that had never run were
        indistinguishable. Here the row is written by a second, separately
        armed session and the policy is the only thing standing between it and
        the response.
        """
        _colleagues_application(harness["session"])

        body = harness["client"].get(_URL).json()

        assert body == {"data": [], "needs_you": 0}


def _stored(session: Session, row_id: str) -> PlatformPanelApplicationRow | None:
    session.expire_all()
    return session.get(PlatformPanelApplicationRow, row_id)


class TestSheFilesHerOwn:
    def test_an_application_she_adds_is_hers_to_act_on(self, harness: dict[str, Any]) -> None:
        payer_id = _payer(harness["session"], "Optum")
        harness["session"].commit()

        response = harness["client"].post(
            _URL,
            json={
                "payer_id": payer_id,
                "status": "submitted",
                "submitted_at": "2026-12-06T05:00:00Z",
                "due_at": "2027-01-10T05:00:00Z",
                "reference": "OPT-1",
                "notes": "Spoke to Dana.",
            },
        )

        assert response.status_code == 201, response.text
        body = response.json()
        assert body["payer_name"] == "Optum"
        assert body["filed_by"] == "clinician"
        assert body["action_owner"] == "therapist"
        stored = _stored(harness["session"], body["id"])
        assert stored is not None
        assert stored.user_id == _USER_ID
        assert stored.practice_id == _PRACTICE_ID
        assert stored.filed_by == "clinician"
        assert stored.reference == "OPT-1"
        assert stored.notes == "Spoke to Dana."
        assert _names(harness["client"].get(_URL).json()) == ["Optum"]

    @pytest.mark.parametrize(
        "extra",
        [{"filed_by": "operator"}, {"action_owner": "pablo"}, {"awaiting": "Sign it"}],
    )
    def test_she_cannot_set_who_filed_it_whose_move_it_is_or_awaiting(
        self, harness: dict[str, Any], extra: dict[str, str]
    ) -> None:
        payer_id = _payer(harness["session"], "Optum")
        harness["session"].commit()

        response = harness["client"].post(_URL, json={"payer_id": payer_id, **extra})

        assert response.status_code == 422
        assert harness["client"].get(_URL).json()["data"] == []

    def test_a_payer_outside_her_practice_is_refused(self, harness: dict[str, Any]) -> None:
        response = harness["client"].post(_URL, json={"payer_id": str(uuid.uuid4())})

        assert response.status_code == 400
        assert harness["client"].get(_URL).json()["data"] == []

    def test_an_unknown_status_is_refused(self, harness: dict[str, Any]) -> None:
        payer_id = _payer(harness["session"], "Optum")
        harness["session"].commit()

        response = harness["client"].post(_URL, json={"payer_id": payer_id, "status": "approved"})

        assert response.status_code == 422


class TestSheChangesHerOwn:
    def test_she_can_mark_her_own_application_in_network(self, harness: dict[str, Any]) -> None:
        """A self-hosted clinician has nobody else to record it."""
        row_id = _application(harness["session"], "Optum", filed_by="clinician")

        response = harness["client"].patch(
            f"{_URL}/{row_id}",
            json={"status": "effective", "effective_at": "2026-12-14T05:00:00Z"},
        )

        assert response.status_code == 200, response.text
        stored = _stored(harness["session"], row_id)
        assert stored is not None
        assert stored.status == "effective"
        assert stored.effective_at == datetime(2026, 12, 14, 5, tzinfo=UTC)
        assert stored.filed_by == "clinician"

    def test_fields_she_does_not_name_are_left_alone(self, harness: dict[str, Any]) -> None:
        row_id = _application(harness["session"], "Optum", filed_by="clinician", reference="OPT-1")

        harness["client"].patch(f"{_URL}/{row_id}", json={"notes": "Called again."})

        stored = _stored(harness["session"], row_id)
        assert stored is not None
        assert (stored.reference, stored.notes) == ("OPT-1", "Called again.")

    def test_she_can_clear_her_follow_up_date(self, harness: dict[str, Any]) -> None:
        row_id = _application(harness["session"], "Optum", filed_by="clinician", due_at=_NOW)

        harness["client"].patch(f"{_URL}/{row_id}", json={"due_at": None})

        stored = _stored(harness["session"], row_id)
        assert stored is not None
        assert stored.due_at is None

    @pytest.mark.parametrize(
        "extra", [{"filed_by": "operator"}, {"action_owner": "pablo"}, {"status": None}]
    )
    def test_the_fixed_fields_cannot_be_changed(
        self, harness: dict[str, Any], extra: dict[str, Any]
    ) -> None:
        row_id = _application(
            harness["session"], "Optum", filed_by="clinician", action_owner="therapist"
        )

        response = harness["client"].patch(f"{_URL}/{row_id}", json=extra)

        assert response.status_code in (400, 422)
        stored = _stored(harness["session"], row_id)
        assert stored is not None
        assert (stored.filed_by, stored.action_owner, stored.status) == (
            "clinician",
            "therapist",
            "submitted",
        )

    def test_she_can_delete_her_own(self, harness: dict[str, Any]) -> None:
        row_id = _application(harness["session"], "Optum", filed_by="clinician")

        response = harness["client"].delete(f"{_URL}/{row_id}")

        assert response.status_code == 204
        assert _stored(harness["session"], row_id) is None


class TestRowsFiledForHer:
    def test_an_operator_filed_row_cannot_be_changed(self, harness: dict[str, Any]) -> None:
        row_id = _application(harness["session"], "Aetna", status="in_review")

        response = harness["client"].patch(f"{_URL}/{row_id}", json={"status": "effective"})

        assert response.status_code == 403
        stored = _stored(harness["session"], row_id)
        assert stored is not None
        assert stored.status == "in_review"

    def test_an_operator_filed_row_cannot_be_deleted(self, harness: dict[str, Any]) -> None:
        row_id = _application(harness["session"], "Aetna")

        deleted = harness["client"].delete(f"{_URL}/{row_id}")
        assert deleted.status_code == 403
        assert _stored(harness["session"], row_id) is not None

    def test_a_row_handed_to_an_operator_becomes_read_only(self, harness: dict[str, Any]) -> None:
        """The hand-over happens outside this repo, by setting the column."""
        session = harness["session"]
        row_id = _application(session, "Cigna", filed_by="clinician")
        assert harness["client"].patch(f"{_URL}/{row_id}", json={"notes": "a"}).status_code == 200

        session.execute(
            text("UPDATE platform.panel_applications SET filed_by = 'operator' WHERE id = :id"),
            {"id": row_id},
        )
        session.commit()

        assert harness["client"].patch(f"{_URL}/{row_id}", json={"notes": "b"}).status_code == 403
        assert harness["client"].get(_URL).json()["data"][0]["filed_by"] == "operator"

    def test_existing_rows_read_as_operator_filed(self, harness: dict[str, Any]) -> None:
        """A writer that never names the column gets the server default."""
        session = harness["session"]
        payer_id = _payer(session, "Aetna")
        session.execute(
            text(
                "INSERT INTO platform.panel_applications (id, user_id, practice_id, payer_id,"
                " status, action_owner, created_at, updated_at) VALUES (:id, :user, :practice,"
                " :payer, 'submitted', 'pablo', now(), now())"
            ),
            {
                "id": str(uuid.uuid4()),
                "user": _USER_ID,
                "practice": _PRACTICE_ID,
                "payer": payer_id,
            },
        )
        session.commit()

        assert harness["client"].get(_URL).json()["data"][0]["filed_by"] == "operator"


class TestAColleaguesRow:
    @pytest.mark.parametrize("method", ["patch", "delete"])
    def test_a_colleagues_row_answers_as_an_unknown_one_and_is_untouched(
        self, harness: dict[str, Any], method: str
    ) -> None:
        colleague = str(uuid.uuid4())
        row_id = _colleagues_application(harness["session"], colleague, filed_by="clinician")

        kwargs: dict[str, Any] = {"json": {"notes": "x"}} if method == "patch" else {}
        send = getattr(harness["client"], method)
        theirs = send(f"{_URL}/{row_id}", **kwargs)
        unknown = send(f"{_URL}/{uuid.uuid4()}", **kwargs)

        assert theirs.status_code == unknown.status_code == 404
        assert theirs.json() == unknown.json()
        with Session(harness["session"].get_bind()) as other:
            arm_current_user_id(other, colleague)
            row = other.get(PlatformPanelApplicationRow, row_id)
            assert row is not None
            assert row.notes is None


class TestAPayerSinceRemoved:
    def test_the_row_still_shows_and_can_be_deleted(self, harness: dict[str, Any]) -> None:
        session = harness["session"]
        row_id = _application(session, "Gone Payer", filed_by="clinician")
        session.execute(text(f"DELETE FROM {_SCHEMA}.payers"))  # noqa: S608 — schema name, not user input
        session.commit()

        listed = harness["client"].get(_URL)
        assert listed.status_code == 200
        assert listed.json()["data"][0]["payer_name"] is None

        deleted = harness["client"].delete(f"{_URL}/{row_id}")
        assert deleted.status_code == 204


class TestHerFollowUpDate:
    def test_a_past_follow_up_date_counts_and_a_future_one_does_not(
        self, harness: dict[str, Any]
    ) -> None:
        now = datetime.now(UTC)
        session = harness["session"]
        _application(
            session,
            "Past due",
            filed_by="clinician",
            action_owner="therapist",
            due_at=now - timedelta(days=1),
        )
        _application(
            session,
            "Not yet",
            filed_by="clinician",
            action_owner="therapist",
            due_at=now + timedelta(days=1),
        )
        _application(session, "No date", filed_by="clinician", action_owner="therapist")
        _application(
            session,
            "Done",
            filed_by="clinician",
            action_owner="therapist",
            status="effective",
            due_at=now - timedelta(days=1),
        )
        _application(session, "Operator, hers", action_owner="therapist")
        _application(session, "Operator, ours", action_owner="pablo")

        body = harness["client"].get(_URL).json()

        flagged = {row["payer_name"] for row in body["data"] if row["needs_you"]}
        assert flagged == {"Past due", "Operator, hers"}
        assert body["needs_you"] == 2
