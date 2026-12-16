# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.
"""HTTP tests for the public practice directory.

Mounts the real router on a fresh FastAPI app, with
``create_standalone_session`` patched to a small in-memory stand-in for the two
platform tables involved. What is under test is the real handler logic: the
uniform 404, the idempotent get-or-create, the collision suffix and the
reserved-word refusal.

What these tests are FOR, in order of how much they would hurt to get wrong:

* **Unknown and disabled slugs are the same 404** — status AND body — or the
  directory becomes an oracle for which practices exist.
* **The response never carries an internal identifier.**
* **Idempotency** — a clinician re-asking for their link must not mint a second
  address for the same practice.
* **A name collision resolves to a suffixed slug**, and a reserved word is
  never handed out bare.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, cast
from unittest.mock import patch

import pytest
from app.auth.service import require_active_subscription
from app.db.platform_models import (
    PortalPracticeSlugRow,
    PracticeBookingButtonRow,
    PracticePortalSettingsRow,
    PracticeRow,
)
from app.portal.factory import build_invite_link
from app.portal.practice_routes import _slugify, router
from app.portal.slugs import RESERVED_SLUGS
from app.rate_limit import (
    require_portal_practice_resolve_rate_limit,
    reset_portal_limiters,
)
from app.settings import get_settings
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.models import User
    from fastapi import Request

RESOLVE_URL = "/api/portal/practices/{slug}"
MINT_URL = "/api/portal/practice-slug"

PRACTICE_ID = "practice-1"
# Not a credential: three dotted words in the shape of one.
_STAND_IN_TOKEN = "abc.def.ghi"


class _FakeOrigError(Exception):
    def __init__(self, pgcode: str) -> None:
        super().__init__(pgcode)
        self.pgcode = pgcode


class _FakeResult:
    def __init__(self, row: Any) -> None:
        self._row = row

    def scalar_one_or_none(self) -> Any:
        return self._row


class _FakeNested:
    """Just enough of ``Session.begin_nested()`` for the savepoint pattern: a
    context manager whose body may raise, which the caller catches."""

    def __enter__(self) -> _FakeNested:
        return self

    def __exit__(self, *exc: object) -> Literal[False]:
        return False


class _FakeSession:
    """An in-memory stand-in for the two platform tables these routes touch.

    ``slugs`` is a plain dict keyed by slug — a second ``add`` plus ``flush``
    for an already-present key raises ``IntegrityError`` with a 23505
    ``orig.pgcode``, mirroring the real unique-constraint collision.
    """

    def __init__(
        self,
        practices: dict[str, PracticeRow] | None = None,
        slugs: dict[str, PortalPracticeSlugRow] | None = None,
        portal_settings: dict[str, PracticePortalSettingsRow] | None = None,
    ) -> None:
        self.practices = practices or {}
        self.slugs = slugs or {}
        self.portal_settings = portal_settings or {}
        self._pending: PortalPracticeSlugRow | None = None
        self.committed = 0
        self.closed = False

    def get(self, model: type, key: Any) -> Any:
        if model is PracticeRow:
            return self.practices.get(key)
        if model is PortalPracticeSlugRow:
            return self.slugs.get(key)
        if model is PracticePortalSettingsRow:
            return self.portal_settings.get(key)
        if model is PracticeBookingButtonRow:
            # No practice here has turned its "Book a session" link on.
            return None
        raise AssertionError(f"unexpected model {model!r}")

    def scalar(self, _stmt: Any) -> bool:
        # The practice-hold check (``app.practice_hold.is_held``): no practice
        # here is on hold.
        return False

    def execute(self, stmt: Any) -> _FakeResult:
        # The only statement these routes issue: select(PortalPracticeSlugRow)
        # .where(PortalPracticeSlugRow.practice_id == <bound value>).
        params = stmt.compile().params
        (practice_id,) = params.values()
        row = next((r for r in self.slugs.values() if r.practice_id == practice_id), None)
        return _FakeResult(row)

    def add(self, row: PortalPracticeSlugRow) -> None:
        self._pending = row

    def flush(self) -> None:
        assert self._pending is not None
        if self._pending.slug in self.slugs:
            raise IntegrityError("INSERT", {}, _FakeOrigError("23505"))
        self.slugs[self._pending.slug] = self._pending

    def begin_nested(self) -> _FakeNested:
        return _FakeNested()

    def commit(self) -> None:
        self.committed += 1

    def rollback(self) -> None:
        self._pending = None

    def close(self) -> None:
        self.closed = True


def _practice(practice_id: str = PRACTICE_ID, name: str = "Example Therapy") -> PracticeRow:
    return PracticeRow(
        id=practice_id,
        name=name,
        schema_name=f"practice_{practice_id}",
        owner_email="owner@example.test",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _slug_row(
    slug: str,
    *,
    practice_id: str = PRACTICE_ID,
    display_name: str = "Example Therapy",
) -> PortalPracticeSlugRow:
    return PortalPracticeSlugRow(
        slug=slug,
        practice_id=practice_id,
        display_name=display_name,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _offering(*, enabled: bool = True) -> PracticePortalSettingsRow:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return PracticePortalSettingsRow(
        practice_id=PRACTICE_ID, enabled=enabled, decided_at=now, updated_at=now
    )


@pytest.fixture(autouse=True)
def _clean_rate_limits() -> Iterator[None]:
    reset_portal_limiters()
    yield
    reset_portal_limiters()


@pytest.fixture
def fake_db() -> _FakeSession:
    return _FakeSession(
        practices={PRACTICE_ID: _practice()},
        portal_settings={PRACTICE_ID: _offering()},
    )


@pytest.fixture
def app(mock_user: User) -> FastAPI:
    application = FastAPI()
    application.include_router(router)
    application.dependency_overrides[require_active_subscription] = lambda: mock_user
    return application


@pytest.fixture
def client(app: FastAPI, fake_db: _FakeSession) -> Iterator[TestClient]:
    with (
        patch("app.portal.practice_routes.create_standalone_session", lambda: fake_db),
        patch(
            "app.portal.practice_routes._resolve_practice",
            lambda _user_id, _email: (PRACTICE_ID, f"practice_{PRACTICE_ID}"),
        ),
    ):
        yield TestClient(app)


# ---------------------------------------------------------------------------
# GET /api/portal/practices/{slug} — the public resolve
# ---------------------------------------------------------------------------


def test_resolve_returns_the_slug_the_name_and_the_captcha_key_only(
    client: TestClient, fake_db: _FakeSession
) -> None:
    """Four fields, and none of them is a fact about the practice's identity.

    The slug and the display name are what the shell puts in its header.
    ``captcha_site_key`` is the deployment's, not the practice's — it is
    public by definition, identical for every slug, and it is here because
    the recovery page has to know whether to render a widget before it can
    ask anybody for an email address.

    What must never appear is the practice's internal identity: the id and
    the schema name are how a caller would go looking for the tenant.
    """
    fake_db.slugs["example-therapy"] = _slug_row("example-therapy")

    response = client.get(RESOLVE_URL.format(slug="example-therapy"))

    assert response.status_code == 200
    assert response.json() == {
        "slug": "example-therapy",
        "display_name": "Example Therapy",
        # No CAPTCHA provider is configured in this test's settings, which
        # is the default a bare deployment gets.
        "captcha_site_key": None,
        # Off until the practice turns its "Book a session" link on.
        "booking_url": None,
        # No practice default set, so the portal says sessions.
        "people_term": "clients",
    }
    raw = response.text
    assert PRACTICE_ID not in raw
    assert "schema_name" not in raw
    assert f"practice_{PRACTICE_ID}" not in raw


def test_resolve_carries_the_practice_default_word(
    client: TestClient, fake_db: _FakeSession
) -> None:
    """A practice that says patients gets a portal that says appointments."""
    fake_db.slugs["example-therapy"] = _slug_row("example-therapy")
    fake_db.practices[PRACTICE_ID].people_term = "patients"

    response = client.get(RESOLVE_URL.format(slug="example-therapy"))

    assert response.status_code == 200
    assert response.json()["people_term"] == "patients"


def test_resolve_does_not_say_whether_a_practice_turned_the_portal_off(
    client: TestClient, fake_db: _FakeSession
) -> None:
    """Unknown and disabled answer identically, status AND body. A response
    that distinguished them — an ``enabled`` field, or a different status —
    would be exactly the oracle this 404 exists to withhold."""
    fake_db.slugs["turned-off"] = _slug_row("turned-off")
    fake_db.portal_settings[PRACTICE_ID] = _offering(enabled=False)
    # A practice that was never asked has no settings row, and that is off too.
    fake_db.slugs["never-asked"] = _slug_row("never-asked", practice_id="practice-2")

    unknown = client.get(RESOLVE_URL.format(slug="never-existed"))
    disabled = client.get(RESOLVE_URL.format(slug="turned-off"))
    never_asked = client.get(RESOLVE_URL.format(slug="never-asked"))

    assert unknown.status_code == disabled.status_code == never_asked.status_code == 404
    assert unknown.json() == disabled.json() == never_asked.json()
    assert "enabled" not in disabled.text


def test_resolve_engages_the_per_address_rate_limit() -> None:
    """Called directly: the route-level tests above leave the real dependency
    in place, but proving the window closes needs 31 calls, so the limiter's
    own behaviour is exercised in isolation."""

    class _FakeRequest:
        def __init__(self, ip: str) -> None:
            self.headers: dict[str, str] = {}
            self.client = type("Client", (), {"host": ip})()

    request = cast("Request", _FakeRequest("203.0.113.9"))
    for _ in range(30):
        require_portal_practice_resolve_rate_limit(request)

    with pytest.raises(HTTPException) as exc_info:
        require_portal_practice_resolve_rate_limit(request)
    assert exc_info.value.status_code == 429


# ---------------------------------------------------------------------------
# POST /api/portal/practice-slug — the clinician mint
# ---------------------------------------------------------------------------


def test_mint_refuses_an_unauthenticated_caller(fake_db: _FakeSession) -> None:
    """No auth override — the real dependency runs and refuses."""
    application = FastAPI()
    application.include_router(router)

    with patch("app.portal.practice_routes.create_standalone_session", lambda: fake_db):
        response = TestClient(application).post(MINT_URL)

    assert response.status_code in {401, 403}


def test_mint_is_idempotent(client: TestClient, fake_db: _FakeSession) -> None:
    first = client.post(MINT_URL)
    second = client.post(MINT_URL)

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert len([r for r in fake_db.slugs.values() if r.practice_id == PRACTICE_ID]) == 1


def test_mint_slugifies_the_practice_name(client: TestClient) -> None:
    response = client.post(MINT_URL)

    assert response.status_code == 200
    assert response.json()["slug"] == "example-therapy"


def test_mint_resolves_a_name_collision_with_a_numeric_suffix(
    client: TestClient, fake_db: _FakeSession
) -> None:
    fake_db.slugs["example-therapy"] = _slug_row(
        "example-therapy", practice_id="some-other-practice"
    )

    response = client.post(MINT_URL)

    assert response.status_code == 200
    assert response.json()["slug"] == "example-therapy-2"


def test_mint_never_hands_out_a_reserved_word_bare(fake_db: _FakeSession, mock_user: User) -> None:
    """``redeem`` is the load-bearing one: it is the segment a magic link lands
    on, so a practice that took it would shadow every invitation."""
    fake_db.practices[PRACTICE_ID] = _practice(name="Redeem")
    application = FastAPI()
    application.include_router(router)
    application.dependency_overrides[require_active_subscription] = lambda: mock_user

    with (
        patch("app.portal.practice_routes.create_standalone_session", lambda: fake_db),
        patch(
            "app.portal.practice_routes._resolve_practice",
            lambda _user_id, _email: (PRACTICE_ID, f"practice_{PRACTICE_ID}"),
        ),
    ):
        response = TestClient(application).post(MINT_URL)

    assert response.status_code == 200
    assert response.json()["slug"] != "redeem"
    assert response.json()["slug"] == "redeem-2"


def test_a_practice_named_like_a_web_app_route_gets_a_suffixed_address(
    fake_db: _FakeSession, mock_user: User
) -> None:
    """A practice called "Dashboard" is not handed ``dashboard``: on a portal
    host of its own that path answers 404, not the practice."""
    fake_db.practices[PRACTICE_ID] = _practice(name="Dashboard")
    application = FastAPI()
    application.include_router(router)
    application.dependency_overrides[require_active_subscription] = lambda: mock_user

    with (
        patch("app.portal.practice_routes.create_standalone_session", lambda: fake_db),
        patch(
            "app.portal.practice_routes._resolve_practice",
            lambda _user_id, _email: (PRACTICE_ID, f"practice_{PRACTICE_ID}"),
        ),
    ):
        response = TestClient(application).post(MINT_URL)

    assert response.status_code == 200
    assert response.json()["slug"] == "dashboard-2"


def test_a_minted_address_is_somewhere_a_magic_link_can_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The two halves have to agree, and nothing else makes them.

    A magic link is built as ``/portal/{slug}`` from whatever this directory
    minted, so an address that did not fit that shape would produce links
    nothing serves. Asserted against the real builder rather than a copy of
    its format string.
    """
    monkeypatch.setenv("PORTAL_WEB_BASE_URL", "https://portal.example.test")
    get_settings.cache_clear()
    slug = _slugify("Example Therapy")

    link = build_invite_link(slug=slug, token=_STAND_IN_TOKEN)

    assert link == f"https://portal.example.test/portal/{slug}#invite={_STAND_IN_TOKEN}"
    get_settings.cache_clear()


def test_no_reserved_word_can_become_an_address() -> None:
    """The minter skips them, and this is the list it skips. Kept as its own
    assertion because the shell's routing gives some of these meaning, and a
    practice holding one would shadow it."""
    assert "redeem" in RESERVED_SLUGS
    assert "api" in RESERVED_SLUGS


@pytest.mark.parametrize(
    "route",
    [
        "portal",
        "auth",
        "book",
        "dashboard",
        "fbauth-proxy",
        "launch",
        "login",
        "mfa-enrollment",
        "mfa-step-up",
        "native-auth",
        "onboarding",
    ],
)
def test_no_web_app_route_can_become_an_address(route: str) -> None:
    """Where the portal has a host of its own, a practice is ``/{slug}`` there
    and the web app's own top-level routes answer 404 on it, so a practice
    holding one of those names would have an address that goes nowhere. The
    frontend's routing test checks this set covers its route list too."""
    assert route in RESERVED_SLUGS
