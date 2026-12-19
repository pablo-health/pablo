# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A practice hold against real PostgreSQL.

Placing and releasing (from the routes and from the CLI) with their audit
rows; that only a platform operator with a hardware key reaches the operator
routes; at most one active hold; the request gate on a held practice's members
and nobody else's; and the portal, booking link and website doors closed while
it lasts. The message switch and the gate's refusal shape are unit-tested in
``tests/test_practice_hold.py``.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from app.api_errors import register_exception_handlers
from app.auth.providers import VerifiedIdentity
from app.auth.service import (
    get_current_user,
    get_current_user_no_mfa,
    require_admin_hardware_key,
)
from app.db import create_standalone_session
from app.db.middleware import DatabaseSessionMiddleware
from app.db.platform_models import (
    BookingLinkRow,
    EmailTenantMappingRow,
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
from app.practice_hold_verification import (
    CHECK_FAILED_MESSAGE,
    HoldVerificationField,
    HoldVerificationResult,
    register_hold_verifier,
)
from app.repositories.postgres.booking_link import PostgresBookingLinkRepository
from app.repositories.postgres.platform_audit import PostgresPlatformAuditRepository
from app.repositories.practice_admin import InMemoryPracticeAdminRepository
from app.routes import practice_hold as practice_hold_routes
from app.routes.users import require_practice_admin
from app.services.platform_audit_service import PlatformAuditService
from app.settings import get_settings
from app.sites.hosts import resolve_site_host
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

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
        assert actions[0][2] == {
            "hold_id": row.id,
            "reason": "checking details",
            "self_service": False,
        }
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
            "verification": None,
        }
        assert gated.get("/api/probe", headers=theirs).status_code == 200
        assert gated.get("/api/practice/hold", headers=theirs).json() == {
            "on_hold": False,
            "message": None,
            "verification": None,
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


#: Who asks, by the ``x-caller`` header. Only ``hardware_admin`` is a platform
#: operator who signed in with a hardware key; ``owner`` and ``practice_admin``
#: really are the owner and an admin of the practice they ask about.
_CALLERS = ("clinician", "owner", "practice_admin", "platform_admin_no_hardware_key")
_OPERATOR_ROUTES = (
    ("get", "/api/admin/practices/{p}/hold", None),
    ("post", "/api/admin/practices/{p}/hold", {"reason": "r", "self_service": True}),
    ("post", "/api/admin/practices/{p}/hold/release", {"reason": "r"}),
)


@dataclass
class _OperatorGate:
    client: TestClient
    practice: str
    users: dict[str, User]


@pytest.fixture
def operator_gate() -> Iterator[_OperatorGate]:
    """The hold routes behind their real admin gate, in a production deployment.

    Only the signed-in account is stood in, chosen by ``x-caller``. Practice
    admin grants live in a practice schema this test practice does not have,
    so that one lookup reads an in-memory grant.
    """
    practice = _practice()
    with create_standalone_session() as session:
        owner_email = session.get(PracticeRow, practice).owner_email
    suffix = uuid.uuid4().hex[:8]
    emails = {
        "clinician": f"clinician-{suffix}@example.test",
        "owner": owner_email,
        "practice_admin": f"admin-{suffix}@example.test",
        "platform_admin_no_hardware_key": f"op-{suffix}@example.test",
        "hardware_admin": f"hw-{suffix}@example.test",
    }
    with create_standalone_session() as session:
        for email in emails.values():
            session.add(
                EmailTenantMappingRow(
                    email=email, tenant_id=practice, practice_id=practice, created_at=_now()
                )
            )
        session.commit()
    users = {
        kind: User(
            id=f"{kind}-{suffix}",
            email=email,
            name=kind,
            created_at=_now(),
            is_platform_admin=kind in ("platform_admin_no_hardware_key", "hardware_admin"),
        )
        for kind, email in emails.items()
    }
    grants = InMemoryPracticeAdminRepository()
    grants.grant(users["practice_admin"].id, granted_by=users["owner"].id, granted_at=_now())

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(practice_hold_routes.router)

    @app.get("/api/probe/practice-admin", dependencies=[Depends(require_practice_admin)])
    def practice_admin_probe() -> dict[str, str]:
        return {"ok": "yes"}

    app.add_middleware(DatabaseSessionMiddleware)

    def _caller(request: Request) -> User:
        kind = request.headers["x-caller"]
        if kind == "hardware_admin":
            request.state.verified_identity = VerifiedIdentity(
                provider="test",
                subject_id=kind,
                email=emails[kind],
                email_verified=True,
                mfa_satisfied=True,
                claims={"pablo_passkey": {"hw": True}},
            )
        return users[kind]

    app.dependency_overrides[get_current_user] = _caller
    production = get_settings().model_copy(
        update={"environment": "production", "webauthn_admin_require_hardware_key": True}
    )
    with (
        patch("app.auth.service.get_settings", return_value=production),
        patch("app.repositories.get_practice_admin_repository", return_value=grants),
        patch("app.db.middleware._verify_and_stash_clinician_identity"),
        patch("app.db.middleware._resolve_schema_from_request", return_value=(None, "test")),
        patch("app.db.middleware.set_tenant_schema"),
        patch("app.db.middleware.clear_tenant_schema"),
    ):
        yield _OperatorGate(TestClient(app), practice, users)


def _hold_record(practice_id: str) -> list[tuple[Any, ...]]:
    """Every hold row and audit row the practice has."""
    with create_standalone_session() as session:
        holds = session.execute(
            select(PracticeHoldRow.id, PracticeHoldRow.released_at).where(
                PracticeHoldRow.practice_id == practice_id
            )
        ).all()
    return [tuple(h) for h in holds] + [tuple(a[:2]) for a in _audit_actions(practice_id)]


def _call(gate: _OperatorGate, route: tuple[str, str, Any], caller: str) -> Any:
    method, path, body = route
    return gate.client.request(
        method.upper(), path.format(p=gate.practice), json=body, headers={"x-caller": caller}
    )


class TestOnlyAnOperatorHolds:
    @pytest.mark.parametrize("held", [False, True], ids=["free", "held"])
    @pytest.mark.parametrize("route", _OPERATOR_ROUTES, ids=["read", "place", "release"])
    @pytest.mark.parametrize("caller", _CALLERS)
    def test_anyone_else_is_refused_and_nothing_is_written(
        self, operator_gate: _OperatorGate, caller: str, route: tuple[str, str, Any], held: bool
    ) -> None:
        if held:
            _hold(operator_gate.practice)
        before = _hold_record(operator_gate.practice)

        refused = _call(operator_gate, route, caller)

        assert refused.status_code == 403, refused.text
        assert _hold_record(operator_gate.practice) == before

    def test_the_callers_are_who_they_say(self, operator_gate: _OperatorGate) -> None:
        """The owner and admin pass the practice's own admin gate; the clinician does not."""
        statuses = {
            caller: operator_gate.client.get(
                "/api/probe/practice-admin", headers={"x-caller": caller}
            ).status_code
            for caller in ("clinician", "owner", "practice_admin")
        }
        assert statuses == {"clinician": 403, "owner": 200, "practice_admin": 200}

    def test_an_operator_with_a_hardware_key_may(self, operator_gate: _OperatorGate) -> None:
        operator = operator_gate.users["hardware_admin"]
        place, release, read = (
            _call(operator_gate, _OPERATOR_ROUTES[1], "hardware_admin"),
            _call(operator_gate, _OPERATOR_ROUTES[2], "hardware_admin"),
            _call(operator_gate, _OPERATOR_ROUTES[0], "hardware_admin"),
        )
        assert (place.status_code, release.status_code, read.status_code) == (201, 200, 404)
        assert [(a, actor) for a, actor, _ in _audit_actions(operator_gate.practice)] == [
            ("practice_hold_placed", operator.id),
            ("practice_hold_released", operator.id),
        ]


GOOD_ID = "1234567893"


@dataclass
class _Verifier:
    """Says yes to GOOD_ID in NY; raises on "boom". Records what it was asked."""

    name = "registry-check"
    fields = (
        HoldVerificationField(name="number", label="registry number"),
        HoldVerificationField(name="state", label="state", options=("NY", "NJ")),
    )
    calls: list[tuple[str, str, dict[str, str]]] = field(default_factory=list)
    #: Runs while the check is out, as an operator acting meanwhile would.
    meanwhile: Callable[[str], None] | None = None

    def verify(
        self, practice_id: str, user_id: str, values: Mapping[str, str]
    ) -> HoldVerificationResult:
        self.calls.append((practice_id, user_id, dict(values)))
        if self.meanwhile is not None:
            self.meanwhile(practice_id)
        if values["number"] == "boom":
            raise RuntimeError("registry down")
        if (values["number"], values["state"]) == (GOOD_ID, "NY"):
            return HoldVerificationResult(released=True, message="Thanks.", reason="matched")
        return HoldVerificationResult(released=False, message="That number did not match.")


@pytest.fixture
def verifier() -> Iterator[_Verifier]:
    fake = _Verifier()
    register_hold_verifier(fake)
    yield fake
    register_hold_verifier(None)


def _form(number: str, state: str = "NY") -> dict[str, Any]:
    return {"values": {"number": number, "state": state}}


def _held_self_service(gated: TestClient, *, self_service: bool = True) -> dict[str, str]:
    practice = _practice()
    placed = gated.post(
        f"/api/admin/practices/{practice}/hold",
        json={"reason": "checking details", "self_service": self_service},
    )
    assert placed.status_code == 201, placed.text
    assert placed.json()["self_service"] is self_service
    return {"x-practice": practice}


class TestSelfService:
    def test_the_notice_carries_the_form(self, gated: TestClient, verifier: _Verifier) -> None:
        ours = _held_self_service(gated)
        assert gated.get("/api/practice/hold", headers=ours).json()["verification"] == [
            {"name": "number", "label": "registry number", "options": None, "max_length": 200},
            {"name": "state", "label": "state", "options": ["NY", "NJ"], "max_length": 200},
        ]
        assert verifier.calls == []

    def test_a_yes_releases_at_once_audited_with_the_verifier(
        self, gated: TestClient, verifier: _Verifier
    ) -> None:
        ours = _held_self_service(gated)
        answer = gated.post("/api/practice/hold/verify", json=_form(f" {GOOD_ID} "), headers=ours)
        assert answer.status_code == 200, answer.text
        assert answer.json() == {"released": True, "message": "Thanks."}
        practice = ours["x-practice"]
        assert verifier.calls[0][0] == practice
        assert verifier.calls[0][2] == {"number": GOOD_ID, "state": "NY"}
        assert gated.get("/api/probe", headers=ours).status_code == 200
        released = _audit_actions(practice)[-1]
        assert released[0] == "practice_hold_released"
        assert released[1] == verifier.calls[0][1]
        assert released[2]["verifier"] == "registry-check"
        assert released[2]["reason"] == "matched"
        with create_standalone_session() as session:
            row = session.execute(
                select(PracticeHoldRow).where(PracticeHoldRow.practice_id == practice)
            ).scalar_one()
        assert (row.released_by, row.release_reason) == (verifier.calls[0][1], "matched")

    def test_a_yes_does_not_lift_a_hold_placed_during_the_check(
        self, gated: TestClient, verifier: _Verifier
    ) -> None:
        def swap(practice_id: str) -> None:
            _release(practice_id)
            _hold(practice_id, message="Operator hold, not self-service")

        verifier.meanwhile = swap
        ours = _held_self_service(gated)
        answer = gated.post("/api/practice/hold/verify", json=_form(GOOD_ID), headers=ours)
        assert answer.status_code == 200, answer.text
        assert answer.json() == {"released": False, "message": "Operator hold, not self-service"}
        assert gated.get("/api/probe", headers=ours).status_code == 403
        assert [a[1] for a in _audit_actions(ours["x-practice"])][-2:] == [OPERATOR, OPERATOR]

    def test_a_yes_after_an_operator_released_it_reports_released(
        self, gated: TestClient, verifier: _Verifier
    ) -> None:
        verifier.meanwhile = _release
        ours = _held_self_service(gated)
        answer = gated.post("/api/practice/hold/verify", json=_form(GOOD_ID), headers=ours)
        assert answer.json() == {"released": True, "message": "Thanks."}
        assert gated.get("/api/probe", headers=ours).status_code == 200
        assert _audit_actions(ours["x-practice"])[-1][1] == OPERATOR

    def test_a_no_leaves_it_held_with_the_verifiers_message(
        self, gated: TestClient, verifier: _Verifier
    ) -> None:
        ours = _held_self_service(gated)
        answer = gated.post("/api/practice/hold/verify", json=_form("0000000000"), headers=ours)
        assert answer.json() == {"released": False, "message": "That number did not match."}
        assert gated.get("/api/probe", headers=ours).status_code == 403
        assert len(verifier.calls) == 1

    def test_a_failed_check_leaves_it_held(self, gated: TestClient, verifier: _Verifier) -> None:
        ours = _held_self_service(gated)
        answer = gated.post("/api/practice/hold/verify", json=_form("boom"), headers=ours)
        assert answer.json() == {"released": False, "message": CHECK_FAILED_MESSAGE}
        assert gated.get("/api/probe", headers=ours).status_code == 403
        assert len(verifier.calls) == 1

    @pytest.mark.parametrize(
        "values",
        [
            {"number": GOOD_ID},
            {"number": GOOD_ID, "state": "NY", "extra": "x"},
            {"number": "  ", "state": "NY"},
            {"number": "9" * 201, "state": "NY"},
            {"number": GOOD_ID, "state": "CA"},
        ],
    )
    def test_a_submission_off_the_form_is_refused_before_the_verifier(
        self, gated: TestClient, verifier: _Verifier, values: dict[str, str]
    ) -> None:
        ours = _held_self_service(gated)
        answer = gated.post("/api/practice/hold/verify", json={"values": values}, headers=ours)
        assert answer.status_code == 400, answer.text
        assert verifier.calls == []

    def test_a_hold_without_self_service_has_no_form(
        self, gated: TestClient, verifier: _Verifier
    ) -> None:
        ours = _held_self_service(gated, self_service=False)
        assert gated.get("/api/practice/hold", headers=ours).json()["verification"] is None
        answer = gated.post("/api/practice/hold/verify", json=_form(GOOD_ID), headers=ours)
        assert answer.status_code == 400
        assert verifier.calls == []
        assert gated.get("/api/probe", headers=ours).status_code == 403

    def test_without_a_registered_verifier_there_is_no_form(self, gated: TestClient) -> None:
        ours = _held_self_service(gated)
        assert gated.get("/api/practice/hold", headers=ours).json()["verification"] is None
        answer = gated.post("/api/practice/hold/verify", json=_form(GOOD_ID), headers=ours)
        assert answer.status_code == 400
        assert gated.get("/api/probe", headers=ours).status_code == 403

    def test_a_practice_not_on_hold_gets_409(self, gated: TestClient, verifier: _Verifier) -> None:
        ours = {"x-practice": _practice()}
        assert (
            gated.post("/api/practice/hold/verify", json=_form(GOOD_ID), headers=ours).status_code
            == 409
        )
        assert verifier.calls == []

    def test_tries_are_limited_per_practice(self, gated: TestClient, verifier: _Verifier) -> None:
        ours = _held_self_service(gated)
        for _ in range(5):
            assert (
                gated.post("/api/practice/hold/verify", json=_form("0"), headers=ours).json()[
                    "released"
                ]
                is False
            )
        sixth = gated.post("/api/practice/hold/verify", json=_form(GOOD_ID), headers=ours)
        assert sixth.status_code == 429
        assert len(verifier.calls) == 5
        assert gated.get("/api/probe", headers=ours).status_code == 403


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

    def test_hold_with_self_service(self) -> None:
        cli = _cli()
        practice, plain = _practice(), _practice()
        by = ["--by", "ops@example.test", "--reason", "check"]
        assert cli.main(["hold", practice, *by, "--self-service"]) == 0
        assert cli.main(["hold", plain, *by]) == 0
        with create_standalone_session() as session:
            held, plain_hold = active_hold(session, practice), active_hold(session, plain)
        assert held is not None
        assert held.self_service is True
        assert plain_hold is not None
        assert plain_hold.self_service is False
