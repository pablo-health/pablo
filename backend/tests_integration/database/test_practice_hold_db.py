# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A practice hold against real PostgreSQL.

Placing and releasing (from the routes and from the CLI) with their audit
rows; at most one active hold; the request gate on a held practice's members
and nobody else's; and the portal, booking link and website doors closed while
it lasts. The message switch and the gate's refusal shape are unit-tested in
``tests/test_practice_hold.py``.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from app.api_errors import register_exception_handlers
from app.auth.service import get_current_user_no_mfa, require_admin_hardware_key
from app.db import create_standalone_session
from app.db.middleware import DatabaseSessionMiddleware
from app.db.platform_models import (
    BookingLinkRow,
    PlatformUserRow,
    PracticeDomainRow,
    PracticePortalSettingsRow,
    PracticeRow,
    PracticeSiteRow,
)
from app.db.practice_hold_models import PracticeHoldRow
from app.models import User
from app.portal.portal_settings import portal_enabled_for_schema, portal_enabled_in
from app.practice_hold import (
    HoldConflictError,
    PracticeHoldError,
    PracticeNotFoundError,
    active_hold,
    place_hold,
    release_hold,
)
from app.repositories.postgres.booking_link import PostgresBookingLinkRepository
from app.repositories.postgres.platform_audit import PostgresPlatformAuditRepository
from app.routes import practice_hold as practice_hold_routes
from app.services.platform_audit_service import PlatformAuditService
from app.sites.hosts import resolve_site_host
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

pytestmark = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL") or os.environ.get("DATABASE_BACKEND") != "postgres",
    reason="PostgreSQL not configured. Set DATABASE_URL and DATABASE_BACKEND=postgres.",
)

OPERATOR = "operator-1"


def _now() -> datetime:
    return datetime.now(UTC)


def _practice() -> str:
    """A committed practice of its own, with the portal on; returns its id."""
    suffix = uuid.uuid4().hex[:10]
    practice_id = f"hold-test-{suffix}"
    with create_standalone_session() as session:
        session.add(
            PracticeRow(
                id=practice_id,
                name="Hold Test",
                schema_name=f"practice_hold_{suffix}",
                owner_email=f"owner-{suffix}@example.test",
                created_at=_now(),
            )
        )
        session.flush()
        session.add(
            PracticePortalSettingsRow(practice_id=practice_id, enabled=True, updated_at=_now())
        )
        session.commit()
    return practice_id


def _audit(session: Session) -> PlatformAuditService:
    return PlatformAuditService(PostgresPlatformAuditRepository(session))


def _hold(practice_id: str, **kwargs: Any) -> None:
    with create_standalone_session() as session:
        place_hold(
            session,
            practice_id,
            reason="checking details",
            by=OPERATOR,
            audit=_audit(session),
            **kwargs,
        )
        session.commit()


def _release(practice_id: str) -> None:
    with create_standalone_session() as session:
        release_hold(session, practice_id, reason="all clear", by=OPERATOR, audit=_audit(session))
        session.commit()


def _audit_actions(practice_id: str) -> list[tuple[str, str, dict[str, Any]]]:
    with create_standalone_session() as session:
        rows = session.execute(
            text(
                "SELECT action, actor_user_id, details FROM platform.platform_audit_logs"
                " WHERE resource_id = :p ORDER BY timestamp"
            ),
            {"p": practice_id},
        ).all()
    return [(r.action, r.actor_user_id, r.details) for r in rows]


