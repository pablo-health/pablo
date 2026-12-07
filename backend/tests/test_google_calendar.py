# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Tests for Google Calendar sync: token encryption, OAuth, appointment mapping, reminders."""

from __future__ import annotations

import base64
import importlib
import json
import logging
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, Mock, patch

if TYPE_CHECKING:
    from collections.abc import Generator

import httpx
import pytest
from app.calendar_providers import pkce_store
from app.calendar_providers.capabilities import CalendarCapability, CalendarWriteTarget
from app.calendar_providers.oauth_state import (
    OAuthStateError,
    mint_state,
    state_nonce,
    verify_state,
)
from app.calendar_providers.pkce_store import PkceStoreUnavailableError
from app.calendar_providers.provider import ConsentSurface
from app.repositories.google_calendar_token import GoogleCalendarTokenDoc
from app.scheduling_engine.models.appointment import Appointment
from app.services.google_calendar_service import (
    APP_CALENDAR_MARKER,
    CalendarGoneError,
    CalendarScopeNotGrantedError,
    GoogleCalendarService,
    ReadErrorKind,
    _build_flow,
    google_consent_surface,
    read_error_kind,
)
from app.services.reminder_service import ReminderService
from app.services.token_encryption import (
    TokenEncryptionError,
    decrypt_tokens,
    derive_subkey,
    encrypt_tokens,
    generate_encryption_key,
)
from app.settings import get_settings
from google.auth.exceptions import RefreshError

from tests.calendar_oauth_fakes import TEST_VERIFIER, FakePkceRedis, authorized_state

# Fixtures


