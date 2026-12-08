# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Tests for Firebase authentication and Identity Platform multi-tenancy."""

import logging
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import jwt
import pytest
from app.auth.service import (
    TenantContext,
    _get_cached_token,
    _get_verifier_registry,
    get_current_user,
    get_current_user_id,
    get_tenant_context,
    require_mfa,
    verify_firebase_token,
)
from app.db import _current_user_id, _request_session
from app.models import User
from app.repositories import (
    InMemoryAllowlistRepository,
    InMemoryIdentityRepository,
    InMemoryUserRepository,
)
from fastapi import HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials
from firebase_admin import auth as firebase_auth
from firebase_admin import exceptions as firebase_exceptions

VERIFY_PATCH = "app.auth.service.firebase_auth.verify_id_token"


@pytest.fixture(autouse=True)
def open_invite() -> Any:
    """No open invitation for any address unless a test says so.

    The lookup reads ``platform.practice_invites``; this suite has no database,
    and the stand-in session's answer would read as an invitation.
    """
    with patch("app.services.practice_invites.has_open_invite", return_value=False) as lookup:
        yield lookup


def _identity_repo_for(*firebase_uids: str) -> InMemoryIdentityRepository:
    """Build an identity repo with legacy-backfilled mappings.

    Each uid is linked as ('firebase', uid, uid) — what the
    migration backfill produces for users provisioned before the
    indirection existed. Pass no uids to start empty.
    """
    repo = InMemoryIdentityRepository()
    for uid in firebase_uids:
        repo.link("firebase", uid, uid)
    return repo