class TestPlaceAndRelease:
    def test_hold_then_release_is_audited_and_keeps_the_record(self) -> None:
        practice = _practice()
        _hold(practice, message="Paused for now.")
        with create_standalone_session() as session:
            hold = active_hold(session, practice)
        assert hold is not None
        assert (hold.message, hold.reason, hold.held_by) == (
            "Paused for now.",
            "checking details",
            OPERATOR,
        )

        _release(practice)

        with create_standalone_session() as session:
            assert active_hold(session, practice) is None
            row = session.execute(
                select(PracticeHoldRow).where(PracticeHoldRow.practice_id == practice)
            ).scalar_one()
        assert (row.released_by, row.release_reason) == (OPERATOR, "all clear")
        assert row.released_at is not None
        actions = _audit_actions(practice)
        assert [(a, actor) for a, actor, _ in actions] == [
            ("practice_hold_placed", OPERATOR),
            ("practice_hold_released", OPERATOR),
        ]
        assert actions[0][2] == {"hold_id": row.id, "reason": "checking details"}
        assert actions[1][2] == {"hold_id": row.id, "reason": "all clear"}

    def test_a_held_practice_cannot_be_held_again_but_a_released_one_can(self) -> None:
        practice = _practice()
        _hold(practice)
        with pytest.raises(HoldConflictError):
            _hold(practice)
        _release(practice)
        with pytest.raises(HoldConflictError):
            _release(practice)
        _hold(practice)
        with create_standalone_session() as session:
            assert active_hold(session, practice) is not None

    def test_the_database_refuses_a_second_active_hold(self) -> None:
        practice = _practice()
        _hold(practice)
        with create_standalone_session() as session:
            session.add(
                PracticeHoldRow(
                    id=str(uuid.uuid4()),
                    practice_id=practice,
                    reason="r",
                    message="m",
                    held_at=_now(),
                    held_by=OPERATOR,
                )
            )
            with pytest.raises(IntegrityError, match="uq_practice_holds_active"):
                session.flush()

    def test_defaults_come_from_the_deployment(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.settings import get_settings

        settings = get_settings()
        monkeypatch.setattr(settings, "practice_hold_later_message", "Write to us.")
        monkeypatch.setattr(settings, "practice_hold_later_after_business_days", 3)
        practice = _practice()
        _hold(practice)
        with create_standalone_session() as session:
            hold = active_hold(session, practice)
        assert hold is not None
        assert hold.message == settings.practice_hold_message
        assert (hold.later_message, hold.later_after_business_days) == ("Write to us.", 3)

    @pytest.mark.parametrize(
        ("kwargs", "error"),
        [
            ({"reason": "  "}, "reason is required"),
            ({"later_message": "Later."}, "or neither"),
            ({"later_after_business_days": 2}, "or neither"),
        ],
    )
    def test_incomplete_requests_are_refused_and_write_nothing(
        self, kwargs: dict[str, Any], error: str
    ) -> None:
        practice = _practice()
        with create_standalone_session() as session:
            args: dict[str, Any] = {"reason": "checking details", **kwargs}
            with pytest.raises(PracticeHoldError, match=error):
                place_hold(session, practice, by=OPERATOR, audit=_audit(session), **args)
            assert active_hold(session, practice) is None
        assert _audit_actions(practice) == []

    def test_a_deleted_practice_cannot_be_held(self) -> None:
        practice = _practice()
        with create_standalone_session() as session:
            session.get(PracticeRow, practice).deleted_at = _now()  # type: ignore[union-attr]
            session.commit()
        with pytest.raises(PracticeNotFoundError):
            _hold(practice)
        with pytest.raises(PracticeNotFoundError):
            _hold(f"missing-{uuid.uuid4().hex[:6]}")


class TestPublicDoors:
    def test_the_portal_is_off_while_held_and_back_on_release(self) -> None:
        practice = _practice()
        other = _practice()
        with create_standalone_session() as session:
            schema = session.get(PracticeRow, practice).schema_name  # type: ignore[union-attr]

        _hold(practice)
        with create_standalone_session() as session:
            assert not portal_enabled_in(session, practice)
            assert portal_enabled_in(session, other)
        assert not portal_enabled_for_schema(schema)

        _release(practice)
        with create_standalone_session() as session:
            assert portal_enabled_in(session, practice)
        assert portal_enabled_for_schema(schema)

    def test_a_booking_link_is_closed_while_held(self) -> None:
        practice = _practice()
        user_id, slug = str(uuid.uuid4()), f"hold-{uuid.uuid4().hex[:10]}"
        with create_standalone_session() as session:
            session.add(
                PlatformUserRow(
                    id=user_id, email=f"{slug}@example.test", name="Hold", created_at=_now()
                )
            )
            session.flush()
            session.add(
                BookingLinkRow(
                    id=str(uuid.uuid4()),
                    slug=slug,
                    user_id=user_id,
                    practice_id=practice,
                    host_name="Hold",
                    title="Intro",
                    appointment_type_id=str(uuid.uuid4()),
                    is_active=True,
                    created_at=_now(),
                    updated_at=_now(),
                )
            )
            session.commit()

        def _open() -> bool | None:
            with create_standalone_session() as session:
                link = PostgresBookingLinkRepository(session).get_by_slug(slug)
            assert link is not None
            return link.practice_is_active

        assert _open() is True
        _hold(practice)
        assert _open() is False
        _release(practice)
        assert _open() is True

    def test_the_website_is_not_served_while_held(self) -> None:
        practice = _practice()
        host = f"{uuid.uuid4().hex[:10]}.hold.example.test"
        with create_standalone_session() as session:
            session.add(PracticeSiteRow(practice_id=practice, live_version=1, updated_at=_now()))
            session.add(
                PracticeDomainRow(
                    domain=host,
                    practice_id=practice,
                    purpose="site",
                    kind="vanity",
                    status="active",
                    created_at=_now(),
                )
            )
            session.commit()

        def _served() -> bool:
            with create_standalone_session() as session:
                return resolve_site_host(session, host) is not None

        assert _served()
        _hold(practice)
        assert not _served()
        _release(practice)
        assert _served()


def _member(practice_id: str) -> User:
    return User(id=str(uuid.uuid4()), email="m@example.test", name="M", created_at=_now())


@pytest.fixture
def gated() -> Iterator[TestClient]:
    """The real request middleware and hold routes, on a probe app.

    Identity is the one stand-in: the ``x-practice`` header names the
    practice the caller belongs to, where a real request resolves it from its
    verified credential. Everything after that is the real gate on a real
    session.
    """
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(practice_hold_routes.router)

    @app.get("/api/probe")
    def probe() -> dict[str, str]:
        return {"ok": "yes"}

    app.add_middleware(DatabaseSessionMiddleware)
    app.dependency_overrides[get_current_user_no_mfa] = lambda: _member("x")
    app.dependency_overrides[require_admin_hardware_key] = lambda: User(
        id=OPERATOR, email="op@example.test", name="Op", created_at=_now(), is_platform_admin=True
    )

    def _resolve(request: Any) -> tuple[str | None, str]:
        practice = request.headers.get("x-practice")
        if practice is None:
            return None, "unauthenticated"
        request.state.resolved_practice_id = practice
        return "platform", "resolved"

    with (
        patch("app.db.middleware._verify_and_stash_clinician_identity"),
        patch("app.db.middleware._resolve_schema_from_request", _resolve),
        patch("app.db.middleware.set_tenant_schema"),
        patch("app.db.middleware.clear_tenant_schema"),
    ):
        yield TestClient(app)


class TestGate:
    def test_a_held_practice_sees_only_the_notice_until_released(self, gated: TestClient) -> None:
        practice, other = _practice(), _practice()
        ours, theirs = {"x-practice": practice}, {"x-practice": other}

        hold = gated.post(
            f"/api/admin/practices/{practice}/hold",
            json={"reason": "checking details", "message": "Paused for now."},
        )
        assert hold.status_code == 201, hold.text
        assert hold.json()["current_message"] == "Paused for now."

        refused = gated.get("/api/probe", headers=ours)
        assert refused.status_code == 403
        assert refused.json()["error"] == {
            "code": "PRACTICE_ON_HOLD",
            "message": "Paused for now.",
            "details": {},
        }
        assert gated.get("/api/practice/hold", headers=ours).json() == {
            "on_hold": True,
            "message": "Paused for now.",
        }
        assert gated.get("/api/probe", headers=theirs).status_code == 200
        assert gated.get("/api/practice/hold", headers=theirs).json() == {
            "on_hold": False,
            "message": None,
        }
        assert gated.get(f"/api/admin/practices/{practice}/hold").status_code == 200

        released = gated.post(
            f"/api/admin/practices/{practice}/hold/release",
            json={"reason": "all clear"},
            headers=ours,
        )
        assert released.status_code == 200, released.text
        assert gated.get("/api/probe", headers=ours).status_code == 200
        assert gated.get("/api/practice/hold", headers=ours).json()["on_hold"] is False
        assert [a for a, _, _ in _audit_actions(practice)] == [
            "practice_hold_placed",
            "practice_hold_released",
        ]

    def test_operator_routes_answer_404_and_409(self, gated: TestClient) -> None:
        practice = _practice()
        missing = f"missing-{uuid.uuid4().hex[:6]}"
        assert gated.get(f"/api/admin/practices/{practice}/hold").status_code == 404
        assert (
            gated.post(f"/api/admin/practices/{missing}/hold", json={"reason": "r"}).status_code
            == 404
        )
        assert (
            gated.post(
                f"/api/admin/practices/{practice}/hold/release", json={"reason": "r"}
            ).status_code
            == 409
        )
        assert (
            gated.post(f"/api/admin/practices/{practice}/hold", json={"reason": "r"}).status_code
            == 201
        )
        assert (
            gated.post(f"/api/admin/practices/{practice}/hold", json={"reason": "r"}).status_code
            == 409
        )


def _cli() -> Any:
    path = Path(__file__).resolve().parents[2] / "bin" / "practice_hold.py"
    spec = importlib.util.spec_from_file_location("practice_hold_cli", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestCli:
    def test_hold_show_release(self, capsys: pytest.CaptureFixture[str]) -> None:
        cli = _cli()
        practice = _practice()

        assert (
            cli.main(
                [
                    "hold",
                    practice,
                    "--by",
                    "ops@example.test",
                    "--reason",
                    "check",
                    "--message",
                    "Paused.",
                ]
            )
            == 0
        )
        assert cli.main(["show", practice]) == 0
        assert "Members see: Paused." in capsys.readouterr().out
        assert cli.main(["hold", practice, "--by", "ops@example.test", "--reason", "again"]) == 1
        assert "already on hold" in capsys.readouterr().err

        assert cli.main(["release", practice, "--by", "ops@example.test", "--reason", "ok"]) == 0
        assert cli.main(["show", practice]) == 0
        assert "is not on hold" in capsys.readouterr().out
        assert [(a, actor) for a, actor, _ in _audit_actions(practice)] == [
            ("practice_hold_placed", "ops@example.test"),
            ("practice_hold_released", "ops@example.test"),
        ]