@pytest.fixture(autouse=True)
def _set_encryption_key(monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    """Provide a valid AES-256 encryption key for all tests."""
    key = base64.b64encode(os.urandom(32)).decode()
    monkeypatch.setenv("GOOGLE_CALENDAR_ENCRYPTION_KEY", key)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def token_repo() -> MagicMock:
    repo = MagicMock()
    repo.get_app_calendar_id.return_value = None  # Pablo has made no calendar yet
    return repo


@pytest.fixture
def appointment_repo() -> MagicMock:
    return MagicMock()


@pytest.fixture
def calendar_service(
    token_repo: MagicMock,
    appointment_repo: MagicMock,
) -> GoogleCalendarService:
    return GoogleCalendarService(
        token_repo=token_repo,
        appointment_repo=appointment_repo,
        client_id="test-client-id",
        client_secret="test-client-secret",  # noqa: S106
    )


@pytest.fixture
def sample_appointment() -> Appointment:
    now = datetime.now(UTC)
    return Appointment(
        id="appt-001",
        user_id="user-001",
        patient_id="patient-001",
        title="Session with Patient",
        start_at=now,
        end_at=now + timedelta(hours=1),
        duration_minutes=60,
        status="confirmed",
        session_type="individual",
        created_at=now,
    )


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _state_for(user_id: str) -> str:
    """A state value as get_auth_url would have left behind for this user."""
    return authorized_state(user_id)


def _oauth_credentials() -> MagicMock:
    """Stand-in for the credentials a completed OAuth flow hands back."""
    credentials = MagicMock()
    credentials.token = "ya29.access"
    credentials.refresh_token = "1//refresh"
    credentials.token_uri = "https://oauth2.googleapis.com/token"
    credentials.client_id = "test-client-id"
    credentials.client_secret = "test-client-secret"
    return credentials


class TestGoogleClientDependencies:
    """The Google libraries are imported lazily, inside the functions that use
    them, so an install missing one boots fine and fails much later — at the
    moment a therapist finishes consenting. Every other test in this file
    patches those functions out, so without this nothing imports the real
    modules and a missing dependency reaches production unnoticed. That is
    exactly how google-api-python-client went undeclared.
    """

    def test_the_oauth_flow_library_is_installed(self) -> None:
        importlib.import_module("google_auth_oauthlib.flow")

    def test_the_calendar_api_client_is_installed(self) -> None:
        importlib.import_module("googleapiclient.discovery")


# Token Encryption Tests


class TestTokenEncryption:
    """AES-256-GCM encryption round-trip and edge cases."""

    def test_encrypt_decrypt_round_trip(self) -> None:
        original = {
            "token": "ya29.access-token",
            "refresh_token": "1//refresh-token",
            "token_uri": "https://oauth2.googleapis.com/token",
            "client_id": "client-id",
            "client_secret": "client-secret",
        }
        encrypted = encrypt_tokens(original)
        decrypted = decrypt_tokens(encrypted)
        assert decrypted == original

    def test_encrypted_data_is_base64(self) -> None:
        encrypted = encrypt_tokens({"token": "test"})
        decoded = base64.b64decode(encrypted)
        assert len(decoded) > 12  # nonce (12) + ciphertext + tag (16)

    def test_different_nonces_produce_different_ciphertext(self) -> None:
        data = {"token": "same-token"}
        enc1 = encrypt_tokens(data)
        enc2 = encrypt_tokens(data)
        assert enc1 != enc2
        assert decrypt_tokens(enc1) == decrypt_tokens(enc2)

    def test_missing_key_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GOOGLE_CALENDAR_ENCRYPTION_KEY", "")
        get_settings.cache_clear()
        try:
            with pytest.raises(TokenEncryptionError, match="not set"):
                encrypt_tokens({"token": "test"})
        finally:
            get_settings.cache_clear()

    def test_invalid_key_length_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        short_key = base64.b64encode(b"too-short").decode()
        monkeypatch.setenv("GOOGLE_CALENDAR_ENCRYPTION_KEY", short_key)
        get_settings.cache_clear()
        try:
            with pytest.raises(TokenEncryptionError, match="must be 32 bytes"):
                encrypt_tokens({"token": "test"})
        finally:
            get_settings.cache_clear()

    def test_tampered_ciphertext_raises(self) -> None:
        encrypted = encrypt_tokens({"token": "secret"})
        raw = bytearray(base64.b64decode(encrypted))
        raw[-1] ^= 0xFF
        tampered = base64.b64encode(bytes(raw)).decode()
        with pytest.raises(TokenEncryptionError, match="decryption failed"):
            decrypt_tokens(tampered)

    def test_generate_encryption_key(self) -> None:
        key_b64 = generate_encryption_key()
        key_bytes = base64.b64decode(key_b64)
        assert len(key_bytes) == 32


# OAuth URL Generation Tests


class TestPkceVerifier:
    """The verifier has to outlive the request that generated it.

    google_auth_oauthlib mints it inside authorization_url() and keeps it on
    the Flow, which is gone by the time the exchange builds its own. Without
    somewhere to put it, Google rejects every code with "Missing code
    verifier" — which is what shipped until this was added.
    """

    @patch("app.services.google_calendar_service._build_flow")
    def test_authorization_keeps_the_verifier_for_the_exchange(
        self,
        mock_build_flow: Mock,
        calendar_service: GoogleCalendarService,
        fake_pkce_redis: FakePkceRedis,
    ) -> None:
        mock_flow = MagicMock()
        mock_flow.authorization_url.return_value = (
            "https://accounts.google.com/o/oauth2/auth",
            "s",
        )
        mock_flow.code_verifier = "verifier-from-google-lib"
        mock_build_flow.return_value = mock_flow

        calendar_service.get_auth_url("user-001", "http://localhost:3000/callback")

        state = mock_flow.authorization_url.call_args.kwargs["state"]
        assert (
            fake_pkce_redis.values[f"gcal:pkce:{state_nonce(state)}"] == "verifier-from-google-lib"
        )
        # The verifier must not be reachable from the state itself, which is
        # signed but not encrypted and travels in a URL.
        assert "verifier-from-google-lib" not in state

    @patch("app.services.google_calendar_service._build_calendar_service")
    @patch("app.services.google_calendar_service._build_flow")
    def test_exchange_presents_the_verifier_it_was_given(
        self,
        mock_build_flow: Mock,
        mock_build_svc: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        mock_flow = MagicMock()
        mock_flow.credentials = _oauth_credentials()
        mock_build_flow.return_value = mock_flow
        mock_build_svc.return_value.calendars().get().execute.return_value = {"id": "cal@x"}
        token_repo.get_by_user_id.return_value = None

        calendar_service.handle_callback(
            "user-001", "auth-code", "http://x/cb", state=_state_for("user-001")
        )

        assert mock_flow.code_verifier == TEST_VERIFIER
        mock_flow.fetch_token.assert_called_once_with(code="auth-code")

    @patch("app.services.google_calendar_service._build_calendar_service")
    @patch("app.services.google_calendar_service._build_flow")
    def test_a_state_cannot_be_spent_twice(
        self,
        mock_build_flow: Mock,
        mock_build_svc: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        mock_flow = MagicMock()
        mock_flow.credentials = _oauth_credentials()
        mock_build_flow.return_value = mock_flow
        mock_build_svc.return_value.calendars().get().execute.return_value = {"id": "cal@x"}
        token_repo.get_by_user_id.return_value = None
        state = _state_for("user-001")

        calendar_service.handle_callback("user-001", "auth-code", "http://x/cb", state=state)

        # verify_state alone cannot catch this: it is stateless, so the same
        # value stays valid for its whole 600s window. Taking the verifier is
        # what makes the round trip single-use.
        with pytest.raises(PkceStoreUnavailableError):
            calendar_service.handle_callback("user-001", "auth-code", "http://x/cb", state=state)

    @patch("app.services.google_calendar_service._build_flow")
    def test_a_lost_verifier_stops_the_exchange_rather_than_dropping_pkce(
        self,
        mock_build_flow: Mock,
        calendar_service: GoogleCalendarService,
    ) -> None:
        # An expired round trip, or a store that lost the value. Continuing
        # without a verifier would be a silent downgrade, so it must not.
        state = mint_state(derive_subkey("google-calendar-oauth-state"), "user-001")

        with pytest.raises(PkceStoreUnavailableError):
            calendar_service.handle_callback("user-001", "auth-code", "http://x/cb", state=state)

        mock_build_flow.return_value.fetch_token.assert_not_called()

    def test_without_redis_the_verifier_is_kept_in_memory_and_read_once(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(pkce_store, "get_redis_client", lambda: None)

        pkce_store.remember_verifier("nonce-mem", "verifier-mem")

        assert pkce_store.take_verifier("nonce-mem") == "verifier-mem"
        # Read once: a replayed state finds nothing, and the flow stops.
        with pytest.raises(PkceStoreUnavailableError):
            pkce_store.take_verifier("nonce-mem")

    def test_an_in_memory_verifier_expires_with_its_state(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(pkce_store, "get_redis_client", lambda: None)
        clock = [1000.0]
        monkeypatch.setattr(pkce_store.time, "monotonic", lambda: clock[0])
        pkce_store.remember_verifier("nonce-old", "verifier-old")

        clock[0] += pkce_store.TTL_SECONDS + 1

        with pytest.raises(PkceStoreUnavailableError):
            pkce_store.take_verifier("nonce-old")

    def test_outside_development_no_redis_is_a_503(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(pkce_store, "get_redis_client", lambda: None)
        monkeypatch.setenv("ENVIRONMENT", "production")
        get_settings.cache_clear()
        try:
            with pytest.raises(pkce_store.PkceStoreDownError) as raised:
                pkce_store.remember_verifier("nonce", "verifier")
        finally:
            get_settings.cache_clear()
        assert raised.value.status_code == 503

    def test_a_redis_that_is_down_is_a_503_not_a_flow_without_pkce(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class _Down:
            def setex(self, *_args: object) -> None:
                raise ConnectionError

            def getdel(self, *_args: object) -> None:
                raise ConnectionError

        monkeypatch.setattr(pkce_store, "get_redis_client", _Down)

        with pytest.raises(pkce_store.PkceStoreDownError) as raised:
            pkce_store.remember_verifier("nonce", "verifier")
        assert raised.value.status_code == 503
        with pytest.raises(pkce_store.PkceStoreDownError):
            pkce_store.take_verifier("nonce")


class TestOAuthFlow:
    """Google OAuth authorization URL and callback."""

    @patch("app.services.google_calendar_service._build_flow")
    def test_get_auth_url(
        self,
        mock_build_flow: Mock,
        calendar_service: GoogleCalendarService,
    ) -> None:
        mock_flow = MagicMock()
        mock_flow.authorization_url.return_value = (
            "https://accounts.google.com/o/oauth2/auth?client_id=test",
            "state",
        )
        mock_build_flow.return_value = mock_flow

        url = calendar_service.get_auth_url("user-001", "http://localhost:3000/callback")

        assert url.startswith("https://accounts.google.com/")
        kwargs = mock_flow.authorization_url.call_args.kwargs
        assert kwargs["access_type"] == "offline"
        assert kwargs["prompt"] == "consent"
        # The state binds the request to this user and is not the user id
        # itself, which anyone could have guessed.
        assert kwargs["state"] != "user-001"
        verify_state(derive_subkey("google-calendar-oauth-state"), kwargs["state"], "user-001")

    @patch("app.services.google_calendar_service._build_flow")
    def test_each_authorization_gets_its_own_state(
        self,
        mock_build_flow: Mock,
        calendar_service: GoogleCalendarService,
    ) -> None:
        mock_build_flow.return_value.authorization_url.return_value = ("https://url", "state")

        calendar_service.get_auth_url("user-001", "http://localhost/callback")
        calendar_service.get_auth_url("user-001", "http://localhost/callback")

        calls = mock_build_flow.return_value.authorization_url.call_args_list
        first, second = (call.kwargs["state"] for call in calls)
        assert first != second

    @patch("app.services.google_calendar_service._build_calendar_service")
    @patch("app.services.google_calendar_service._build_flow")
    def test_handle_callback_stores_encrypted_tokens(
        self,
        mock_build_flow: Mock,
        mock_build_svc: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        mock_flow = MagicMock()
        mock_creds = MagicMock()
        mock_creds.token = "ya29.access"
        mock_creds.refresh_token = "1//refresh"
        mock_creds.token_uri = "https://oauth2.googleapis.com/token"
        mock_creds.client_id = "test-client-id"
        mock_creds.client_secret = "test-client-secret"
        mock_flow.credentials = mock_creds
        mock_build_flow.return_value = mock_flow

        mock_service = MagicMock()
        # A main-calendar grant is calendar.events alone: Google refuses
        # calendar metadata with a 403, and answers an events list, whose
        # summary names the calendar. This was every main-calendar connect
        # failing in production.
        mock_service.calendars().get().execute.side_effect = AssertionError(
            "calendars.get needs a read scope a main-calendar connection does not hold"
        )
        mock_service.events().list().execute.return_value = {"summary": "primary@gmail.com"}
        mock_build_svc.return_value = mock_service

        calendar_service.handle_callback(
            "user-001",
            "auth-code",
            "http://localhost/callback",
            state=_state_for("user-001"),
            write_target=CalendarWriteTarget.PRIMARY,
        )

        token_repo.save.assert_called_once()
        saved_doc = token_repo.save.call_args[0][0]
        assert saved_doc.user_id == "user-001"
        assert saved_doc.calendar_id == "primary@gmail.com"
        assert saved_doc.write_target == "primary"
        assert saved_doc.encrypted_tokens != ""
        decrypted = decrypt_tokens(saved_doc.encrypted_tokens)
        assert decrypted["token"] == "ya29.access"
        assert decrypted["refresh_token"] == "1//refresh"

    @patch("app.services.google_calendar_service._build_calendar_service")
    @patch("app.services.google_calendar_service._build_flow")
    def test_handle_callback_creates_the_pablo_owned_calendar(
        self,
        mock_build_flow: Mock,
        mock_build_svc: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        """The default choice binds the connection to a calendar Pablo makes."""
        mock_build_flow.return_value.credentials = _oauth_credentials()
        token_repo.get.return_value = None  # nothing connected yet

        mock_service = MagicMock()
        mock_service.calendars().insert().execute.return_value = {
            "id": "pablo-made@group.calendar.google.com"
        }
        mock_build_svc.return_value = mock_service

        calendar_service.handle_callback(
            "user-001",
            "auth-code",
            "http://localhost/callback",
            state=_state_for("user-001"),
        )

        saved_doc = token_repo.save.call_args[0][0]
        assert saved_doc.calendar_id == "pablo-made@group.calendar.google.com"
        assert saved_doc.write_target == "app_calendar"
        mock_service.calendars().get.assert_not_called()
        # `calendar.app.created` does not authorize calendarList.list — asking
        # is a 403 that no connect can recover from (PABLO-704i).
        mock_service.calendarList.assert_not_called()
        token_repo.remember_app_calendar_id.assert_called_once_with(
            "user-001", "pablo-made@group.calendar.google.com"
        )
        # Marked on Google as Pablo's, and recorded as made and marked here.
        body = mock_service.calendars().insert.call_args.kwargs["body"]
        assert body["description"] == APP_CALENDAR_MARKER
        token_repo.record_created_calendar.assert_called_once_with(
            "user-001", "pablo-made@group.calendar.google.com", marked=True
        )

    @patch("app.services.google_calendar_service._build_calendar_service")
    @patch("app.services.google_calendar_service._build_flow")
    def test_reconnecting_marks_a_calendar_made_before_the_marker(
        self,
        mock_build_flow: Mock,
        mock_build_svc: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        """The marker is added once, after anything already in the description."""
        mock_build_flow.return_value.credentials = _oauth_credentials()
        token_repo.get_app_calendar_id.return_value = "already-made@group.calendar.google.com"
        token_repo.created_calendars.return_value = {}
        mock_service = MagicMock()
        mock_service.calendars().get().execute.return_value = {"description": "My note"}
        mock_build_svc.return_value = mock_service

        calendar_service.handle_callback(
            "user-001",
            "auth-code",
            "http://localhost/callback",
            state=_state_for("user-001"),
        )

        patched = mock_service.calendars().patch.call_args.kwargs
        assert patched["calendarId"] == "already-made@group.calendar.google.com"
        assert patched["body"] == {"description": f"My note\n\n{APP_CALENDAR_MARKER}"}
        token_repo.record_created_calendar.assert_called_with(
            "user-001", "already-made@group.calendar.google.com", marked=True
        )

    @patch("app.services.google_calendar_service._build_calendar_service")
    @patch("app.services.google_calendar_service._build_flow")
    def test_reconnecting_reuses_the_calendar_pablo_already_made(
        self,
        mock_build_flow: Mock,
        mock_build_svc: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        """A second connect must not leave a second calendar on the account.

        The identity comes from our own token record. Google is never asked,
        because the only scope this grant carries cannot answer.
        """
        mock_build_flow.return_value.credentials = _oauth_credentials()
        token_repo.get_app_calendar_id.return_value = "already-made@group.calendar.google.com"

        mock_service = MagicMock()
        mock_build_svc.return_value = mock_service

        calendar_service.handle_callback(
            "user-001",
            "auth-code",
            "http://localhost/callback",
            state=_state_for("user-001"),
        )

        saved_doc = token_repo.save.call_args[0][0]
        assert saved_doc.calendar_id == "already-made@group.calendar.google.com"
        mock_service.calendars().insert.assert_not_called()
        mock_service.calendarList.assert_not_called()
        token_repo.remember_app_calendar_id.assert_not_called()

    @patch("app.services.google_calendar_service._build_calendar_service")
    @patch("app.services.google_calendar_service._build_flow")
    def test_reconnecting_after_a_disconnect_reuses_the_calendar(
        self,
        mock_build_flow: Mock,
        mock_build_svc: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        """Disconnect drops the connection but not the calendar Pablo made.

        With nothing connected there is no token record to read the id from,
        which is how each disconnect-and-reconnect used to leave one more
        "Pablo Sessions" calendar on the account.
        """
        mock_build_flow.return_value.credentials = _oauth_credentials()
        token_repo.get.return_value = None  # disconnected
        token_repo.get_app_calendar_id.return_value = "already-made@group.calendar.google.com"

        mock_service = MagicMock()
        mock_build_svc.return_value = mock_service

        calendar_service.handle_callback(
            "user-001",
            "auth-code",
            "http://localhost/callback",
            state=_state_for("user-001"),
        )

        saved_doc = token_repo.save.call_args[0][0]
        assert saved_doc.calendar_id == "already-made@group.calendar.google.com"
        mock_service.calendars().get.assert_called_with(
            calendarId="already-made@group.calendar.google.com"
        )
        mock_service.calendars().insert.assert_not_called()

    @patch("app.services.google_calendar_service._build_calendar_service")
    @patch("app.services.google_calendar_service._build_flow")
    def test_switching_to_the_main_calendar_keeps_the_app_calendar_for_later(
        self,
        mock_build_flow: Mock,
        mock_build_svc: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        """A main-calendar connect overwrites the token row, so the app id goes first.

        This is a connection from before calendars were recorded: its app
        calendar is known only from the token row the new connect replaces.
        """
        mock_build_flow.return_value.credentials = _oauth_credentials()
        token_repo.get.return_value = GoogleCalendarTokenDoc(
            user_id="user-001",
            encrypted_tokens="",
            write_target="app_calendar",
            calendar_id="already-made@group.calendar.google.com",
        )

        mock_service = MagicMock()
        mock_service.events().list().execute.return_value = {"summary": "therapist@gmail.com"}
        mock_build_svc.return_value = mock_service

        calendar_service.handle_callback(
            "user-001",
            "auth-code",
            "http://localhost/callback",
            state=_state_for("user-001"),
            write_target=CalendarWriteTarget.PRIMARY,
        )

        saved_doc = token_repo.save.call_args[0][0]
        assert saved_doc.calendar_id == "therapist@gmail.com"
        token_repo.remember_app_calendar_id.assert_called_once_with(
            "user-001", "already-made@group.calendar.google.com"
        )
        mock_service.calendars().insert.assert_not_called()

    @patch("app.services.google_calendar_service._build_calendar_service")
    @patch("app.services.google_calendar_service._build_flow")
    def test_switching_back_to_the_app_calendar_reuses_the_original(
        self,
        mock_build_flow: Mock,
        mock_build_svc: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        """The main calendar's id sits in ``calendar_id``; the app's is still known."""
        mock_build_flow.return_value.credentials = _oauth_credentials()
        token_repo.get.return_value = GoogleCalendarTokenDoc(
            user_id="user-001",
            encrypted_tokens="",
            write_target="primary",
            calendar_id="therapist@gmail.com",
        )
        token_repo.get_app_calendar_id.return_value = "already-made@group.calendar.google.com"

        mock_service = MagicMock()
        mock_build_svc.return_value = mock_service

        calendar_service.handle_callback(
            "user-001",
            "auth-code",
            "http://localhost/callback",
            state=_state_for("user-001"),
        )

        saved_doc = token_repo.save.call_args[0][0]
        assert saved_doc.calendar_id == "already-made@group.calendar.google.com"
        assert saved_doc.write_target == "app_calendar"
        mock_service.calendars().insert.assert_not_called()

    @patch("app.services.google_calendar_service._build_calendar_service")
    @patch("app.services.google_calendar_service._build_flow")
    def test_a_calendar_the_therapist_named_pablo_sessions_is_never_adopted(
        self,
        mock_build_flow: Mock,
        mock_build_svc: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        """Only an id Pablo created is reused — never a calendar found by its name."""
        mock_build_flow.return_value.credentials = _oauth_credentials()
        token_repo.get.return_value = None

        mock_service = MagicMock()
        mock_service.calendarList().list().execute.return_value = {
            "items": [{"id": "theirs@group.calendar.google.com", "summary": "Pablo Sessions"}]
        }
        mock_service.calendars().insert().execute.return_value = {
            "id": "pablo-made@group.calendar.google.com"
        }
        mock_build_svc.return_value = mock_service

        calendar_service.handle_callback(
            "user-001",
            "auth-code",
            "http://localhost/callback",
            state=_state_for("user-001"),
        )

        saved_doc = token_repo.save.call_args[0][0]
        assert saved_doc.calendar_id == "pablo-made@group.calendar.google.com"
        token_repo.remember_app_calendar_id.assert_called_once_with(
            "user-001", "pablo-made@group.calendar.google.com"
        )

    @patch("app.services.google_calendar_service._build_calendar_service")
    @patch("app.services.google_calendar_service._build_flow")
    def test_a_primary_connection_does_not_donate_its_calendar_to_the_app_target(
        self,
        mock_build_flow: Mock,
        mock_build_svc: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        """A stored id is only reusable when it was Pablo's calendar to begin with.

        Switching a connection from the therapist's own calendar to an
        app-owned one must create the app calendar, not silently keep writing
        to the primary one under a new label.
        """
        mock_build_flow.return_value.credentials = _oauth_credentials()
        token_repo.get.return_value = GoogleCalendarTokenDoc(
            user_id="user-001",
            encrypted_tokens="",
            write_target="primary",
            calendar_id="therapists-own@gmail.com",
        )

        mock_service = MagicMock()
        mock_service.calendars().insert().execute.return_value = {
            "id": "pablo-made@group.calendar.google.com"
        }
        mock_build_svc.return_value = mock_service

        calendar_service.handle_callback(
            "user-001",
            "auth-code",
            "http://localhost/callback",
            state=_state_for("user-001"),
        )

        saved_doc = token_repo.save.call_args[0][0]
        assert saved_doc.calendar_id == "pablo-made@group.calendar.google.com"

    @patch("app.services.google_calendar_service._build_calendar_service")
    @patch("app.services.google_calendar_service._build_flow")
    def test_reconnecting_a_different_account_does_not_inherit_its_calendar(
        self,
        mock_build_flow: Mock,
        mock_build_svc: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        """A remembered id outlives the account it belongs to.

        `handle_callback` runs on any completed connect, including one that
        never disconnected first. Reusing the stored id blindly would point a
        new account's connection at a calendar in the old account — writable
        by neither, so every push afterwards fails. The reachability check is
        what separates "same account, reuse it" from "different account".
        """
        mock_build_flow.return_value.credentials = _oauth_credentials()
        token_repo.get.return_value = GoogleCalendarTokenDoc(
            user_id="user-001",
            encrypted_tokens="",
            write_target="app_calendar",
            calendar_id="made-for-the-old-account@group.calendar.google.com",
        )
        token_repo.get_app_calendar_id.return_value = (
            "made-for-the-old-account@group.calendar.google.com"
        )

        mock_service = MagicMock()
        # The new account cannot see the old account's calendar.
        mock_service.calendars().get().execute.side_effect = Exception("404 Not Found")
        mock_service.calendars().insert().execute.return_value = {
            "id": "made-for-the-new-account@group.calendar.google.com"
        }
        mock_build_svc.return_value = mock_service

        calendar_service.handle_callback(
            "user-001",
            "auth-code",
            "http://localhost/callback",
            state=_state_for("user-001"),
        )

        saved_doc = token_repo.save.call_args[0][0]
        assert saved_doc.calendar_id == "made-for-the-new-account@group.calendar.google.com"
        token_repo.remember_app_calendar_id.assert_called_with(
            "user-001", "made-for-the-new-account@group.calendar.google.com"
        )

    def test_disconnect_records_an_unrecorded_app_calendar_before_deleting(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        """A connection from before calendars were recorded keeps its calendar too.

        Its id lives only on the token row the disconnect is about to delete.
        """
        events: list[str] = []
        token_repo.get.return_value = GoogleCalendarTokenDoc(
            user_id="user-001",
            encrypted_tokens="",
            write_target="app_calendar",
            calendar_id="already-made@group.calendar.google.com",
        )
        token_repo.remember_app_calendar_id.side_effect = lambda *_: events.append("remember")
        token_repo.delete.side_effect = lambda *_: events.append("delete") or True

        assert calendar_service.disconnect("user-001") is True

        token_repo.remember_app_calendar_id.assert_called_once_with(
            "user-001", "already-made@group.calendar.google.com"
        )
        assert events == ["remember", "delete"]


class TestConnectWithRefreshToken:
    """A connection made from a refresh token is stored as a completed connect is."""

    @staticmethod
    def _issue_access_token(credentials: Any) -> None:
        credentials.token = "ya29.refreshed"

    @patch("app.services.google_calendar_service._build_calendar_service")
    @patch("app.services.google_calendar_service._build_flow")
    def test_the_doc_matches_a_completed_connect(
        self,
        mock_build_flow: Mock,
        mock_build_svc: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        mock_build_flow.return_value.credentials = _oauth_credentials()
        token_repo.get.return_value = None
        mock_build_svc.return_value.calendars().insert().execute.return_value = {
            "id": "pablo-made@group.calendar.google.com"
        }
        calendar_service.handle_callback(
            "user-001", "auth-code", "http://localhost/callback", state=_state_for("user-001")
        )
        with patch(
            "app.services.google_calendar_service._refresh_credentials",
            side_effect=self._issue_access_token,
        ):
            calendar_service.connect_with_refresh_token("user-002", "1//refresh")

        by_callback, by_token = (call.args[0] for call in token_repo.save.call_args_list)
        assert by_token.user_id == "user-002"
        for field in ("calendar_id", "provider", "write_target", "event_titling"):
            assert getattr(by_token, field) == getattr(by_callback, field)
        assert by_token.granted_capabilities == by_callback.granted_capabilities
        stored = decrypt_tokens(by_token.encrypted_tokens)
        assert stored.keys() == decrypt_tokens(by_callback.encrypted_tokens).keys()
        assert stored == {
            "token": "ya29.refreshed",
            "refresh_token": "1//refresh",
            "token_uri": "https://oauth2.googleapis.com/token",
            "client_id": "test-client-id",
            "client_secret": "test-client-secret",
        }

    @patch("app.services.google_calendar_service._build_calendar_service")
    def test_a_token_google_refuses_stores_nothing(
        self,
        mock_build_svc: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        with (
            patch(
                "app.services.google_calendar_service._refresh_credentials",
                side_effect=RefreshError("invalid_grant"),
            ),
            pytest.raises(RefreshError),
        ):
            calendar_service.connect_with_refresh_token("user-001", "1//revoked")

        token_repo.save.assert_not_called()
        mock_build_svc.assert_not_called()

    @patch("app.services.google_calendar_service._build_calendar_service")
    def test_a_stand_in_issues_the_token(
        self, mock_build_svc: Mock, token_repo: MagicMock, appointment_repo: MagicMock
    ) -> None:
        surface = ConsentSurface(
            provider_id="google",
            client_id="test-client-id",
            client_secret="test-client-secret",  # noqa: S106
            base_url="http://stand-in.local/",
        )
        service = GoogleCalendarService.from_surface(
            surface, token_repo=token_repo, appointment_repo=appointment_repo
        )
        token_repo.get.return_value = None
        mock_build_svc.return_value.calendars().insert().execute.return_value = {"id": "made"}
        with patch(
            "app.services.google_calendar_service._refresh_credentials",
            side_effect=self._issue_access_token,
        ) as refresh:
            service.connect_with_refresh_token("user-001", "1//refresh")

        assert refresh.call_args.args[0].token_uri == "http://stand-in.local/token"

    @staticmethod
    def _token_endpoint(scope: str) -> Mock:
        """A google-auth transport whose token endpoint grants ``scope``."""
        body = {"access_token": "ya29.refreshed", "expires_in": 3599, "scope": scope}
        return Mock(return_value=Mock(status=200, data=json.dumps(body).encode()))

    @patch("app.services.google_calendar_service._build_calendar_service")
    def test_a_grant_with_every_scope_is_stored(
        self, mock_build_svc: Mock, calendar_service: GoogleCalendarService, token_repo: MagicMock
    ) -> None:
        token_repo.get.return_value = None
        mock_build_svc.return_value.calendars().insert().execute.return_value = {"id": "made"}
        endpoint = self._token_endpoint(
            "https://www.googleapis.com/auth/calendar.app.created "
            "https://www.googleapis.com/auth/calendar.freebusy"
        )
        with patch("google.auth.transport.requests.Request", return_value=endpoint):
            calendar_service.connect_with_refresh_token("user-001", "1//refresh")

        assert token_repo.save.call_args.args[0].granted_capabilities == "busy,push"

    @patch("app.services.google_calendar_service._build_calendar_service")
    def test_a_narrower_grant_stores_nothing(
        self, mock_build_svc: Mock, calendar_service: GoogleCalendarService, token_repo: MagicMock
    ) -> None:
        endpoint = self._token_endpoint("https://www.googleapis.com/auth/calendar.app.created")
        with (
            patch("google.auth.transport.requests.Request", return_value=endpoint),
            pytest.raises(CalendarScopeNotGrantedError, match=r"calendar\.freebusy"),
        ):
            calendar_service.connect_with_refresh_token("user-001", "1//refresh")

        token_repo.save.assert_not_called()
        mock_build_svc.assert_not_called()


class TestStatusDisplayName:
    """What settings shows for a connection, which is not always the id."""

    def test_app_calendar_reports_a_readable_name(
        self, calendar_service: GoogleCalendarService, token_repo: MagicMock
    ) -> None:
        """The app calendar's id is an opaque hash, so it needs a label."""
        token_repo.get.return_value = GoogleCalendarTokenDoc(
            user_id="user-001",
            encrypted_tokens="",
            write_target="app_calendar",
            calendar_id="c2bd768f48f19c85@group.calendar.google.com",
        )

        status = calendar_service.get_sync_status("user-001")

        assert status["calendar_name"] == "Pablo Sessions"

    def test_primary_reports_no_name_so_the_address_shows(
        self, calendar_service: GoogleCalendarService, token_repo: MagicMock
    ) -> None:
        """A primary connection's id is the therapist's own email address.

        That is already the best label for it, so there is nothing to
        override it with — the frontend falls back to the id.
        """
        token_repo.get.return_value = GoogleCalendarTokenDoc(
            user_id="user-001",
            encrypted_tokens="",
            write_target="primary",
            calendar_id="therapist@example.com",
        )

        status = calendar_service.get_sync_status("user-001")

        assert status["calendar_name"] is None
        assert status["calendar_id"] == "therapist@example.com"


class TestCallbackStateValidation:
    """The callback only exchanges a code for the user who started the flow.

    Without this, a code obtained elsewhere could be handed to a signed-in
    therapist's browser and spent under their session, attaching somebody
    else's calendar to their account.
    """

    @staticmethod
    def _reject(
        calendar_service: GoogleCalendarService,
        mock_build_flow: Mock,
        token_repo: MagicMock,
        state: str,
        reason: str,
    ) -> None:
        """Assert a state value is refused, for the stated reason, before the
        authorization code is spent."""
        mock_build_flow.return_value.credentials = _oauth_credentials()

        with pytest.raises(OAuthStateError, match=reason):
            calendar_service.handle_callback(
                "user-001",
                "auth-code",
                "http://localhost/callback",
                state=state,
            )

        mock_build_flow.return_value.fetch_token.assert_not_called()
        token_repo.save.assert_not_called()

    @patch("app.services.google_calendar_service._build_flow")
    def test_missing_state_is_refused(
        self,
        mock_build_flow: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        self._reject(calendar_service, mock_build_flow, token_repo, "", "missing state")

    @patch("app.services.google_calendar_service._build_flow")
    def test_state_minted_for_another_user_is_refused(
        self,
        mock_build_flow: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        self._reject(
            calendar_service,
            mock_build_flow,
            token_repo,
            _state_for("someone-else"),
            "minted for a different user",
        )

    @patch("app.services.google_calendar_service._build_flow")
    def test_tampered_state_is_refused(
        self,
        mock_build_flow: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        """Re-pointing a valid state at another user breaks its signature."""
        _, _, signature = _state_for("someone-else").partition(".")
        forged_body = _b64url(
            json.dumps(
                {"u": "user-001", "n": "nonce", "t": int(datetime.now(UTC).timestamp())},
                separators=(",", ":"),
                sort_keys=True,
            ).encode()
        )
        self._reject(
            calendar_service,
            mock_build_flow,
            token_repo,
            f"{forged_body}.{signature}",
            "signature does not verify",
        )

    @patch("app.services.google_calendar_service._build_flow")
    def test_unsigned_state_is_refused(
        self,
        mock_build_flow: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        """The old shape — a bare user id — no longer gets through."""
        self._reject(calendar_service, mock_build_flow, token_repo, "user-001", "malformed state")

    @patch("app.services.google_calendar_service._build_flow")
    def test_expired_state_is_refused(
        self,
        mock_build_flow: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        an_hour_ago = datetime.now(UTC) - timedelta(hours=1)
        with patch("app.calendar_providers.oauth_state.utc_now", return_value=an_hour_ago):
            stale = _state_for("user-001")

        self._reject(calendar_service, mock_build_flow, token_repo, stale, "expired")


# Appointment -> Google Event Mapping Tests


class TestAppointmentMapping:
    """Verify appointment-to-Google-event field mapping."""

    def test_appointment_to_event_basic(self, sample_appointment: Appointment) -> None:
        event = GoogleCalendarService._appointment_to_event(sample_appointment)

        assert "Patient" not in event["summary"]
        assert event["summary"] == "Therapy Session"
        assert event["start"]["dateTime"] == sample_appointment.start_at.isoformat()
        assert event["end"]["dateTime"] == sample_appointment.end_at.isoformat()
        assert event["extendedProperties"]["private"]["pablo_appointment_id"] == "appt-001"

    def test_appointment_to_event_with_video_link(
        self,
        sample_appointment: Appointment,
    ) -> None:
        sample_appointment.video_link = "https://zoom.us/j/123"
        event = GoogleCalendarService._appointment_to_event(sample_appointment)

        assert "conferenceData" in event
        assert event["conferenceData"]["entryPoints"][0]["uri"] == "https://zoom.us/j/123"

    def test_appointment_to_event_no_phi_in_summary(
        self,
        sample_appointment: Appointment,
    ) -> None:
        """HIPAA: patient name must never appear in Google Calendar event summary."""
        sample_appointment.title = "Session with John Smith — Anxiety"
        event = GoogleCalendarService._appointment_to_event(sample_appointment)
        assert "John" not in event["summary"]
        assert "Smith" not in event["summary"]
        assert "Anxiety" not in event["summary"]


# Sync Status Tests


class TestSyncStatus:
    """Google Calendar connection status checks."""

    def test_not_connected(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        token_repo.get.return_value = None
        result = calendar_service.get_sync_status("user-001")
        assert result["connected"] is False
        assert result["calendar_id"] is None

    def test_connected(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        token_repo.get.return_value = GoogleCalendarTokenDoc(
            user_id="user-001",
            encrypted_tokens="encrypted-data",
            calendar_id="user@gmail.com",
            last_synced_at=datetime.fromisoformat("2026-01-01T00:00:00+00:00"),
            connected_at=datetime.fromisoformat("2026-01-01T00:00:00+00:00"),
        )
        result = calendar_service.get_sync_status("user-001")
        assert result["connected"] is True
        assert result["calendar_id"] == "user@gmail.com"
        assert result["last_synced_at"] == datetime.fromisoformat("2026-01-01T00:00:00+00:00")

    @pytest.mark.parametrize(("granted", "busy"), [("push,busy", True), ("push", False)])
    def test_status_says_whether_busy_times_were_granted(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
        granted: str,
        busy: bool,
    ) -> None:
        """The setup screen needs it to tell a change that needs Google from one that doesn't."""
        token_repo.get.return_value = GoogleCalendarTokenDoc(
            user_id="user-001",
            encrypted_tokens="encrypted-data",
            calendar_id="user@gmail.com",
            granted_capabilities=granted,
        )
        assert calendar_service.get_sync_status("user-001")["busy"] is busy

    def test_status_has_no_busy_answer_when_not_connected(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        token_repo.get.return_value = None
        assert calendar_service.get_sync_status("user-001")["busy"] is None

    def test_a_working_connection_has_no_read_error(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        token_repo.get.return_value = GoogleCalendarTokenDoc(
            user_id="user-001", encrypted_tokens="encrypted-data", calendar_id="user@gmail.com"
        )
        status = calendar_service.get_sync_status("user-001")
        assert status["read_error"] is None
        assert status["reads_paused"] is False

    def test_a_failing_read_shows_its_kind_before_reads_are_paused(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        token_repo.get.return_value = GoogleCalendarTokenDoc(
            user_id="user-001",
            encrypted_tokens="encrypted-data",
            calendar_id="user@gmail.com",
            last_sync_error=ReadErrorKind.ACCESS_REVOKED.value,
            consecutive_error_count=1,
        )
        status = calendar_service.get_sync_status("user-001")
        assert status["read_error"] == "access_revoked"
        assert status["reads_paused"] is False

    def test_reads_are_paused_at_the_failure_limit(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        limit = get_settings().calendar_sync_max_consecutive_failures
        token_repo.get.return_value = GoogleCalendarTokenDoc(
            user_id="user-001",
            encrypted_tokens="encrypted-data",
            calendar_id="user@gmail.com",
            last_sync_error=ReadErrorKind.READ_FAILED.value,
            consecutive_error_count=limit,
        )
        status = calendar_service.get_sync_status("user-001")
        assert status["read_error"] == "read_failed"
        assert status["reads_paused"] is True

    def test_not_connected_has_no_read_error(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        token_repo.get.return_value = None
        status = calendar_service.get_sync_status("user-001")
        assert status["read_error"] is None
        assert status["reads_paused"] is False


class TestReadErrorKind:
    """A failed read is kept as a kind; the message never is."""

    def test_a_refused_refresh_is_a_revoked_grant(self) -> None:
        error = RefreshError("invalid_grant: Token has been expired or revoked.")
        assert read_error_kind(error) is ReadErrorKind.ACCESS_REVOKED

    def test_a_401_is_a_revoked_grant(self) -> None:
        assert read_error_kind(_FakeHttpError(401)) is ReadErrorKind.ACCESS_REVOKED

    def test_a_404_is_a_missing_calendar(self) -> None:
        assert read_error_kind(_FakeHttpError(404)) is ReadErrorKind.CALENDAR_NOT_FOUND

    def test_anything_else_is_a_failed_read(self) -> None:
        for error in (_FakeHttpError(500), _FakeHttpError(429), TimeoutError()):
            assert read_error_kind(error) is ReadErrorKind.READ_FAILED


class TestReconnectClearsAFailedRead:
    """Connecting again stores a new grant with no failure against it."""

    def test_the_new_grant_is_saved_with_no_failure(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        token_repo.get.return_value = GoogleCalendarTokenDoc(
            user_id="user-001",
            encrypted_tokens="encrypted-data",
            calendar_id="user@gmail.com",
            write_target=CalendarWriteTarget.PRIMARY.value,
            last_sync_error=ReadErrorKind.ACCESS_REVOKED.value,
            consecutive_error_count=7,
        )
        flow = MagicMock()
        flow.credentials = _oauth_credentials()
        with (
            patch("app.services.google_calendar_service._build_flow", return_value=flow),
            patch("app.services.google_calendar_service._exchange_code"),
            patch("app.services.google_calendar_service.take_verifier", return_value="v"),
            patch.object(calendar_service, "_resolve_calendar_id", return_value="user@gmail.com"),
        ):
            calendar_service.handle_callback(
                "user-001",
                "code",
                "http://localhost:3000/dashboard/calendar",
                state=_state_for("user-001"),
                capabilities=[
                    CalendarCapability.PUSH,
                    CalendarCapability.BUSY,
                    CalendarCapability.IMPORT,
                ],
                write_target=CalendarWriteTarget.PRIMARY,
            )

        saved = token_repo.save.call_args[0][0]
        assert saved.last_sync_error is None
        assert saved.consecutive_error_count == 0
        assert set(saved.granted_capabilities.split(",")) == {"busy", "import", "push"}


# Push Appointment Tests


class TestPushAppointment:
    """Outbound sync: pushing appointments to Google Calendar."""

    @patch("app.services.google_calendar_service._build_calendar_service")
    @patch("app.services.google_calendar_service.decrypt_tokens")
    @patch("app.services.google_calendar_service._make_credentials")
    def test_push_creates_event(
        self,
        mock_make_creds: Mock,
        mock_decrypt: Mock,
        mock_build_svc: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
        sample_appointment: Appointment,
    ) -> None:
        mock_decrypt.return_value = {
            "token": "ya29.access",
            "refresh_token": "1//refresh",
            "token_uri": "https://oauth2.googleapis.com/token",
            "client_id": "test-client-id",
            "client_secret": "test-client-secret",
        }
        mock_creds = MagicMock()
        mock_creds.expired = False
        mock_make_creds.return_value = mock_creds

        token_repo.get.return_value = GoogleCalendarTokenDoc(
            user_id="user-001",
            encrypted_tokens="encrypted",
            calendar_id="primary@gmail.com",
        )

        mock_service = MagicMock()
        mock_service.events().insert().execute.return_value = {"id": "gcal-event-123"}
        mock_build_svc.return_value = mock_service

        event_id = calendar_service.push_appointment("user-001", sample_appointment)
        assert event_id == "gcal-event-123"

    @patch("app.services.google_calendar_service._build_calendar_service")
    @patch("app.services.google_calendar_service.decrypt_tokens")
    @patch("app.services.google_calendar_service._make_credentials")
    def test_push_writes_to_the_calendar_pablo_made(
        self,
        mock_make_creds: Mock,
        mock_decrypt: Mock,
        mock_build_svc: Mock,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
        sample_appointment: Appointment,
    ) -> None:
        """A connection bound to Pablo's own calendar writes there, not to
        the therapist's main calendar — and still with a generic title."""
        mock_decrypt.return_value = {"token": "ya29.access", "refresh_token": "1//refresh"}
        mock_make_creds.return_value = MagicMock(expired=False)

        token_repo.get.return_value = GoogleCalendarTokenDoc(
            user_id="user-001",
            encrypted_tokens="encrypted",
            calendar_id="pablo-made@group.calendar.google.com",
            write_target="app_calendar",
        )

        mock_service = MagicMock()
        mock_service.events().insert().execute.return_value = {"id": "gcal-event-123"}
        mock_build_svc.return_value = mock_service

        calendar_service.push_appointment("user-001", sample_appointment)

        kwargs = mock_service.events().insert.call_args.kwargs
        assert kwargs["calendarId"] == "pablo-made@group.calendar.google.com"
        assert kwargs["body"]["summary"] == "Therapy Session"

    def test_push_returns_none_when_not_connected(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
        sample_appointment: Appointment,
    ) -> None:
        token_repo.get.return_value = None
        result = calendar_service.push_appointment("user-001", sample_appointment)
        assert result is None


# Inbound Sync Tests


class _FakeRequest:
    """Stands in for a googleapiclient request; replays one page or raises."""

    def __init__(self, page: dict | Exception) -> None:
        self._page = page

    def execute(self) -> dict:
        if isinstance(self._page, Exception):
            raise self._page
        return self._page


class _FakeEvents:
    def __init__(self, pages: list[dict | Exception]) -> None:
        self._pages = pages
        self.calls: list[dict] = []

    def list(self, **kwargs: object) -> _FakeRequest:
        self.calls.append(dict(kwargs))
        return _FakeRequest(self._pages[len(self.calls) - 1])


class _FakeCalendarService:
    def __init__(self, pages: list[dict | Exception]) -> None:
        self.events_resource = _FakeEvents(pages)

    def events(self) -> _FakeEvents:
        return self.events_resource


class _FakeHttpResponse:
    def __init__(self, status: int) -> None:
        self.status = status


class _FakeHttpError(Exception):
    """Mimics googleapiclient.errors.HttpError's status surface."""

    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.resp = _FakeHttpResponse(status)


def _event(event_id: str, summary: str = "Busy") -> dict:
    return {
        "id": event_id,
        "summary": summary,
        "start": {"dateTime": "2026-01-01T10:00:00Z"},
        "end": {"dateTime": "2026-01-01T11:00:00Z"},
        "status": "confirmed",
    }


@pytest.fixture
def connected_token_doc() -> GoogleCalendarTokenDoc:
    return GoogleCalendarTokenDoc(
        user_id="user-001",
        encrypted_tokens="encrypted",
        calendar_id="primary@gmail.com",
    )


class TestSyncFromGoogle:
    """Inbound sync: paging, syncToken handling, and expiry recovery."""

    @staticmethod
    def _run_sync(
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
        token_doc: GoogleCalendarTokenDoc,
        pages: list[dict | Exception],
    ) -> tuple[list[dict], _FakeCalendarService]:
        """Drive sync_from_google against a faked Google Calendar client."""
        token_repo.get.return_value = token_doc
        fake_service = _FakeCalendarService(pages)

        creds = MagicMock()
        creds.expired = False
        with (
            patch(
                "app.services.google_calendar_service.decrypt_tokens",
                return_value={"token": "ya29.access", "refresh_token": "1//refresh"},
            ),
            patch(
                "app.services.google_calendar_service._make_credentials",
                return_value=creds,
            ),
            patch(
                "app.services.google_calendar_service._build_calendar_service",
                return_value=fake_service,
            ),
        ):
            changes = calendar_service.sync_from_google("user-001")
        return changes, fake_service

    def test_follows_next_page_token_across_pages(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
        connected_token_doc: GoogleCalendarTokenDoc,
    ) -> None:
        """Every page is read — stopping at the first silently drops changes."""
        pages: list[dict | Exception] = [
            {"items": [_event("e1"), _event("e2")], "nextPageToken": "page-2"},
            {"items": [_event("e3"), _event("e4")], "nextPageToken": "page-3"},
            {"items": [_event("e5")], "nextSyncToken": "sync-final"},
        ]

        changes, fake_service = self._run_sync(
            calendar_service, token_repo, connected_token_doc, pages
        )

        assert [c["google_event_id"] for c in changes] == ["e1", "e2", "e3", "e4", "e5"]
        calls = fake_service.events_resource.calls
        assert len(calls) == 3
        assert "pageToken" not in calls[0]
        assert calls[1]["pageToken"] == "page-2"
        assert calls[2]["pageToken"] == "page-3"
        assert all(call["maxResults"] == 250 for call in calls)

    def test_sync_token_comes_from_final_page(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
        connected_token_doc: GoogleCalendarTokenDoc,
    ) -> None:
        """Only the last page carries a usable nextSyncToken."""
        pages: list[dict | Exception] = [
            {"items": [_event("e1")], "nextPageToken": "page-2", "nextSyncToken": "stale"},
            {"items": [_event("e2")], "nextSyncToken": "sync-final"},
        ]

        self._run_sync(calendar_service, token_repo, connected_token_doc, pages)

        token_repo.update_sync_token.assert_called_once_with("user-001", "sync-final")

    def test_single_page_response_unchanged(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
        connected_token_doc: GoogleCalendarTokenDoc,
    ) -> None:
        """Regression guard: one page still means one request and one token write."""
        pages: list[dict | Exception] = [
            {"items": [_event("e1", "Dentist")], "nextSyncToken": "sync-1"},
        ]

        changes, fake_service = self._run_sync(
            calendar_service, token_repo, connected_token_doc, pages
        )

        assert len(fake_service.events_resource.calls) == 1
        assert changes == [
            {
                "google_event_id": "e1",
                "summary": "Dentist",
                "start": {"dateTime": "2026-01-01T10:00:00Z"},
                "end": {"dateTime": "2026-01-01T11:00:00Z"},
                "status": "confirmed",
            }
        ]
        token_repo.update_sync_token.assert_called_once_with("user-001", "sync-1")

    def test_first_sync_uses_time_window_not_sync_token(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
        connected_token_doc: GoogleCalendarTokenDoc,
    ) -> None:
        pages: list[dict | Exception] = [{"items": [], "nextSyncToken": "sync-1"}]

        _, fake_service = self._run_sync(calendar_service, token_repo, connected_token_doc, pages)

        first_call = fake_service.events_resource.calls[0]
        assert "syncToken" not in first_call
        assert "timeMin" in first_call

    def test_expired_sync_token_clears_and_resyncs(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
        connected_token_doc: GoogleCalendarTokenDoc,
    ) -> None:
        """A 410 means the stored token aged out: drop it and re-sync in the same run."""
        connected_token_doc.sync_token = "expired-token"
        pages: list[dict | Exception] = [
            _FakeHttpError(410),
            {"items": [_event("e1")], "nextSyncToken": "sync-fresh"},
        ]

        changes, fake_service = self._run_sync(
            calendar_service, token_repo, connected_token_doc, pages
        )

        calls = fake_service.events_resource.calls
        assert calls[0]["syncToken"] == "expired-token"
        assert "syncToken" not in calls[1]
        assert "timeMin" in calls[1]

        token_repo.save.assert_called_once()
        assert token_repo.save.call_args[0][0].sync_token is None

        assert [c["google_event_id"] for c in changes] == ["e1"]
        token_repo.update_sync_token.assert_called_once_with("user-001", "sync-fresh")

    def test_a_failed_read_is_raised_not_read_as_no_changes(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
        connected_token_doc: GoogleCalendarTokenDoc,
    ) -> None:
        """The scheduled pass records it; "no changes" would leave it looking fine."""
        pages: list[dict | Exception] = [_FakeHttpError(500)]

        with pytest.raises(_FakeHttpError):
            self._run_sync(calendar_service, token_repo, connected_token_doc, pages)

        token_repo.update_sync_token.assert_not_called()
        token_repo.save.assert_not_called()

    def test_a_deleted_pablo_calendar_is_reported_not_read_as_no_changes(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
        connected_token_doc: GoogleCalendarTokenDoc,
    ) -> None:
        connected_token_doc.write_target = CalendarWriteTarget.APP_CALENDAR.value

        with pytest.raises(CalendarGoneError):
            self._run_sync(calendar_service, token_repo, connected_token_doc, [_FakeHttpError(404)])

    def test_a_404_on_the_therapists_own_calendar_is_not_a_deleted_calendar(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
        connected_token_doc: GoogleCalendarTokenDoc,
    ) -> None:
        connected_token_doc.write_target = CalendarWriteTarget.PRIMARY.value

        with pytest.raises(_FakeHttpError) as raised:
            self._run_sync(calendar_service, token_repo, connected_token_doc, [_FakeHttpError(404)])

        assert read_error_kind(raised.value) is ReadErrorKind.CALENDAR_NOT_FOUND

    def test_recreating_makes_a_new_calendar_and_forgets_the_old_sync_token(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        stored = GoogleCalendarTokenDoc(
            user_id="user-001",
            encrypted_tokens="encrypted",
            write_target=CalendarWriteTarget.APP_CALENDAR.value,
            calendar_id="deleted@group.calendar.google.com",
        )
        stored.sync_token = "old-calendar-token"
        token_repo.get.return_value = stored
        google = MagicMock()
        google.calendars().get().execute.side_effect = _FakeHttpError(404)
        google.calendars().insert().execute.return_value = {
            "id": "remade@group.calendar.google.com"
        }
        creds = MagicMock()
        creds.expired = False
        with (
            patch(
                "app.services.google_calendar_service.decrypt_tokens",
                return_value={"token": "ya29.access", "refresh_token": "1//refresh"},
            ),
            patch("app.services.google_calendar_service._make_credentials", return_value=creds),
            patch(
                "app.services.google_calendar_service._build_calendar_service",
                return_value=google,
            ),
        ):
            assert calendar_service.recreate_app_calendar("user-001") is True

        saved = token_repo.save.call_args[0][0]
        assert saved.calendar_id == "remade@group.calendar.google.com"
        assert saved.sync_token is None

    def test_no_event_content_in_logs(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
        connected_token_doc: GoogleCalendarTokenDoc,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """HIPAA: sync logs page and change counts, never event content."""
        connected_token_doc.sync_token = "expired-token"
        secret = "Weekly-with-A-Patient"
        pages: list[dict | Exception] = [
            _FakeHttpError(410),
            {"items": [_event("e1", secret)], "nextPageToken": "page-2"},
            {"items": [_event("e2", secret)], "nextSyncToken": "sync-fresh"},
        ]

        with caplog.at_level(logging.DEBUG, logger="app.services.google_calendar_service"):
            self._run_sync(calendar_service, token_repo, connected_token_doc, pages)

        logged = " ".join(record.getMessage() for record in caplog.records)
        assert secret not in logged
        assert "e1" not in logged
        assert "2 changes" in logged
        assert "2 page(s)" in logged


# Disconnect Tests


_REFRESH_TOKEN = "1//refresh-secret-value"
_ACCESS_TOKEN = "ya29.access-secret-value"


def _connected(token_repo: MagicMock, *, refresh_token: str = _REFRESH_TOKEN) -> None:
    token_repo.get.return_value = GoogleCalendarTokenDoc(
        user_id="user-001",
        encrypted_tokens=encrypt_tokens({"token": _ACCESS_TOKEN, "refresh_token": refresh_token}),
    )
    token_repo.delete.return_value = True


class TestDisconnect:
    """Revoking the grant at Google, then removing the tokens."""

    def test_disconnect_deletes_tokens(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        token_repo.get.return_value = None
        token_repo.delete.return_value = True
        assert calendar_service.disconnect("user-001") is True
        token_repo.delete.assert_called_once_with("user-001")

    def test_disconnect_not_connected(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        token_repo.get.return_value = None
        token_repo.delete.return_value = False
        with patch("httpx.post") as post:
            assert calendar_service.disconnect("user-001") is False
        post.assert_not_called()
        token_repo.set_followed_calendar.assert_not_called()

    def test_disconnect_turns_following_off(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        _connected(token_repo)
        with patch("httpx.post", return_value=MagicMock(status_code=200)):
            calendar_service.disconnect("user-001")
        token_repo.set_followed_calendar.assert_called_once_with("user-001", None)

    def test_disconnect_revokes_the_refresh_token_and_never_logs_it(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        _connected(token_repo)
        caplog.set_level(logging.DEBUG)
        with patch("httpx.post", return_value=MagicMock(status_code=200)) as post:
            assert calendar_service.disconnect("user-001") is True

        post.assert_called_once()
        assert post.call_args.args[0] == "https://oauth2.googleapis.com/revoke"
        assert post.call_args.kwargs["data"] == {"token": _REFRESH_TOKEN}
        token_repo.delete.assert_called_once_with("user-001")
        assert _REFRESH_TOKEN not in caplog.text
        assert _ACCESS_TOKEN not in caplog.text

    def test_disconnect_revokes_the_access_token_when_there_is_no_refresh_token(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        _connected(token_repo, refresh_token="")
        with patch("httpx.post", return_value=MagicMock(status_code=200)) as post:
            calendar_service.disconnect("user-001")
        assert post.call_args.kwargs["data"] == {"token": _ACCESS_TOKEN}

    @pytest.mark.parametrize(
        "outcome",
        [
            MagicMock(status_code=400),  # invalid_token: already revoked at Google
            httpx.ConnectError("unreachable"),
        ],
        ids=["already-revoked", "unreachable"],
    )
    def test_a_failed_revoke_still_disconnects(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
        caplog: pytest.LogCaptureFixture,
        outcome: object,
    ) -> None:
        _connected(token_repo)
        kwargs = (
            {"side_effect": outcome}
            if isinstance(outcome, Exception)
            else {"return_value": outcome}
        )
        with patch("httpx.post", **kwargs):
            assert calendar_service.disconnect("user-001") is True
        token_repo.delete.assert_called_once_with("user-001")
        assert "revoke" in caplog.text
        assert _REFRESH_TOKEN not in caplog.text

    def test_tokens_that_do_not_decrypt_still_disconnect(
        self,
        calendar_service: GoogleCalendarService,
        token_repo: MagicMock,
    ) -> None:
        token_repo.get.return_value = GoogleCalendarTokenDoc(
            user_id="user-001", encrypted_tokens="not-a-ciphertext"
        )
        token_repo.delete.return_value = True
        with patch("httpx.post") as post:
            assert calendar_service.disconnect("user-001") is True
        post.assert_not_called()
        token_repo.delete.assert_called_once_with("user-001")

    def test_a_stand_in_for_google_is_revoked_at_the_stand_in(
        self,
        token_repo: MagicMock,
        appointment_repo: MagicMock,
    ) -> None:
        surface = google_consent_surface(get_settings())
        service = GoogleCalendarService.from_surface(
            replace(surface, base_url="http://fake-google.test/"),
            token_repo=token_repo,
            appointment_repo=appointment_repo,
        )
        _connected(token_repo)
        with patch("httpx.post", return_value=MagicMock(status_code=200)) as post:
            service.disconnect("user-001")
        assert post.call_args.args[0] == "http://fake-google.test/revoke"


# Reminder Service Tests


class TestReminderService:
    """Background reminder logic."""

    def test_returns_zero_counts(self, appointment_repo: MagicMock) -> None:
        service = ReminderService(appointment_repo)
        result = service.check_and_send_reminders("user-001")

        assert result == {"24h_sent": 0, "1h_sent": 0}

    def test_does_not_touch_the_repository(self, appointment_repo: MagicMock) -> None:
        service = ReminderService(appointment_repo)
        service.check_and_send_reminders("user-001")

        appointment_repo.list_by_range.assert_not_called()
        appointment_repo.update.assert_not_called()


class TestBuildFlowIsReachable:
    """`_build_flow` imports google_auth_oauthlib lazily, at call time.

    Every other test in the suite patches `_build_flow`, so nothing
    exercised that import — and a lazy import of an undeclared dependency
    fails nowhere until a therapist clicks Connect, which is how it reached
    a deployment as a 500 on /api/google-calendar/authorize
    (`ModuleNotFoundError: No module named 'google_auth_oauthlib'`).

    This calls the real thing. No network: `authorization_url` builds the
    consent URL locally from the client config.
    """

    def test_builds_a_consent_url_without_the_import_failing(self) -> None:
        flow = _build_flow(
            "cid.apps.googleusercontent.com",
            "client-secret",
            "https://app.example.test/dashboard/calendar",
            ["https://www.googleapis.com/auth/calendar.events"],
        )
        auth_url, _ = flow.authorization_url(access_type="offline", prompt="consent")

        assert auth_url.startswith("https://accounts.google.com/o/oauth2/auth")
        assert "dashboard%2Fcalendar" in auth_url