class TestVerifyFirebaseToken:
    """Test Firebase token verification."""

    def test_valid_token(self, mock_firebase_init: Any) -> None:
        with patch(VERIFY_PATCH) as mock_verify:
            mock_verify.return_value = {"uid": "user123", "email": "test@example.com"}

            result = verify_firebase_token("valid-token")

            assert result["uid"] == "user123"
            mock_verify.assert_called_once_with("valid-token", check_revoked=True)
            mock_firebase_init.assert_called_once()

    def test_expired_token(self) -> None:
        with patch(VERIFY_PATCH) as mock_verify:
            mock_verify.side_effect = firebase_auth.ExpiredIdTokenError("Token expired", cause=None)

            with pytest.raises(HTTPException) as exc_info:
                verify_firebase_token("expired-token")

            assert exc_info.value.status_code == status.HTTP_401_UNAUTHORIZED
            assert exc_info.value.detail["error"]["code"] == "TOKEN_EXPIRED"  # type: ignore[index]

    def test_provider_timeout_is_503_not_401(self) -> None:
        """A provider that did not answer says nothing about the token.

        ``check_revoked=True`` makes verification a network call, so a stall
        there is an availability failure, not an authentication one. Answering
        401 would sign the caller out and send them back through a sign-in
        that depends on the same unreachable provider (PABLO-pjdb).
        """
        with patch(VERIFY_PATCH) as mock_verify:
            mock_verify.side_effect = firebase_exceptions.DeadlineExceededError(
                "Timed out while making an API call", cause=None
            )

            with pytest.raises(HTTPException) as exc_info:
                verify_firebase_token("perfectly-good-token")

            assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
            assert exc_info.value.detail["error"]["code"] == "AUTH_PROVIDER_UNAVAILABLE"  # type: ignore[index]

    def test_provider_unreachable_is_503_not_401(self) -> None:
        """Same reasoning as the timeout case, for a refused connection."""
        with patch(VERIFY_PATCH) as mock_verify:
            mock_verify.side_effect = firebase_exceptions.UnavailableError(
                "Failed to establish a connection", cause=None
            )

            with pytest.raises(HTTPException) as exc_info:
                verify_firebase_token("perfectly-good-token")

            assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
            assert exc_info.value.detail["error"]["code"] == "AUTH_PROVIDER_UNAVAILABLE"  # type: ignore[index]

    def test_invalid_token(self) -> None:
        with patch(VERIFY_PATCH) as mock_verify:
            mock_verify.side_effect = firebase_auth.InvalidIdTokenError("Bad token")

            with pytest.raises(HTTPException) as exc_info:
                verify_firebase_token("invalid-token")

            assert exc_info.value.status_code == status.HTTP_401_UNAUTHORIZED
            assert exc_info.value.detail["error"]["code"] == "INVALID_TOKEN"  # type: ignore[index]

    def test_revoked_token(self) -> None:
        with patch(VERIFY_PATCH) as mock_verify:
            mock_verify.side_effect = firebase_auth.RevokedIdTokenError("Token revoked")

            with pytest.raises(HTTPException) as exc_info:
                verify_firebase_token("revoked-token")

            assert exc_info.value.status_code == status.HTTP_401_UNAUTHORIZED
            assert exc_info.value.detail["error"]["code"] == "TOKEN_REVOKED"  # type: ignore[index]

    def test_disabled_user(self) -> None:
        with patch(VERIFY_PATCH) as mock_verify:
            mock_verify.side_effect = firebase_auth.UserDisabledError("User disabled")

            with pytest.raises(HTTPException) as exc_info:
                verify_firebase_token("disabled-user-token")

            assert exc_info.value.status_code == status.HTTP_401_UNAUTHORIZED
            assert exc_info.value.detail["error"]["code"] == "USER_DISABLED"  # type: ignore[index]

    def test_deleted_user(self) -> None:
        """A well-formed, unexpired token for an account that has since been
        deleted. Verification fetches the user record (check_revoked=True) and
        finds nothing; the client needs to sign in again, not a server error."""
        with patch(VERIFY_PATCH) as mock_verify:
            mock_verify.side_effect = firebase_auth.UserNotFoundError("No user record found")

            with pytest.raises(HTTPException) as exc_info:
                verify_firebase_token("deleted-user-token")

            assert exc_info.value.status_code == status.HTTP_401_UNAUTHORIZED
            assert exc_info.value.detail["error"]["code"] == "USER_NOT_FOUND"  # type: ignore[index]

    def test_deleted_user_rejection_logs_no_token_material(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with patch(VERIFY_PATCH) as mock_verify:
            mock_verify.side_effect = firebase_auth.UserNotFoundError("No user record found")

            with caplog.at_level(logging.WARNING), pytest.raises(HTTPException):
                verify_firebase_token("deleted-user-token-SECRET")

        assert "USER_NOT_FOUND" in caplog.text
        assert "SECRET" not in caplog.text

    @staticmethod
    def _unsigned(claims: dict[str, Any]) -> str:
        return jwt.encode(claims, "test-signing-key-not-a-secret-32b", algorithm="HS256")

    def test_service_account_token_rejection_logs_at_debug(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        # Cloud Scheduler / Cloud Tasks send Google service-account ID tokens;
        # the middleware offers them to Firebase first, which must reject them
        # without a WARNING per scheduler tick.
        token = self._unsigned(
            {
                "iss": "https://accounts.google.com",
                "email": "scheduler@example-project.iam.gserviceaccount.com",
                "aud": "https://app.example.test",
            }
        )
        with patch(VERIFY_PATCH) as mock_verify:
            mock_verify.side_effect = firebase_auth.InvalidIdTokenError("incorrect aud")
            with caplog.at_level(logging.DEBUG), pytest.raises(HTTPException) as exc_info:
                verify_firebase_token(token)

        assert exc_info.value.status_code == status.HTTP_401_UNAUTHORIZED
        rejections = [r for r in caplog.records if "INVALID_TOKEN" in r.getMessage()]
        assert [r.levelno for r in rejections] == [logging.DEBUG]

    @pytest.mark.parametrize(
        "token_factory",
        [
            pytest.param(lambda: "not-a-jwt", id="malformed"),
            pytest.param(
                lambda: TestVerifyFirebaseToken._unsigned(
                    {"iss": "https://accounts.google.com", "email": "someone@gmail.com"}
                ),
                id="google_user_not_service_account",
            ),
            pytest.param(
                lambda: TestVerifyFirebaseToken._unsigned(
                    {
                        "iss": "https://securetoken.google.com/other-project",
                        "email": "x@example-project.iam.gserviceaccount.com",
                    }
                ),
                id="firebase_issuer",
            ),
        ],
    )
    def test_other_invalid_tokens_still_log_at_warning(
        self, caplog: pytest.LogCaptureFixture, token_factory: Any
    ) -> None:
        with patch(VERIFY_PATCH) as mock_verify:
            mock_verify.side_effect = firebase_auth.InvalidIdTokenError("bad")
            with caplog.at_level(logging.DEBUG), pytest.raises(HTTPException):
                verify_firebase_token(token_factory())

        rejections = [r for r in caplog.records if "INVALID_TOKEN" in r.getMessage()]
        assert [r.levelno for r in rejections] == [logging.WARNING]


class TestTokenCaching:
    """Test middleware token caching to avoid double verification."""

    def test_returns_cached_token_when_raw_matches(self) -> None:
        request = MagicMock()
        request.state.verified_firebase_token_raw = "the-jwt"
        request.state.decoded_firebase_token = {"uid": "cached-user"}

        result = _get_cached_token(request, "the-jwt")
        assert result == {"uid": "cached-user"}

    def test_returns_none_when_raw_does_not_match(self) -> None:
        request = MagicMock()
        request.state.verified_firebase_token_raw = "old-jwt"
        request.state.decoded_firebase_token = {"uid": "cached-user"}

        result = _get_cached_token(request, "different-jwt")
        assert result is None

    def test_returns_none_when_no_cache(self) -> None:
        request = MagicMock()
        request.state = MagicMock(spec=[])  # state exists but has no cache attrs
        result = _get_cached_token(request, "any-jwt")
        assert result is None

    def test_returns_none_when_request_is_none(self) -> None:
        result = _get_cached_token(None, "any-jwt")
        assert result is None

    @patch("app.auth.service.verify_firebase_token")
    def test_require_mfa_skips_verification_with_cache(self, mock_verify: MagicMock) -> None:
        """require_mfa uses cached token instead of re-verifying."""
        mock_request = MagicMock()
        mock_request.state.verified_firebase_token_raw = "cached-token"
        mock_request.state.decoded_firebase_token = {
            "uid": "user123",
            "firebase": {"sign_in_second_factor": "phone"},
        }
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "cached-token"

        with patch("app.auth.service.get_settings") as mock_settings:
            mock_settings.return_value.is_development = False
            mock_settings.return_value.require_mfa = True
            mock_settings.return_value.oidc_issuer = ""
            _get_verifier_registry.cache_clear()
            result = require_mfa(mock_request, mock_credentials)

        assert result["uid"] == "user123"
        mock_verify.assert_not_called()

    @patch("app.auth.service.verify_firebase_token")
    def test_require_mfa_falls_back_without_cache(self, mock_verify: MagicMock) -> None:
        """require_mfa calls verify_firebase_token when no cache present."""
        mock_request = MagicMock()
        mock_request.state = MagicMock(spec=[])  # state exists but no cache
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "uncached-token"
        mock_verify.return_value = {
            "uid": "user123",
            "firebase": {"sign_in_second_factor": "phone"},
        }

        with patch("app.auth.service.get_settings") as mock_settings:
            mock_settings.return_value.is_development = False
            mock_settings.return_value.require_mfa = True
            mock_settings.return_value.oidc_issuer = ""
            _get_verifier_registry.cache_clear()
            result = require_mfa(mock_request, mock_credentials)

        assert result["uid"] == "user123"
        mock_verify.assert_called_once_with("uncached-token")


class TestGetCurrentUserId:
    """Test user ID extraction from Firebase token."""

    @patch("app.auth.service.verify_firebase_token")
    def test_extract_user_id(self, mock_verify: MagicMock) -> None:
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "valid-token"
        mock_verify.return_value = {"uid": "user123", "email": "test@example.com"}

        user_id = get_current_user_id(MagicMock(), mock_credentials, _identity_repo_for("user123"))

        assert user_id == "user123"

    @patch("app.auth.service.verify_firebase_token")
    def test_missing_uid(self, mock_verify: MagicMock) -> None:
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "token-without-uid"
        mock_verify.return_value = {"email": "test@example.com"}

        with pytest.raises(HTTPException) as exc_info:
            get_current_user_id(MagicMock(), mock_credentials, _identity_repo_for())

        assert exc_info.value.status_code == status.HTTP_401_UNAUTHORIZED
        assert exc_info.value.detail["error"]["code"] == "INVALID_TOKEN"  # type: ignore[index]
        assert "User ID not found" in exc_info.value.detail["error"]["message"]  # type: ignore[index]

    @patch("app.auth.service.verify_firebase_token")
    def test_propagates_auth_error(self, mock_verify: MagicMock) -> None:
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "bad-token"
        mock_verify.side_effect = HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error": {"code": "INVALID_TOKEN", "message": "Bad", "details": {}}},
        )

        with pytest.raises(HTTPException) as exc_info:
            get_current_user_id(MagicMock(), mock_credentials, _identity_repo_for())

        assert exc_info.value.status_code == status.HTTP_401_UNAUTHORIZED


class TestRequireMfa:
    """Test MFA enforcement."""

    @patch("app.auth.service.verify_firebase_token")
    def test_passes_with_mfa(self, mock_verify: MagicMock) -> None:
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "mfa-token"
        mock_verify.return_value = {
            "uid": "user123",
            "firebase": {"sign_in_second_factor": "phone"},
        }

        with patch("app.auth.service.get_settings") as mock_settings:
            mock_settings.return_value.is_development = False
            result = require_mfa(MagicMock(), mock_credentials)

        assert result["uid"] == "user123"

    @patch("app.auth.service.verify_firebase_token")
    def test_fails_without_mfa_in_production(self, mock_verify: MagicMock) -> None:
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "no-mfa-token"
        mock_verify.return_value = {"uid": "user123", "firebase": {}}

        with patch("app.auth.service.get_settings") as mock_settings:
            mock_settings.return_value.is_development = False
            mock_settings.return_value.require_mfa = True
            with pytest.raises(HTTPException) as exc_info:
                require_mfa(MagicMock(), mock_credentials)

        assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
        assert exc_info.value.detail["error"]["code"] == "MFA_REQUIRED"  # type: ignore[index]

    @patch("app.auth.service.verify_firebase_token")
    def test_skipped_in_development(self, mock_verify: MagicMock) -> None:
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "dev-token"
        mock_verify.return_value = {"uid": "user123", "firebase": {}}

        with patch("app.auth.service.get_settings") as mock_settings:
            mock_settings.return_value.is_development = True
            mock_settings.return_value.require_mfa = True
            result = require_mfa(MagicMock(), mock_credentials)

        assert result["uid"] == "user123"

    @patch("app.auth.service.verify_firebase_token")
    def test_e2e_email_bypasses_mfa_in_non_production(self, mock_verify: MagicMock) -> None:
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "e2e-token"
        mock_verify.return_value = {
            "uid": "e2e-user",
            "email": "test@pablo.health",
            "email_verified": True,
            "firebase": {},
        }

        with patch("app.auth.service.get_settings") as mock_settings:
            mock_settings.return_value.is_development = False
            mock_settings.return_value.is_prod_project = False
            mock_settings.return_value.require_mfa = True
            mock_settings.return_value.e2e_test_emails = {"test@pablo.health"}
            result = require_mfa(MagicMock(), mock_credentials)

        assert result["uid"] == "e2e-user"

    @patch("app.auth.service.verify_firebase_token")
    def test_e2e_email_blocked_in_production(self, mock_verify: MagicMock) -> None:
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "e2e-token"
        mock_verify.return_value = {
            "uid": "e2e-user",
            "email": "test@pablo.health",
            "email_verified": True,
            "firebase": {},
        }

        with patch("app.auth.service.get_settings") as mock_settings:
            mock_settings.return_value.is_development = False
            mock_settings.return_value.is_prod_project = True
            mock_settings.return_value.require_mfa = True
            mock_settings.return_value.e2e_test_emails = {"test@pablo.health"}
            with pytest.raises(HTTPException) as exc_info:
                require_mfa(MagicMock(), mock_credentials)

        assert exc_info.value.detail["error"]["code"] == "MFA_REQUIRED"  # type: ignore[index]

    @patch("app.auth.service.verify_firebase_token")
    def test_e2e_email_blocked_when_not_verified(self, mock_verify: MagicMock) -> None:
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "e2e-token"
        mock_verify.return_value = {
            "uid": "e2e-user",
            "email": "test@pablo.health",
            "email_verified": False,
            "firebase": {},
        }

        with patch("app.auth.service.get_settings") as mock_settings:
            mock_settings.return_value.is_development = False
            mock_settings.return_value.is_prod_project = False
            mock_settings.return_value.require_mfa = True
            mock_settings.return_value.e2e_test_emails = {"test@pablo.health"}
            with pytest.raises(HTTPException) as exc_info:
                require_mfa(MagicMock(), mock_credentials)

        assert exc_info.value.detail["error"]["code"] == "MFA_REQUIRED"  # type: ignore[index]

    @patch("app.auth.service.verify_firebase_token")
    def test_e2e_bypass_ignores_unlisted_email(self, mock_verify: MagicMock) -> None:
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "e2e-token"
        mock_verify.return_value = {
            "uid": "e2e-user",
            "email": "attacker@evil.com",
            "email_verified": True,
            "firebase": {},
        }

        with patch("app.auth.service.get_settings") as mock_settings:
            mock_settings.return_value.is_development = False
            mock_settings.return_value.is_prod_project = False
            mock_settings.return_value.require_mfa = True
            mock_settings.return_value.e2e_test_emails = {"test@pablo.health"}
            with pytest.raises(HTTPException) as exc_info:
                require_mfa(MagicMock(), mock_credentials)

        assert exc_info.value.detail["error"]["code"] == "MFA_REQUIRED"  # type: ignore[index]

    @patch("app.auth.service.verify_firebase_token")
    def test_bypassed_when_require_mfa_false(self, mock_verify: MagicMock) -> None:
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "no-mfa-token"
        mock_verify.return_value = {"uid": "user123", "firebase": {}}

        with patch("app.auth.service.get_settings") as mock_settings:
            mock_settings.return_value.is_development = False
            mock_settings.return_value.require_mfa = False
            result = require_mfa(MagicMock(), mock_credentials)

        assert result["uid"] == "user123"


def _mock_request(tenant_id: str | None = None) -> MagicMock:
    """Create a mock Request with optional X-Tenant-ID header."""
    request = MagicMock()
    request.headers = {"X-Tenant-ID": tenant_id} if tenant_id else {}
    return request


class TestGetCurrentUser:
    """Test user lookup and auto-provisioning."""

    @patch("app.auth.service.verify_firebase_token")
    def test_auto_provisions_allowlisted_user(self, mock_verify: MagicMock) -> None:
        mock_verify.return_value = {
            "uid": "new-user",
            "email": "allowed@example.com",
            "name": "New User",
            "email_verified": True,
            "firebase": {},
        }

        user_repo = InMemoryUserRepository()
        allowlist_repo = InMemoryAllowlistRepository()
        allowlist_repo.add("allowed@example.com", "admin", practice_id="default")
        # Pre-seed mapping so the test exercises the legacy-backfill path
        # (stable id = firebase uid). A separate test covers the
        # fresh-signup case where a UUID is generated.
        identity_repo = _identity_repo_for("new-user")

        with patch("app.auth.service.get_settings") as mock_settings:
            mock_settings.return_value.is_development = True
            mock_settings.return_value.require_mfa = False
            mock_settings.return_value.restrict_signups = True

            decoded = mock_verify.return_value
            user = get_current_user(
                _mock_request(), decoded, user_repo, allowlist_repo, identity_repo
            )

        assert user.id == "new-user"
        assert user.email == "allowed@example.com"
        assert user.status == "approved"

    @patch("app.auth.service.verify_firebase_token")
    def test_an_ungated_signup_is_mapped_to_a_practice(self, mock_verify: MagicMock) -> None:
        """A deployment that does not gate signups still has to produce a
        resolvable identity.

        ``AllowlistRepository.add`` writes the grant and the mapping together, so
        an allowlisted email always resolves. With ``restrict_signups`` off there
        is no such call, and the auto-provision path used to create the platform
        user and nothing else. While resolution could be skipped that was
        invisible; now it means the user signs up successfully and then gets
        NO_PRACTICE on every request (PABLO-2g6.1).
        """
        mock_verify.return_value = {
            "uid": "ungated-user",
            "email": "Ungated@Example.com",
            "name": "Ungated User",
            "email_verified": True,
            "firebase": {},
        }

        user_repo = InMemoryUserRepository()
        allowlist_repo = InMemoryAllowlistRepository()
        identity_repo = _identity_repo_for("ungated-user")
        mapped: list[tuple[str, str]] = []

        with (
            patch("app.auth.service.get_settings") as mock_settings,
            patch("app.auth.service._ensure_tenant_mapping") as mock_map,
        ):
            mock_settings.return_value.is_development = True
            mock_settings.return_value.require_mfa = False
            mock_settings.return_value.restrict_signups = False
            mock_map.side_effect = lambda email: mapped.append(("mapped", email))

            get_current_user(
                _mock_request(),
                mock_verify.return_value,
                user_repo,
                allowlist_repo,
                identity_repo,
            )

        assert mapped, (
            "an ungated signup created a user with no practice mapping — it would "
            "get NO_PRACTICE on every request"
        )
        # Normalisation is the mapping's job, not the caller's; the helper lowers
        # it. What matters here is that the address it was handed is the one that
        # signed in.
        assert mapped[0][1].lower() == "ungated@example.com"

    @patch("app.auth.service.verify_firebase_token")
    def test_rejects_non_allowlisted_user(self, mock_verify: MagicMock) -> None:
        mock_verify.return_value = {
            "uid": "blocked-user",
            "email": "notallowed@example.com",
            "email_verified": True,
            "firebase": {},
        }

        user_repo = InMemoryUserRepository()
        allowlist_repo = InMemoryAllowlistRepository()
        identity_repo = _identity_repo_for()

        with (
            patch("app.auth.service.get_settings") as mock_settings,
            patch("app.auth.service._email_has_tenant_mapping", return_value=False),
        ):
            mock_settings.return_value.is_development = False
            mock_settings.return_value.require_mfa = False
            mock_settings.return_value.restrict_signups = True

            decoded = mock_verify.return_value
            with pytest.raises(HTTPException) as exc_info:
                get_current_user(_mock_request(), decoded, user_repo, allowlist_repo, identity_repo)

        assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
        assert exc_info.value.detail["error"]["code"] == "SIGNUP_NOT_ALLOWED"  # type: ignore[index]
        # Allowlist gate keeps rejected users out of the mapping table
        assert identity_repo.get_user_id("firebase", "blocked-user") is None

    @patch("app.auth.service.verify_firebase_token")
    def test_allows_provisioned_tenant_without_explicit_allowlist(
        self, mock_verify: MagicMock
    ) -> None:
        """A user with an EmailTenantMappingRow but no allowed_emails row passes.

        A provisioned tenant's own address is allowed in without an explicit
        allowlist row, so a practice that signs up can use the app.
        """
        mock_verify.return_value = {
            "uid": "self-serve-user",
            "email": "owner@newpractice.com",
            "email_verified": True,
            "firebase": {},
        }

        user_repo = InMemoryUserRepository()
        allowlist_repo = InMemoryAllowlistRepository()  # no entry
        identity_repo = _identity_repo_for()

        with (
            patch("app.auth.service.get_settings") as mock_settings,
            patch(
                "app.auth.service._email_has_tenant_mapping", return_value=True
            ) as mock_tenant_lookup,
        ):
            mock_settings.return_value.is_development = False
            mock_settings.return_value.require_mfa = False
            mock_settings.return_value.restrict_signups = True

            decoded = mock_verify.return_value
            user = get_current_user(
                _mock_request(), decoded, user_repo, allowlist_repo, identity_repo
            )

        assert user.email == "owner@newpractice.com"
        assert user.status == "approved"
        mock_tenant_lookup.assert_called_once_with("owner@newpractice.com")

    @patch("app.auth.service.verify_firebase_token")
    def test_provisioned_tenant_does_not_vouch_for_an_unverified_email(
        self, mock_verify: MagicMock
    ) -> None:
        """The mapping row exists before the invitee has an account, so it can
        only stand in for an allowlist entry once the issuer has confirmed the
        person controls the address. Until then the mapping is not consulted
        and the sign-in is refused like any other non-allowlisted one."""
        mock_verify.return_value = {
            "uid": "squatter",
            "email": "owner@newpractice.com",
            "email_verified": False,
            "firebase": {},
        }
        identity_repo = _identity_repo_for()

        with (
            patch("app.auth.service.get_settings") as mock_settings,
            patch("app.auth.service._email_has_tenant_mapping") as mock_tenant_lookup,
        ):
            mock_settings.return_value.is_development = False
            mock_settings.return_value.require_mfa = False
            mock_settings.return_value.restrict_signups = True
            mock_settings.return_value.is_prod_project = True
            mock_settings.return_value.reserved_test_identities_honoured = False
            with pytest.raises(HTTPException) as exc_info:
                get_current_user(
                    _mock_request(),
                    mock_verify.return_value,
                    InMemoryUserRepository(),
                    InMemoryAllowlistRepository(),
                    identity_repo,
                )

        assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
        mock_tenant_lookup.assert_not_called()
        assert identity_repo.get_user_id("firebase", "squatter") is None

    @staticmethod
    def _sign_in_restricted(
        decoded: dict[str, Any], identity_repo: InMemoryIdentityRepository
    ) -> tuple[User, MagicMock]:
        with (
            patch("app.auth.service.get_settings") as mock_settings,
            patch("app.auth.service._email_has_tenant_mapping", return_value=False),
            patch("app.auth.service._ensure_tenant_mapping") as mock_map,
        ):
            mock_settings.return_value.is_development = False
            mock_settings.return_value.require_mfa = False
            mock_settings.return_value.restrict_signups = True
            mock_settings.return_value.reserved_test_identities_honoured = False
            user = get_current_user(
                _mock_request(),
                decoded,
                InMemoryUserRepository(),
                InMemoryAllowlistRepository(),
                identity_repo,
            )
        return user, mock_map

    def test_an_invited_address_signs_up_where_signups_are_restricted(
        self, open_invite: MagicMock
    ) -> None:
        """An open invitation lets its verified address create an account, and
        leaves it unmapped so redeeming the invitation can place it."""
        open_invite.return_value = True
        identity_repo = _identity_repo_for()
        decoded = {
            "uid": "invitee",
            "email": "Invitee@Example.com",
            "email_verified": True,
            "firebase": {},
        }

        user, mock_map = self._sign_in_restricted(decoded, identity_repo)

        assert user.email == "invitee@example.com"
        assert user.status == "approved"
        open_invite.assert_called_once_with("invitee@example.com")
        mock_map.assert_not_called()
        assert identity_repo.get_user_id("firebase", "invitee") == user.id

    def test_without_an_invitation_the_address_is_still_refused(
        self, open_invite: MagicMock
    ) -> None:
        identity_repo = _identity_repo_for()
        decoded = {
            "uid": "stranger",
            "email": "stranger@example.com",
            "email_verified": True,
            "firebase": {},
        }

        with pytest.raises(HTTPException) as exc_info:
            self._sign_in_restricted(decoded, identity_repo)

        assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
        assert exc_info.value.detail["error"]["code"] == "SIGNUP_NOT_ALLOWED"  # type: ignore[index]
        open_invite.assert_called_once_with("stranger@example.com")
        assert identity_repo.get_user_id("firebase", "stranger") is None

    def test_an_invitation_does_not_vouch_for_an_unverified_address(
        self, open_invite: MagicMock
    ) -> None:
        open_invite.return_value = True
        identity_repo = _identity_repo_for()
        decoded = {
            "uid": "squatter",
            "email": "invitee@example.com",
            "email_verified": False,
            "firebase": {},
        }

        with pytest.raises(HTTPException) as exc_info:
            self._sign_in_restricted(decoded, identity_repo)

        assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
        open_invite.assert_not_called()
        assert identity_repo.get_user_id("firebase", "squatter") is None

    @patch("app.auth.service.verify_firebase_token")
    def test_an_invited_address_is_not_mapped_where_signups_are_open(
        self, mock_verify: MagicMock, open_invite: MagicMock
    ) -> None:
        """Mapped onto the deployment's own practice, the redeem would refuse it
        as already in one."""
        open_invite.return_value = True
        mock_verify.return_value = {
            "uid": "open-invitee",
            "email": "invitee@example.com",
            "email_verified": True,
            "firebase": {},
        }

        with (
            patch("app.auth.service.get_settings") as mock_settings,
            patch("app.auth.service._email_has_tenant_mapping", return_value=False),
            patch("app.auth.service._ensure_tenant_mapping") as mock_map,
        ):
            mock_settings.return_value.is_development = True
            mock_settings.return_value.require_mfa = False
            mock_settings.return_value.restrict_signups = False
            user = get_current_user(
                _mock_request(),
                mock_verify.return_value,
                InMemoryUserRepository(),
                InMemoryAllowlistRepository(),
                _identity_repo_for(),
            )

        assert user.email == "invitee@example.com"
        mock_map.assert_not_called()

    @patch("app.auth.service.verify_firebase_token")
    def test_allows_e2e_prefixed_user_without_allowlist(self, mock_verify: MagicMock) -> None:
        """Reserved e2etest-<8hex>@pablo.health prefix bypasses the allowlist.

        Mirrors the existing pentest bypass. Used by a downstream e2e
        Cloud Run Job so the test runner doesn't need write access to
        platform.allowed_emails.
        """
        mock_verify.return_value = {
            "uid": "e2e-user",
            "email": "e2etest-deadbeef@pablo.health",
            "firebase": {},
        }

        user_repo = InMemoryUserRepository()
        allowlist_repo = InMemoryAllowlistRepository()  # no entry
        identity_repo = _identity_repo_for()

        with (
            patch("app.auth.service.get_settings") as mock_settings,
            patch("app.auth.service._email_has_tenant_mapping", return_value=False),
        ):
            mock_settings.return_value.is_development = False
            mock_settings.return_value.require_mfa = False
            mock_settings.return_value.restrict_signups = True
            mock_settings.return_value.is_prod_project = False
            mock_settings.return_value.reserved_test_identities_honoured = True

            decoded = mock_verify.return_value
            user = get_current_user(
                _mock_request(), decoded, user_repo, allowlist_repo, identity_repo
            )

        assert user.email == "e2etest-deadbeef@pablo.health"
        assert user.status == "approved"

    @patch("app.auth.service.verify_firebase_token")
    def test_rejects_malformed_e2e_prefix(self, mock_verify: MagicMock) -> None:
        """Only the exact e2etest-<8hex>@pablo.health pattern bypasses.

        Adjacent variants (wrong hex length, wrong domain, prefix
        in the middle) still hit the allowlist gate. Prevents a real
        user from accidentally matching by claiming an e2etest-ish email.
        """
        # Uppercase isn't tested here — _extract_email() lowercases first,
        # so DEADBEEF would correctly match (and that's intentional; emails
        # are case-insensitive). See test_e2e_prefix_matches_case_insensitively
        # below for the positive uppercase case.
        for email in (
            "e2etest-deadbee@pablo.health",  # 7 hex
            "e2etest-deadbeef0@pablo.health",  # 9 hex
            "e2etest-deadxxxx@pablo.health",  # non-hex
            "e2etest-deadbeef@example.com",  # wrong domain
            "real-e2etest-deadbeef@pablo.health",  # prefix not at start
        ):
            mock_verify.return_value = {
                "uid": f"fake-{email}",
                "email": email,
                "email_verified": True,
                "firebase": {},
            }

            with (
                patch("app.auth.service.get_settings") as mock_settings,
                patch("app.auth.service._email_has_tenant_mapping", return_value=False),
            ):
                mock_settings.return_value.is_development = False
                mock_settings.return_value.require_mfa = False
                mock_settings.return_value.restrict_signups = True
                mock_settings.return_value.is_prod_project = False
                mock_settings.return_value.reserved_test_identities_honoured = True

                with pytest.raises(HTTPException) as exc_info:
                    get_current_user(
                        _mock_request(),
                        mock_verify.return_value,
                        InMemoryUserRepository(),
                        InMemoryAllowlistRepository(),
                        _identity_repo_for(),
                    )

            assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN, (
                f"{email!r} unexpectedly allowed"
            )

    @pytest.mark.parametrize("restrict_signups", [True, False])
    @pytest.mark.parametrize(
        "email", ["e2etest-deadbeef@pablo.health", "pentestuser-cafebabe@pablo.health"]
    )
    def test_an_unmapped_reserved_address_is_not_mapped_to_the_default_practice(
        self, email: str, restrict_signups: bool
    ) -> None:
        """Its practice is the one the test-tenant service provisions, which
        writes the mapping before the first sign-in. One with no mapping had
        its practice deprovisioned; mapping it onto the deployment's practice
        would put a test identity there (and claim a membership under it)."""
        decoded = {"uid": "reserved", "email": email, "email_verified": True, "firebase": {}}
        user_repo = InMemoryUserRepository()

        with (
            patch("app.auth.service.get_settings") as mock_settings,
            patch("app.auth.service._email_has_tenant_mapping", return_value=False),
            patch("app.auth.service._ensure_tenant_mapping") as mock_map,
        ):
            mock_settings.return_value.require_mfa = False
            mock_settings.return_value.restrict_signups = restrict_signups
            mock_settings.return_value.is_prod_project = False
            mock_settings.return_value.reserved_test_identities_honoured = True

            user = get_current_user(
                _mock_request(),
                decoded,
                user_repo,
                InMemoryAllowlistRepository(),
                _identity_repo_for(),
            )

        assert user.email == email
        mock_map.assert_not_called()

    @patch("app.auth.service.verify_firebase_token")
    def test_e2e_prefix_matches_case_insensitively(self, mock_verify: MagicMock) -> None:
        """_extract_email lowercases before regex match — uppercase passes."""
        mock_verify.return_value = {
            "uid": "e2e-upper",
            "email": "E2EtEsT-DEADBEEF@pablo.health",
            "firebase": {},
        }

        with (
            patch("app.auth.service.get_settings") as mock_settings,
            patch("app.auth.service._email_has_tenant_mapping", return_value=False),
        ):
            mock_settings.return_value.is_development = False
            mock_settings.return_value.require_mfa = False
            mock_settings.return_value.restrict_signups = True
            mock_settings.return_value.is_prod_project = False
            mock_settings.return_value.reserved_test_identities_honoured = True

            user = get_current_user(
                _mock_request(),
                mock_verify.return_value,
                InMemoryUserRepository(),
                InMemoryAllowlistRepository(),
                _identity_repo_for(),
            )

        # _extract_email lowercased the stored email
        assert user.email == "e2etest-deadbeef@pablo.health"

    @patch("app.auth.service.verify_firebase_token")
    def test_e2e_prefix_rejected_in_prod(self, mock_verify: MagicMock) -> None:
        mock_verify.return_value = {
            "uid": "e2e-prod",
            "email": "e2etest-deadbeef@pablo.health",
            "email_verified": True,
            "firebase": {},
        }

        with (
            patch("app.auth.service.get_settings") as mock_settings,
            patch("app.auth.service._email_has_tenant_mapping", return_value=False),
        ):
            mock_settings.return_value.is_development = False
            mock_settings.return_value.require_mfa = False
            mock_settings.return_value.restrict_signups = True
            mock_settings.return_value.is_prod_project = True
            mock_settings.return_value.reserved_test_identities_honoured = False

            with pytest.raises(HTTPException) as exc_info:
                get_current_user(
                    _mock_request(),
                    mock_verify.return_value,
                    InMemoryUserRepository(),
                    InMemoryAllowlistRepository(),
                    _identity_repo_for(),
                )

        assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
        assert exc_info.value.detail["error"]["code"] == "SIGNUP_NOT_ALLOWED"  # type: ignore[index]

    @patch("app.auth.service.verify_firebase_token")
    def test_pentestuser_prefix_rejected_in_prod(self, mock_verify: MagicMock) -> None:
        mock_verify.return_value = {
            "uid": "pentest-prod",
            "email": "pentestuser-cafebabe@pablo.health",
            "email_verified": True,
            "firebase": {},
        }

        with (
            patch("app.auth.service.get_settings") as mock_settings,
            patch("app.auth.service._email_has_tenant_mapping", return_value=False),
        ):
            mock_settings.return_value.is_development = False
            mock_settings.return_value.require_mfa = False
            mock_settings.return_value.restrict_signups = True
            mock_settings.return_value.is_prod_project = True
            mock_settings.return_value.reserved_test_identities_honoured = False

            with pytest.raises(HTTPException) as exc_info:
                get_current_user(
                    _mock_request(),
                    mock_verify.return_value,
                    InMemoryUserRepository(),
                    InMemoryAllowlistRepository(),
                    _identity_repo_for(),
                )

        assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
        assert exc_info.value.detail["error"]["code"] == "SIGNUP_NOT_ALLOWED"  # type: ignore[index]

    def test_an_unverified_email_is_refused_before_the_allowlist_or_any_write(self) -> None:
        """Allowlisted or not, an address the issuer has not verified identifies
        nobody: no allowlist or mapping lookup, no identity link, no user row."""
        decoded = {"uid": "unverified", "email": "invited@example.com", "firebase": {}}
        user_repo = InMemoryUserRepository()
        allowlist_repo = MagicMock(wraps=InMemoryAllowlistRepository())
        identity_repo = _identity_repo_for()

        with (
            patch("app.auth.service.get_settings") as mock_settings,
            patch("app.auth.service._email_has_tenant_mapping") as mock_mapping,
            patch("app.auth.service._ensure_tenant_mapping") as mock_map,
        ):
            mock_settings.return_value.restrict_signups = True
            mock_settings.return_value.is_prod_project = True
            mock_settings.return_value.reserved_test_identities_honoured = False
            with pytest.raises(HTTPException) as exc_info:
                get_current_user(_mock_request(), decoded, user_repo, allowlist_repo, identity_repo)

        assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
        assert exc_info.value.detail["error"]["code"] == "EMAIL_NOT_VERIFIED"  # type: ignore[index]
        allowlist_repo.is_allowed.assert_not_called()
        mock_mapping.assert_not_called()
        mock_map.assert_not_called()
        assert identity_repo.get_user_id("firebase", "unverified") is None
        assert user_repo.get_by_email("invited@example.com") is None

    def test_an_existing_user_with_an_unverified_email_is_refused(self) -> None:
        user_repo = InMemoryUserRepository()
        user_repo.update(
            User(
                id="existing",
                email="existing@example.com",
                name="Existing",
                created_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
            )
        )
        decoded = {"uid": "existing", "email": "existing@example.com", "firebase": {}}

        with patch("app.auth.service.get_settings") as mock_settings:
            mock_settings.return_value.is_prod_project = True
            mock_settings.return_value.reserved_test_identities_honoured = False
            with pytest.raises(HTTPException) as exc_info:
                get_current_user(
                    _mock_request(),
                    decoded,
                    user_repo,
                    InMemoryAllowlistRepository(),
                    _identity_repo_for("existing"),
                )

        assert exc_info.value.detail["error"]["code"] == "EMAIL_NOT_VERIFIED"  # type: ignore[index]

    def test_an_unverified_reserved_test_address_is_refused_in_prod(self) -> None:
        decoded = {"uid": "e2e-prod", "email": "e2etest-deadbeef@pablo.health", "firebase": {}}

        with patch("app.auth.service.get_settings") as mock_settings:
            mock_settings.return_value.restrict_signups = True
            mock_settings.return_value.is_prod_project = True
            mock_settings.return_value.reserved_test_identities_honoured = False
            with pytest.raises(HTTPException) as exc_info:
                get_current_user(
                    _mock_request(),
                    decoded,
                    InMemoryUserRepository(),
                    InMemoryAllowlistRepository(),
                    _identity_repo_for(),
                )

        assert exc_info.value.detail["error"]["code"] == "EMAIL_NOT_VERIFIED"  # type: ignore[index]

    def test_an_unverified_reserved_test_address_is_refused_unless_asked_for(self) -> None:
        """A self-hosted project is not named like production, so the project
        name alone must not switch the reserved addresses on."""
        decoded = {"uid": "e2e-selfhost", "email": "e2etest-deadbeef@pablo.health", "firebase": {}}

        with patch("app.auth.service.get_settings") as mock_settings:
            mock_settings.return_value.restrict_signups = True
            mock_settings.return_value.is_prod_project = False
            mock_settings.return_value.reserved_test_identities_honoured = False
            with pytest.raises(HTTPException) as exc_info:
                get_current_user(
                    _mock_request(),
                    decoded,
                    InMemoryUserRepository(),
                    InMemoryAllowlistRepository(),
                    _identity_repo_for(),
                )

        assert exc_info.value.detail["error"]["code"] == "EMAIL_NOT_VERIFIED"  # type: ignore[index]

    def test_a_reserved_test_address_meets_the_allowlist_unless_asked_for(self) -> None:
        decoded = {
            "uid": "e2e-selfhost",
            "email": "e2etest-deadbeef@pablo.health",
            "email_verified": True,
            "firebase": {},
        }
        user_repo = InMemoryUserRepository()

        with (
            patch("app.auth.service.get_settings") as mock_settings,
            patch("app.auth.service._email_has_tenant_mapping", return_value=False),
        ):
            mock_settings.return_value.restrict_signups = True
            mock_settings.return_value.is_prod_project = False
            mock_settings.return_value.reserved_test_identities_honoured = False
            with pytest.raises(HTTPException) as exc_info:
                get_current_user(
                    _mock_request(),
                    decoded,
                    user_repo,
                    InMemoryAllowlistRepository(),
                    _identity_repo_for(),
                )

        assert exc_info.value.status_code == 403
        assert user_repo.get_by_email("e2etest-deadbeef@pablo.health") is None

    def test_an_email_looked_up_from_the_provider_must_be_verified_too(self) -> None:
        """A token without an email falls back to the provider's user record;
        that address is held to the same rule."""
        decoded = {"uid": "no-email-claim", "firebase": {}}
        identity_repo = _identity_repo_for()

        with (
            patch("app.auth.service.get_settings") as mock_settings,
            patch("app.auth.service.firebase_auth.get_user") as mock_get_user,
        ):
            mock_settings.return_value.restrict_signups = False
            mock_settings.return_value.is_prod_project = True
            mock_settings.return_value.reserved_test_identities_honoured = False
            mock_get_user.return_value = MagicMock(email="typed@example.com", email_verified=False)
            with pytest.raises(HTTPException) as exc_info:
                get_current_user(
                    _mock_request(),
                    decoded,
                    InMemoryUserRepository(),
                    InMemoryAllowlistRepository(),
                    identity_repo,
                )

        assert exc_info.value.detail["error"]["code"] == "EMAIL_NOT_VERIFIED"  # type: ignore[index]
        assert identity_repo.get_user_id("firebase", "no-email-claim") is None

    def test_rejects_disabled_user(self) -> None:
        user_repo = InMemoryUserRepository()
        allowlist_repo = InMemoryAllowlistRepository()
        identity_repo = _identity_repo_for("disabled-user")

        disabled_user = User(
            id="disabled-user",
            email="disabled@example.com",
            name="Disabled User",
            created_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
            status="disabled",
        )
        user_repo.update(disabled_user)

        decoded = {
            "uid": "disabled-user",
            "email": "disabled@example.com",
            "email_verified": True,
            "firebase": {},
        }

        with patch("app.auth.service.get_settings") as mock_settings:
            mock_settings.return_value.restrict_signups = False

            with pytest.raises(HTTPException) as exc_info:
                get_current_user(_mock_request(), decoded, user_repo, allowlist_repo, identity_repo)

        assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
        assert exc_info.value.detail["error"]["code"] == "USER_DISABLED"  # type: ignore[index]

    def test_existing_user_without_status_defaults_approved(self) -> None:
        """Existing records without status field default to approved."""
        data = {
            "id": "legacy-user",
            "email": "legacy@example.com",
            "name": "Legacy User",
            "created_at": "2024-01-01T00:00:00Z",
        }
        user = User.from_dict(data)
        assert user.status == "approved"


class TestTenantContext:
    """Test TenantContext data class."""

    def test_single_tenant_defaults(self) -> None:
        ctx = TenantContext(user_id="user123")
        assert ctx.user_id == "user123"
        assert ctx.practice_id is None
        assert ctx.practice_schema is None

    def test_practice_context(self) -> None:
        ctx = TenantContext(
            user_id="user123",
            practice_id="practice-a1b2c3",
            practice_schema="practice_a1b2c3",
        )
        assert ctx.practice_id == "practice-a1b2c3"
        assert ctx.practice_schema == "practice_a1b2c3"

    def test_frozen(self) -> None:
        ctx = TenantContext(user_id="user123")
        with pytest.raises(AttributeError):
            ctx.user_id = "other"  # type: ignore[misc]


class TestTokenVerificationWithTenantClaims:
    """Verify that tokens with legacy tenant claims still work.

    Even though tenant-scoped verification is removed, tokens may still
    contain firebase.tenant claims. These tests confirm that MFA and
    user ID extraction still work correctly with such tokens.
    """

    def test_mfa_works_with_tenant_claim(self) -> None:
        """MFA enforcement works identically for tenant-scoped tokens."""
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "tenant-mfa-token"

        with patch("app.auth.service.verify_firebase_token") as mock_verify:
            mock_verify.return_value = {
                "uid": "user123",
                "firebase": {
                    "tenant": "practice-a1b2c3",
                    "sign_in_second_factor": "totp",
                },
            }
            with patch("app.auth.service.get_settings") as mock_settings:
                mock_settings.return_value.is_development = False
                mock_settings.return_value.require_mfa = True
                result = require_mfa(MagicMock(), mock_credentials)

        assert result["firebase"]["tenant"] == "practice-a1b2c3"
        assert result["firebase"]["sign_in_second_factor"] == "totp"

    def test_mfa_rejects_tenant_token_without_second_factor(self) -> None:
        """Tenant-scoped token without MFA is rejected when MFA is required."""
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "tenant-no-mfa-token"

        with patch("app.auth.service.verify_firebase_token") as mock_verify:
            mock_verify.return_value = {
                "uid": "user123",
                "firebase": {
                    "tenant": "practice-a1b2c3",
                },
            }
            with patch("app.auth.service.get_settings") as mock_settings:
                mock_settings.return_value.is_development = False
                mock_settings.return_value.require_mfa = True
                with pytest.raises(HTTPException) as exc_info:
                    require_mfa(MagicMock(), mock_credentials)

        assert exc_info.value.detail["error"]["code"] == "MFA_REQUIRED"  # type: ignore[index]

    def test_user_id_extraction_from_tenant_token(self) -> None:
        """get_current_user_id works with tenant-scoped tokens."""
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "tenant-token"

        with patch("app.auth.service.verify_firebase_token") as mock_verify:
            mock_verify.return_value = {
                "uid": "user123",
                "firebase": {"tenant": "practice-a1b2c3"},
            }
            user_id = get_current_user_id(
                MagicMock(), mock_credentials, _identity_repo_for("user123")
            )

        assert user_id == "user123"


class TestGetTenantContext:
    """Test the get_tenant_context FastAPI dependency.

    The context resolves via _resolve_practice (Postgres lookup).
    """

    def test_resolves_practice_from_email(self) -> None:
        """Email resolved to practice via Postgres lookup."""
        decoded = {
            "uid": "user123",
            "email": "dr@example.com",
            "email_verified": True,
            "firebase": {},
        }

        with (
            patch("app.auth.service.get_settings"),
            patch(
                "app.auth.service._resolve_practice",
                return_value=("practice-abc", "practice_abc"),
            ),
            # The post-resolve provisioning_status gate (THERAPY-da7t)
            # queries platform.practices via a fresh standalone session;
            # this unit test mocks the upstream resolver and has no real
            # platform row to find, so skip the gate here. Integration
            # tests exercise the gate end-to-end.
            patch("app.auth.service._await_provisioning_ready"),
            # Recording the practice's owner is a registry write against a
            # real platform row, which this suite has none of. Its rules are
            # proved in tests_integration/database/test_practice_owner_db.py;
            # what belongs here is that the resolve path calls it at all,
            # which the test below asserts.
            patch("app.db.practice_owner.record_owner_on_sign_in"),
        ):
            pass

            # Set request-scoped DB session (normally done by middleware)
            mock_session = MagicMock()
            token = _request_session.set(mock_session)
            user_id_token = _current_user_id.set(None)
            try:
                ctx = get_tenant_context(
                    _mock_request(),
                    decoded,
                    InMemoryUserRepository(),
                    _identity_repo_for("user123"),
                )

                # Returning the right TenantContext is not enough — the
                # function must actually ARM RLS, or queries silently return
                # zero rows under row-level security. Assert the side effects,
                # so a regression that drops the RLS-arming arm fails loudly.
                # 1. set_current_user_id stashed the id in the ContextVar the
                #    after_begin listener re-arms the GUC from on each txn.
                assert _current_user_id.get() == "user123"
                # 2. The app.current_user_id GUC was set on the live session.
                guc_calls = [
                    ex
                    for ex in mock_session.execute.call_args_list
                    if "set_config" in str(ex.args[0]) and "app.current_user_id" in str(ex.args[0])
                ]
                assert guc_calls, "get_tenant_context did not arm the RLS GUC"
                assert guc_calls[0].args[1] == {"uid": "user123"}
            finally:
                _request_session.reset(token)
                _current_user_id.reset(user_id_token)

        assert ctx == TenantContext(
            user_id="user123",
            practice_id="practice-abc",
            practice_schema="practice_abc",
        )

    def test_records_the_practice_owner_while_resolving(self) -> None:
        """Resolving an account to a practice is where the owner gets recorded.

        A practice is registered under an email before anyone has signed in, so
        this is the first moment both halves are in hand. Without the call the
        column stays empty for the practice's whole life and every self-booking
        route refuses — a failure with no symptom on this path at all, which is
        why the wiring is asserted here rather than left to the integration
        suite that proves the write itself.
        """
        decoded = {
            "uid": "user123",
            "email": "Dr@Example.com",
            "email_verified": True,
            "firebase": {},
        }

        with (
            patch("app.auth.service.get_settings"),
            patch(
                "app.auth.service._resolve_practice",
                return_value=("practice-abc", "practice_abc"),
            ),
            patch("app.auth.service._await_provisioning_ready"),
            patch("app.db.practice_owner.record_owner_on_sign_in") as record,
        ):
            token = _request_session.set(MagicMock())
            user_id_token = _current_user_id.set(None)
            try:
                get_tenant_context(
                    _mock_request(),
                    decoded,
                    InMemoryUserRepository(),
                    _identity_repo_for("user123"),
                )
            finally:
                _request_session.reset(token)
                _current_user_id.reset(user_id_token)

        # The normalized address, because that is what the registry is matched
        # on, and the practice the account actually resolved to.
        record.assert_called_once_with("practice-abc", "dr@example.com", "user123")

    def test_records_the_owner_once_the_identity_row_exists_and_not_before(self) -> None:
        """A first authenticated request can get here before the account has an
        identity row, and the resolve then falls back to the provider's subject
        id. That is not an account id, and ``owner_user_id`` is a uuid column:
        the request is served under the fallback and nothing is recorded, rather
        than the cast failing the whole request. The next request, with the row
        in place, records the owner.
        """
        decoded = {
            "uid": "user123",
            "email": "dr@example.com",
            "email_verified": True,
            "firebase": {},
        }
        account_id = "0b8f3c2e-5d6a-4c1b-9e7f-2a3b4c5d6e7f"
        identity_repo = _identity_repo_for()

        with (
            patch("app.auth.service.get_settings"),
            patch(
                "app.auth.service._resolve_practice",
                return_value=("practice-abc", "practice_abc"),
            ),
            patch("app.auth.service._await_provisioning_ready"),
            patch("app.db.practice_owner.record_owner_on_sign_in") as record,
        ):
            token = _request_session.set(MagicMock())
            user_id_token = _current_user_id.set(None)
            try:
                first = get_tenant_context(
                    _mock_request(), decoded, InMemoryUserRepository(), identity_repo
                )
                record.assert_not_called()
                assert first.user_id == "user123"

                identity_repo.link("firebase", "user123", account_id)
                second = get_tenant_context(
                    _mock_request(), decoded, InMemoryUserRepository(), identity_repo
                )
            finally:
                _request_session.reset(token)
                _current_user_id.reset(user_id_token)

        record.assert_called_once_with("practice-abc", "dr@example.com", account_id)
        assert second.user_id == account_id

    def test_does_not_record_an_owner_without_a_practice(self) -> None:
        """No practice resolved, nothing to own."""
        decoded = {
            "uid": "admin-uid",
            "email": "admin@pablo.health",
            "email_verified": True,
            "firebase": {},
        }
        user_repo = InMemoryUserRepository()
        user_repo.update(
            User(
                id="admin-uid",
                email="admin@pablo.health",
                name="Admin",
                created_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
                is_platform_admin=True,
            )
        )

        with (
            patch("app.auth.service.get_settings"),
            patch("app.auth.service._resolve_practice", return_value=None),
            patch("app.db.practice_owner.record_owner_on_sign_in") as record,
        ):
            get_tenant_context(_mock_request(), decoded, user_repo, _identity_repo_for("admin-uid"))

        record.assert_not_called()

    def test_admin_without_practice_gets_default_context(self) -> None:
        """Platform admin with no practice mapping gets admin-only access."""
        decoded = {
            "uid": "admin-uid",
            "email": "admin@pablo.health",
            "email_verified": True,
            "firebase": {},
        }
        user_repo = InMemoryUserRepository()
        admin_user = User(
            id="admin-uid",
            email="admin@pablo.health",
            name="Admin",
            created_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
            is_platform_admin=True,
        )
        user_repo.update(admin_user)

        with (
            patch("app.auth.service.get_settings"),
            patch("app.auth.service._resolve_practice", return_value=None),
        ):
            pass

            ctx = get_tenant_context(
                _mock_request(), decoded, user_repo, _identity_repo_for("admin-uid")
            )

        assert ctx == TenantContext(user_id="admin-uid")

    def test_rejects_non_admin_without_practice(self) -> None:
        """Non-admin user with no practice mapping is rejected."""
        decoded = {
            "uid": "user123",
            "email": "user@example.com",
            "email_verified": True,
            "firebase": {},
        }
        user_repo = InMemoryUserRepository()
        regular_user = User(
            id="user123",
            email="user@example.com",
            name="User",
            created_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"),
        )
        user_repo.update(regular_user)

        with (
            patch("app.auth.service.get_settings"),
            patch("app.auth.service._resolve_practice", return_value=None),
        ):
            pass

            with pytest.raises(HTTPException) as exc_info:
                get_tenant_context(
                    _mock_request(), decoded, user_repo, _identity_repo_for("user123")
                )

        assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
        assert exc_info.value.detail["error"]["code"] == "NO_PRACTICE"  # type: ignore[index]

    def test_rejects_unknown_user_without_practice(self) -> None:
        """Unknown user (not in repo) with no practice mapping is rejected."""
        decoded = {
            "uid": "unknown",
            "email": "unknown@example.com",
            "email_verified": True,
            "firebase": {},
        }

        with (
            patch("app.auth.service.get_settings"),
            patch("app.auth.service._resolve_practice", return_value=None),
        ):
            pass

            with pytest.raises(HTTPException) as exc_info:
                get_tenant_context(
                    _mock_request(),
                    decoded,
                    InMemoryUserRepository(),
                    _identity_repo_for(),
                )

        assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
        assert exc_info.value.detail["error"]["code"] == "NO_PRACTICE"  # type: ignore[index]

    def test_rejects_an_unverified_email_before_looking_it_up(self) -> None:
        """An invited address is mapped to its practice before the invitee has
        an account, and anyone can register a password account for it. Until
        the issuer confirms the person controls the address, the token gets a
        403 and the mapping is never consulted."""
        decoded = {
            "uid": "squatter",
            "email": "invited@example.com",
            "email_verified": False,
            "firebase": {},
        }

        with (
            patch("app.auth.service.get_settings"),
            patch("app.auth.service._resolve_practice") as resolve,
            patch("app.db.practice_owner.record_owner_on_sign_in") as record,
            pytest.raises(HTTPException) as exc_info,
        ):
            get_tenant_context(
                _mock_request(), decoded, InMemoryUserRepository(), _identity_repo_for("squatter")
            )

        assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
        assert exc_info.value.detail["error"]["code"] == "EMAIL_NOT_VERIFIED"  # type: ignore[index]
        resolve.assert_not_called()
        record.assert_not_called()

    def test_treats_a_missing_email_verified_claim_as_unverified(self) -> None:
        """An issuer that makes no assertion about the address has not verified
        it: a token without the claim is refused the same way."""
        decoded = {"uid": "user123", "email": "dr@example.com", "firebase": {}}

        with (
            patch("app.auth.service.get_settings"),
            patch("app.auth.service._resolve_practice") as resolve,
            pytest.raises(HTTPException) as exc_info,
        ):
            get_tenant_context(
                _mock_request(), decoded, InMemoryUserRepository(), _identity_repo_for("user123")
            )

        assert exc_info.value.detail["error"]["code"] == "EMAIL_NOT_VERIFIED"  # type: ignore[index]
        resolve.assert_not_called()

    def test_rejects_missing_uid(self) -> None:
        """Token without uid is rejected."""
        decoded = {"email": "dr@example.com", "firebase": {}}

        with patch("app.auth.service.get_settings"):
            pass

            with pytest.raises(HTTPException) as exc_info:
                get_tenant_context(
                    _mock_request(),
                    decoded,
                    InMemoryUserRepository(),
                    _identity_repo_for(),
                )

        assert exc_info.value.status_code == status.HTTP_401_UNAUTHORIZED
        assert exc_info.value.detail["error"]["code"] == "INVALID_TOKEN"  # type: ignore[index]


class TestUserIdentityMapping:
    """Test the (provider, subject_id) -> user_id indirection.

    The mapping decouples Pablo's storage identity from a single auth
    provider's subject — once user_identities holds the mapping, the
    rest of the system never sees the provider's raw uid.
    """

    @patch("app.auth.service.verify_firebase_token")
    def test_lookup_returns_mapped_pablo_user_id(self, mock_verify: MagicMock) -> None:
        """An existing mapping translates Firebase uid to the Pablo uuid."""
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "token"
        mock_verify.return_value = {"uid": "firebase-uid-abc"}

        identity_repo = InMemoryIdentityRepository()
        identity_repo.link("firebase", "firebase-uid-abc", "uuid-pablo-id-1")

        result = get_current_user_id(MagicMock(), mock_credentials, identity_repo)

        assert result == "uuid-pablo-id-1"

    @patch("app.auth.service.verify_firebase_token")
    def test_legacy_user_falls_back_to_firebase_uid(self, mock_verify: MagicMock) -> None:
        """No mapping → fall back to the Firebase uid (legacy compat).

        Users provisioned before the mapping existed get a backfilled row
        in the migration. Until that runs, lookup-only paths return the
        Firebase uid so existing FK references still resolve.
        """
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "token"
        mock_verify.return_value = {"uid": "legacy-firebase-uid"}

        identity_repo = InMemoryIdentityRepository()  # empty

        result = get_current_user_id(MagicMock(), mock_credentials, identity_repo)

        assert result == "legacy-firebase-uid"
        # Lookup-only path must not mint a mapping for unauthenticated /
        # un-allowlisted users — that's the auto-provision path's job.
        assert identity_repo.get_user_id("firebase", "legacy-firebase-uid") is None

    @patch("app.auth.service.verify_firebase_token")
    def test_auto_provision_creates_mapping_with_new_uuid(self, mock_verify: MagicMock) -> None:
        """First-time sign-up: a fresh UUID is minted and linked."""
        mock_verify.return_value = {
            "uid": "fresh-firebase-uid",
            "email": "fresh@example.com",
            "name": "Fresh User",
            "email_verified": True,
            "firebase": {},
        }
        decoded = mock_verify.return_value

        user_repo = InMemoryUserRepository()
        allowlist_repo = InMemoryAllowlistRepository()
        allowlist_repo.add("fresh@example.com", "admin", practice_id="default")
        identity_repo = InMemoryIdentityRepository()  # empty

        with patch("app.auth.service.get_settings") as mock_settings:
            mock_settings.return_value.is_development = True
            mock_settings.return_value.require_mfa = False
            mock_settings.return_value.restrict_signups = True

            user = get_current_user(
                _mock_request(), decoded, user_repo, allowlist_repo, identity_repo
            )

        mapped = identity_repo.get_user_id("firebase", "fresh-firebase-uid")
        assert mapped is not None
        assert mapped == user.id
        # The stored id is the Pablo uuid, not the Firebase uid
        assert user.id != "fresh-firebase-uid"
        # Sanity: UUID4 string form
        assert len(user.id) == 36
        assert user.id.count("-") == 4

    @patch("app.auth.service.verify_firebase_token")
    def test_resolution_caches_on_request_state(self, mock_verify: MagicMock) -> None:
        """Multiple resolves within one request hit the cache, not the repo."""
        mock_credentials = Mock(spec=HTTPAuthorizationCredentials)
        mock_credentials.credentials = "token"
        mock_verify.return_value = {"uid": "cached-uid"}

        identity_repo = InMemoryIdentityRepository()
        identity_repo.link("firebase", "cached-uid", "pablo-cached-uuid")

        request = MagicMock()
        request.state = SimpleNamespace()
        # First call populates the cache via the repo
        first = get_current_user_id(request, mock_credentials, identity_repo)
        # Mutate the repo: if the second call hit the repo it would now miss
        identity_repo._mappings.clear()
        # Provide a fresh decoded token so verify_firebase_token isn't reused
        request.state.verified_firebase_token_raw = "token"
        request.state.decoded_firebase_token = {"uid": "cached-uid"}
        second = get_current_user_id(request, mock_credentials, identity_repo)

        assert first == second == "pablo-cached-uuid"


class TestIdentityReverseLookup:
    """Unit tests for IdentityRepository.get_subject_id (THERAPY-glzf-2)."""

    def test_returns_subject_id_when_linked(self) -> None:
        repo = InMemoryIdentityRepository()
        repo.link("firebase", "firebase-uid-xyz", "pablo-uuid-1")

        assert repo.get_subject_id("pablo-uuid-1", "firebase") == "firebase-uid-xyz"

    def test_returns_none_when_user_has_no_mapping(self) -> None:
        repo = InMemoryIdentityRepository()  # empty

        assert repo.get_subject_id("pablo-uuid-unknown", "firebase") is None

    def test_filters_by_provider(self) -> None:
        """A user_id linked under provider A must not surface under provider B."""
        repo = InMemoryIdentityRepository()
        repo.link("firebase", "subject-a", "pablo-uuid-1")

        assert repo.get_subject_id("pablo-uuid-1", "firebase") == "subject-a"
        assert repo.get_subject_id("pablo-uuid-1", "google-oauth") is None

    def test_round_trip_with_get_user_id(self) -> None:
        """Forward and reverse lookups agree on the linked pair."""
        repo = InMemoryIdentityRepository()
        repo.link("firebase", "round-trip-subject", "round-trip-user")

        forward = repo.get_user_id("firebase", "round-trip-subject")
        reverse = repo.get_subject_id("round-trip-user", "firebase")

        assert forward == "round-trip-user"
        assert reverse == "round-trip-subject"
