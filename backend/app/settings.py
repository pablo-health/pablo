# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""
Application settings and configuration management.

Uses pydantic-settings for type-safe environment variable handling.
Configuration can be loaded from .env files (local dev) or environment variables (production).

HIPAA Compliance: Manages security settings including TLS enforcement
and environment-specific configurations for PHI protection.
"""

import logging
import re
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, PositiveInt, SecretStr, field_validator, model_validator
from pydantic_settings import SettingsConfigDict

from .reserved_identities import E2E_EMAIL_PATTERN
from .settings_practice_hold import PracticeHoldSettings
from .settings_test_identities import TestIdentitySettings

# Matches -prod, -production, -prod<N> at end of project id. The
# leading `-` prevents substring traps (reproduction, approved).
_PROD_PROJECT_PATTERN = re.compile(r"-prod(?:uction)?\d*$")
_DNS_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class Settings(TestIdentitySettings, PracticeHoldSettings):
    """
    Application configuration settings.

    Loads from environment variables with fallback to .env file for local development.
    All sensitive values (secrets, passwords) use SecretStr to prevent accidental logging.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application Settings
    debug: bool = Field(default=False, description="Enable debug mode")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO",
        description="Logging level",
    )
    # Environment defaults to production for security (fail-safe default)
    # Must explicitly set ENVIRONMENT=development for local development
    environment: Literal["development", "staging", "production"] = Field(
        default="production",
        description="Deployment environment",
    )
    # entrypoint.py reads WEB_CONCURRENCY itself, before anything imports
    # Settings; this field exists so the app can see the worker count too.
    web_concurrency: int = Field(
        default=1,
        ge=1,
        description=(
            "Number of uvicorn worker processes. Leave at 1 on platforms that "
            "add instances under load; raise it on a fixed-size host so one "
            "slow request does not hold up the rest. Above 1, the in-process "
            "background loops (calendar auto-sync, claims pipeline) must be "
            "off, since each worker would run its own copy."
        ),
    )

    # Security Settings - HIPAA TLS Requirements
    # HTTPS is automatically enforced in production/staging, disabled in development
    # 2 years (63072000s) matches the privacy policy commitment and the
    # IETF + browser-vendor recommendation for HSTS-preloaded production sites.
    hsts_max_age: int = Field(
        default=63072000,
        description="HSTS max-age directive in seconds (production only)",
    )
    hsts_include_subdomains: bool = Field(
        default=True,
        description="Include subdomains in HSTS policy",
    )
    hsts_preload: bool = Field(default=True, description="Enable HSTS preload")

    # BAA (Business Associate Agreement) Settings
    require_baa: bool = Field(
        default=False,
        description=(
            "Require BAA acceptance before PHI access. Hosted "
            "deployments set this to True via setup.sh. Self-hosted "
            "defaults to False — the operator signs a BAA directly "
            "with their cloud provider."
        ),
    )

    # MFA (Multi-Factor Authentication) Settings
    require_mfa: bool = Field(
        default=True,
        description=(
            "Require TOTP MFA for all users. "
            "HIPAA §164.312(d) requires strong authentication. "
            "Set to False only for local development."
        ),
    )

    # Server-enforced session idle timeout. The frontend IdleTimeout
    # component handles the warning dialog and proactive logout for
    # active tabs; this setting is the backend safety net that catches
    # stale sessions (tabs restored from bfcache, Safari relaunches,
    # tampered/replayed tokens). Must stay in sync with the IDLE_TIMEOUT_MS
    # constant in frontend/src/components/IdleTimeout.tsx.
    idle_timeout_seconds: int = Field(
        default=15 * 60,
        description=(
            "Maximum allowed gap between authenticated requests before "
            "the session is forcibly expired (HIPAA §164.312(a)(2)(iii)). "
            "Requires Redis; no-op when USE_REDIS=false."
        ),
    )
    idle_session_fail_open: bool = Field(
        default=False,
        description=(
            "Behaviour when the idle-session Redis check raises an error "
            "(transient outage). False (default, HIPAA-safe): fail closed — "
            "reject the request with 503 so the auto-logoff control is never "
            "silently disabled. True: allow the request through (availability "
            "over strict enforcement). Note: this governs the *error* path "
            "only; when Redis is intentionally disabled (USE_REDIS=false) the "
            "check is a no-op regardless."
        ),
    )

    # HIPAA Audit Logging — defense-in-depth dual-write
    audit_dual_write_enabled: bool = Field(
        default=True,
        description=(
            "Dual-write every AuditService event to GCP Cloud Logging "
            "under logName='pablo.audit_events'. A retention-locked GCS "
            "sink mirrors these for tamper-evident HIPAA retention "
            "(§ 164.312(c)(2) integrity protection). Best-effort: Cloud "
            "Logging failures log a warning but do NOT fail the request. "
            "Disable for environments without GCP credentials "
            "(local dev, CI) via AUDIT_DUAL_WRITE_ENABLED=false."
        ),
    )
    audit_read_coalesce_seconds: int = Field(
        default=0,
        description=(
            "Coalesce duplicate read-access audit events (patient/session/"
            "chat-conversation/document views) for the same (user, record) "
            "within this many seconds. Continuous work on one chart otherwise "
            "writes one row per HTTP GET, including frontend refetches. "
            "0 (default) disables coalescing, so deployments without Redis "
            "keep one-row-per-read behavior unchanged. Requires USE_REDIS=true "
            "to take effect; restricted-category document views are never "
            "coalesced and always recorded at full fidelity."
        ),
    )

    internal_actor_user_ids_raw: str = Field(
        default="",
        alias="INTERNAL_ACTOR_USER_IDS",
        description=(
            "Comma-separated user IDs for authorized automated actors "
            "(scheduled internal scans, test/E2E identities). The audit-log "
            "review annotates entries from these users so its anomaly model "
            "attributes their machine-paced traffic rather than treating it "
            "as a snooping signal. Empty (default): every actor is judged on "
            "behaviour alone. Configure per-deployment."
        ),
    )

    @property
    def internal_actor_user_ids(self) -> set[str]:
        """Parse comma-separated INTERNAL_ACTOR_USER_IDS into a set."""
        if not self.internal_actor_user_ids_raw:
            return set()
        return {u.strip() for u in self.internal_actor_user_ids_raw.split(",") if u.strip()}

    # Trusted Proxy Settings
    trusted_proxy_ips: str = Field(
        default="",
        description=(
            "Peers allowed to set X-Forwarded-For, X-Forwarded-Proto and "
            "X-Forwarded-SSL; from anyone else those headers are ignored. "
            "Empty string (default): trust no proxies (secure default). "
            "'*': trust all proxies (use for Cloud Run/GKE). "
            "Comma-separated IPs: trust specific proxies."
        ),
    )
    trusted_proxy_hops: int = Field(
        default=1,
        ge=1,
        description=(
            "Number of trusted reverse-proxy hops in front of the app, used "
            "to pick the real client IP out of X-Forwarded-For. The client "
            "IP is read this many entries from the RIGHT (the proxy-appended "
            "end), never the leftmost (client-spoofable) entry. Cloud Run "
            "directly = 1 (GFE appends the real client IP last); add 1 per "
            "extra trusted proxy (e.g. an external HTTP(S) load balancer)."
        ),
    )
    # General per-address request ceiling (app.middleware.ip_rate_limit).
    # The per-endpoint limiters in app.rate_limit guard the sensitive routes;
    # this one bounds how many requests a single address can make across the
    # whole API, whatever route it calls. Off by default.
    general_ip_rate_limit_per_min: int = Field(
        default=0,
        ge=0,
        description=(
            "Max requests per source address per minute across every API "
            "route. 0 (default) turns the limit off. The health check is "
            "never limited. Uses Redis when USE_REDIS is on, so the budget is "
            "shared across instances; otherwise each instance counts alone."
        ),
    )
    general_ip_rate_limit_exempt_ips: str = Field(
        default="",
        description=(
            "Comma-separated source addresses the general request ceiling "
            "never applies to, e.g. an internal service that calls the API "
            "at volume. Matched against the same client address the limit "
            "keys on (see TRUSTED_PROXY_IPS)."
        ),
    )
    frontend_forward_secret: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "Lets the frontend server pass the end user's IP and user agent to "
            "the backend for audit records. When the web app renders a page on "
            "its server, its calls to the backend come from the server, not the "
            "user's device; with this set, a request carrying a matching "
            "X-Pablo-Frontend-Auth header has its X-Pablo-Client-IP and "
            "X-Pablo-Client-UA headers recorded instead. Set the same value as "
            "the frontend's FRONTEND_FORWARD_SECRET. Comma-separated to accept "
            "more than one during a rotation. Empty (default): the headers are "
            "ignored."
        ),
    )

    # Sign-up Restriction Settings
    restrict_signups: bool = Field(
        default=False,
        description=(
            "Only allowlisted emails can sign in. Hosted "
            "deployments set this to True via setup.sh. Self-hosted "
            "defaults to False — a solo operator doesn't need an "
            "allowlist."
        ),
    )

    # API Settings
    api_title: str = Field(default="Pablo API", description="API title")
    api_description: str = Field(
        default="Backend API for therapy session management and SOAP note generation",
        description="API description",
    )

    # Stripe settings. The secret key is what the default payment-credential
    # provider charges self-pay cards with (see app.payments.provider); leave
    # it empty and the card-payment routes report 503 rather than half-working.
    stripe_secret_key: SecretStr = Field(
        default=SecretStr(""),
        description="Stripe API secret key used to charge self-pay cards",
    )
    # The three settings below are named for the *integration* they belong to,
    # not just for Stripe, because a deployment may well run more than one —
    # its own subscription billing alongside patient card payments, say. Every
    # Stripe webhook endpoint has its own signing secret, so a field called
    # `stripe_webhook_secret` invites someone to point two endpoints at one
    # value, and that mistake is silent: a mismatched signature rejects every
    # delivery with a 401, so charges succeed at Stripe while the local ledger
    # never reconciles and nothing surfaces but a log line. The name is the
    # control. The publishable key carries the same prefix so the three read as
    # one set.
    #
    # The publishable key is the other half of the secret key's credential
    # pair, and deliberately NOT a SecretStr: a publishable key is public by
    # design — it ends up in the browser, because that is the only place it is
    # any use. It is kept beside the secret key because the two must name the
    # same Stripe account and the same mode; a live secret key with a test
    # publishable key collects cards that can never be charged, and nothing
    # about that failure says so.
    stripe_patient_billing_publishable_key: str = Field(
        default="",
        description=(
            "Stripe publishable key handed to the browser so it can post card "
            "details straight to Stripe. Must belong to the same account and "
            "mode as STRIPE_SECRET_KEY. Unset means the card-collection route "
            "reports 503 rather than handing the browser a key it cannot use. "
            "Named for the patient-billing integration so a deployment running "
            "a second Stripe integration cannot confuse the two."
        ),
    )
    stripe_patient_billing_webhook_secret: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "Signing secret for the Stripe webhook endpoint that reconciles "
            "card-charge outcomes. Unset means every delivery is rejected, "
            "which is the right posture for a deployment that has not "
            "configured the endpoint. This is the secret of one specific "
            "endpoint, not of Stripe as a whole: if the deployment also runs "
            "another Stripe integration, that endpoint has a different secret "
            "and must be configured separately. Reusing one value across two "
            "endpoints fails silently — the mismatched deliveries are simply "
            "rejected, so money moves at Stripe and the local records never "
            "catch up."
        ),
    )
    stripe_patient_billing_webhook_secret_previous: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "Optional second signing secret for the same patient-billing "
            "endpoint, accepted alongside the current one. Fill this with the "
            "outgoing secret while rotating so no delivery is dropped "
            "mid-rotation, then clear it. Not a slot for a different Stripe "
            "integration's secret — each endpoint gets its own setting."
        ),
    )
    app_url: str = Field(
        default="http://localhost:3000",
        description="Frontend app URL (used as return_url for Stripe portal)",
    )
    companion_launch_url: str = Field(
        default="",
        description=(
            "Base URL for the companion handoff links the app hands out at "
            "POST /api/launch/intent. Falls back to app_url when unset, which "
            "is the right default for a single-host deployment.\n\n"
            "Set this to a DIFFERENT host than app_url when the handoff is "
            "started from a page the app itself serves. A browser treats a "
            "link to the host it is already on as ordinary navigation and "
            "follows it in the tab, so a same-host link never reaches the "
            "desktop app — it has to be a distinct hostname (for example a "
            "'launch.' subdomain) that also serves the association file at "
            "/.well-known/apple-app-site-association. Leave it empty unless "
            "that hostname exists and resolves; a host without DNS or a "
            "certificate yields a dead link."
        ),
    )
    dpop_trusted_hosts: str = Field(
        default="",
        description=(
            "Comma-separated extra public hosts the DPoP middleware may honor "
            "from X-Forwarded-Host when canonicalizing the request URL. The "
            "hosts of backend_base_url (the API's own public origin) and "
            "app_url are always trusted; this is for deployments that serve "
            "the API under additional public hostnames (e.g. a custom domain "
            "plus the run.app URL). Untrusted forwarded hosts are ignored — "
            "the raw request host is used instead.\n\n"
            "IMPORTANT: the companion signs DPoP proofs against the API host "
            "it talks to directly, so that host MUST appear in the trusted "
            "set, otherwise every enrolled-companion request 401s once "
            "ENABLE_DPOP_VALIDATION is on. It is covered automatically when "
            "backend_base_url or app_url already names it; list it here only "
            "when the public API host is neither of those."
        ),
    )

    # CORS Settings
    cors_origins: str = Field(default="http://localhost:3000", description="Allowed CORS origin")
    cors_allow_credentials: bool = Field(
        default=True,
        description="Allow credentials in CORS requests",
    )

    # Pentest runner (Google service-account OIDC auth)
    pentest_runner_sa_email: str = Field(
        default="",
        description=(
            "Service-account email the pentest runner uses. "
            "OIDC tokens whose `email` claim matches this value are "
            "accepted by /api/admin/pentest/* endpoints. Empty = no runner "
            "configured (endpoints return 503)."
        ),
    )
    pentest_runner_audience: str = Field(
        default="",
        description=(
            "Expected `aud` claim on pentest-runner OIDC tokens. "
            "Must equal the URL the runner passes to "
            "`--audiences` when minting its ID token (typically the "
            "Cloud Run service URL)."
        ),
    )

    # Pablo Edition (feature gating)
    pablo_edition: Literal["core", "solo", "practice"] = Field(
        default="core",
        description=(
            "Pablo edition controls feature availability. "
            "'core' = self-hosted open-source (Pablo Core). "
            "'solo' = Pablo Solo hosted ($19-24/mo). "
            "'practice' = Pablo Practice multi-therapist."
        ),
    )

    # Pluggable OIDC auth backend (additive).
    # When oidc_issuer is non-empty the backend will additionally accept
    # ID tokens from this issuer, dispatched on the token's `iss` claim and
    # resolved through the same user_identities mapping as Firebase. All
    # three empty (the default) means Firebase-only, identical behavior.
    oidc_issuer: str = Field(
        default="",
        description=(
            "OIDC issuer URL (the `iss` claim) of an additional accepted "
            "token issuer, e.g. https://keycloak.example.com/realms/pablo. "
            "Empty disables the OIDC backend (Firebase-only)."
        ),
    )
    oidc_audience: str = Field(
        default="",
        description=("Expected `aud` claim on OIDC ID tokens. Required when oidc_issuer is set."),
    )
    oidc_jwks_uri: str = Field(
        default="",
        description=(
            "JWKS endpoint URL for the OIDC issuer's RS256 signing keys, "
            "e.g. https://keycloak.example.com/realms/pablo/protocol/"
            "openid-connect/certs. Required when oidc_issuer is set."
        ),
    )

    # WebAuthn / passkey authentication (PABLO-egm).
    # The relying-party id is the registrable domain a passkey is scoped to;
    # origins are the full https:// values the assertion's clientDataJSON must
    # match. Defaults target local dev; deployments set them via env. The RP id
    # must be a registrable suffix of every configured origin.
    webauthn_rp_id: str = Field(
        default="localhost",
        description=(
            "WebAuthn Relying Party ID — the registrable domain passkeys are "
            "scoped to (e.g. pablo.health). Must be a registrable suffix of "
            "every origin in WEBAUTHN_ORIGINS."
        ),
    )
    webauthn_rp_name: str = Field(
        default="Pablo",
        description="Relying Party display name shown in the OS passkey prompt.",
    )
    webauthn_attestation: str = Field(
        default="none",
        description=(
            "WebAuthn attestation conveyance requested at registration: one of "
            "none|indirect|direct|enterprise. 'none' (the default) asks for no "
            "attestation; 'direct' requests the authenticator's attestation so "
            "the RP can verify its provenance (e.g. genuine Apple/Microsoft)."
        ),
    )
    import_archive_dir: str = Field(
        default_factory=lambda: str(Path(tempfile.gettempdir()) / "pablo-imports"),
        description=(
            "Directory an uploaded records-system export is unpacked into while "
            "it is previewed and applied. One subdirectory per practice (a hash "
            "of the tenant, never its name). Archives are deleted on apply and "
            "at most 48 hours after upload. On a deployment with more than one "
            "backend instance this is only a per-instance cache: set "
            "import_archive_storage_root too, so every instance can fetch the "
            "archive."
        ),
    )
    import_archive_storage_root: str | None = Field(
        default=None,
        description=(
            "Where an uploaded export is kept so that any backend instance can "
            "read it: gs://<bucket>[/prefix], s3://<bucket>[/prefix], or an "
            "absolute directory every instance mounts. One plain zip per import "
            "run, written unlocked (the export's password opens the upload once "
            "and is kept nowhere), deleted on apply and at most 48 hours after "
            "upload. Unset on a single-instance deployment: the unpacked copy in "
            "import_archive_dir is then the only one."
        ),
    )
    import_task_queue: str = Field(
        default="pablo-soap-generation",
        description=(
            "Cloud Tasks queue for an import's preview and apply, which read "
            "every file in the export and can run for minutes. Reuses the "
            "pablo-soap-generation queue (same IAM, same retry profile) so it "
            "ships with no new infrastructure; in development the steps run as "
            "request background tasks instead, and a deployment without a queue "
            "keeps doing that."
        ),
    )
    self_update_enabled: bool = Field(
        default=False,
        description=(
            "Offer a practice admin the latest published release, and let them "
            "ask the host to install it (routes/software_update.py). Only the "
            "single-VM install turns this on: its host checks for releases, "
            "acts on the request and reports progress. Anywhere else the "
            "routes answer 404."
        ),
    )
    self_update_dir: str = Field(
        default="/var/lib/pablo/update",
        description=(
            "Where the host and this process meet for an update. The host "
            "writes host/latest.json and host/status.json, mounted read-only "
            "here; this process writes only requests/update.json."
        ),
    )
    webauthn_attestation_roots_dir: str = Field(
        default="",
        description=(
            "Directory of curated attestation root-CA certificates used to "
            "verify authenticator provenance. Files are named "
            "'<fmt>.pem' (e.g. 'apple.pem', 'packed.pem', 'fido-u2f.pem', "
            "'tpm.pem'); each may concatenate multiple PEM roots for that "
            "attestation format. Empty (the default) disables chain "
            "verification — credentials still enroll, but attestation_verified "
            "is always false (informational only)."
        ),
    )
    webauthn_attestation_require_trusted_root: bool = Field(
        default=False,
        description=(
            "Strict mode: reject registration when the authenticator presents "
            "an attestation of a format we have roots for but its certificate "
            "chain does not validate to a trusted root. Default false accepts "
            "the enrolment and records attestation_verified=false. Requires "
            "WEBAUTHN_ATTESTATION_ROOTS_DIR to be set to have any effect."
        ),
    )
    webauthn_admin_require_hardware_key: bool = Field(
        default=False,
        description=(
            "When true, platform-admin routes require step-up with a "
            "device-bound (hardware) passkey — a synced passkey or TOTP does "
            "not satisfy admin access. Default false leaves admin auth "
            "unchanged. Enable only after admins hold >=2 hardware keys "
            "(anti-lockout) and attestation roots are provisioned."
        ),
    )
    webauthn_origins_raw: str = Field(
        default="http://localhost:3000",
        alias="WEBAUTHN_ORIGINS",
        description=(
            "Comma-separated allowed origins (full scheme+host[:port] values) a "
            "passkey ceremony may originate from, e.g. "
            "https://app.pablo.health,https://dev.pablo.health."
        ),
    )

    @property
    def webauthn_origins(self) -> list[str]:
        """Parse comma-separated WEBAUTHN_ORIGINS into a list of origins."""
        return [o.strip() for o in self.webauthn_origins_raw.split(",") if o.strip()]

    @model_validator(mode="after")
    def _validate_oidc_config(self) -> "Settings":
        """Fail fast if the OIDC backend is half-configured.

        When ``oidc_issuer`` is set, the audience and JWKS URI must be too —
        otherwise ``OidcVerifier`` would be built with an empty audience and
        rely on PyJWT's empty-aud handling as an implicit backstop. We refuse
        that at startup instead. (http issuers are intentionally allowed so a
        local Keycloak spike on http://localhost works; production uses https.)
        """
        if self.oidc_issuer:
            missing = [
                name
                for name, value in (
                    ("oidc_audience", self.oidc_audience),
                    ("oidc_jwks_uri", self.oidc_jwks_uri),
                )
                if not value
            ]
            if missing:
                raise ValueError(
                    f"oidc_issuer is set but {', '.join(missing)} must also be "
                    "set to enable the OIDC auth backend"
                )
        return self

    @model_validator(mode="after")
    def _validate_deployment_posture(self) -> "Settings":
        """Keep debug mode and MFA bypass scoped to local development.

        ``debug=True`` turns on FastAPI's interactive tracebacks and
        ``require_mfa=False`` drops the second factor entirely — both are
        meant for a laptop checkout, never a reachable deployment. Refusing
        to boot with either set outside ``ENVIRONMENT=development`` catches
        a stray env var before it becomes the running posture.
        """
        if not self.is_development:
            if self.debug:
                raise ValueError("DEBUG must not be enabled outside ENVIRONMENT=development")
            if not self.require_mfa:
                raise ValueError("REQUIRE_MFA must not be disabled outside ENVIRONMENT=development")
            if self.ical_feed_base_url:
                # Redirects every clinician's feed reads, and what comes back
                # names their clients. Unlike the NPPES and clearinghouse
                # origins, which a deployment may legitimately front with a
                # proxy, this exists for the end-to-end stack and nothing
                # else. The other two are reported in the startup posture.
                raise ValueError(
                    "ICAL_FEED_BASE_URL must not be set outside ENVIRONMENT=development"
                )
            if self.google_calendar_base_url:
                # Same reasoning: it redirects the OAuth exchange (the client
                # secret with it) and every calendar read to whatever answers
                # at that address, and exists for the end-to-end stack alone.
                raise ValueError(
                    "GOOGLE_CALENDAR_BASE_URL must not be set outside ENVIRONMENT=development"
                )
            if self.google_drive_base_url:
                # Same again: the OAuth exchange and the practice's archive.
                raise ValueError(
                    "GOOGLE_DRIVE_BASE_URL must not be set outside ENVIRONMENT=development"
                )
            if self.availability_parse_base_url:
                # Replaces the model with whatever answers at that address,
                # and the sentence a clinician types goes there with it.
                raise ValueError(
                    "AVAILABILITY_PARSE_BASE_URL must not be set outside ENVIRONMENT=development"
                )
            if self.note_generation_base_url:
                # Same again, and here what goes to that address is a
                # transcript.
                raise ValueError(
                    "NOTE_GENERATION_BASE_URL must not be set outside ENVIRONMENT=development"
                )
            if self.dictation_transcription_base_url:
                # And here it is the clinician's recorded voice.
                raise ValueError(
                    "DICTATION_TRANSCRIPTION_BASE_URL must not be set outside "
                    "ENVIRONMENT=development"
                )
        return self

    backend_base_url: str = Field(
        default="",
        description=(
            "This service's public base URL. Example: https://pablo-backend-xxx-uc.a.run.app."
        ),
    )

    database_url: str = Field(
        default="",
        description=("PostgreSQL connection URL. Format: postgresql://user:pass@host:port/dbname"),
    )
    tenant_rls_extra_templates_raw: str = Field(
        default="",
        alias="TENANT_RLS_EXTRA_TEMPLATES",
        description=(
            "Comma-separated paths of tenant templates beyond the engine's own, for a "
            "deployment that adds practice-schema tables. Each has the engine template's "
            "shape: the schema, the row-level security marker, then that template's "
            "row-level security. Every process that applies row-level security (the "
            "migrate step, provisioning, archive restore) reads the same list, so set it "
            "where the template files ship, e.g. in the container image. Empty (default): "
            "the engine's template only. Configure per-deployment."
        ),
    )

    @property
    def tenant_rls_extra_templates(self) -> tuple[str, ...]:
        """Parse comma-separated TENANT_RLS_EXTRA_TEMPLATES into paths, in order."""
        return tuple(p.strip() for p in self.tenant_rls_extra_templates_raw.split(",") if p.strip())

    database_pool_size: int = Field(
        default=5,
        description=(
            "SQLAlchemy QueuePool ``pool_size`` -- warm connections kept in the pool per "
            "app instance. Per-instance * instance count must stay under the database's "
            "``max_connections`` ceiling minus headroom for migrations/admin. Conservative "
            "default sized for a self-hosted Postgres with ``max_connections=25``; managed "
            "deployments should set this via env var to match the actual tier."
        ),
    )
    database_max_overflow: int = Field(
        default=10,
        description=(
            "SQLAlchemy QueuePool ``max_overflow`` -- extra connections briefly opened "
            "above ``pool_size`` under burst. Counts against the same database "
            "``max_connections`` budget as ``pool_size``."
        ),
    )
    database_pool_recycle_seconds: int = Field(
        default=1800,
        description=(
            "SQLAlchemy QueuePool ``pool_recycle`` -- proactively close and reopen a "
            "pooled connection after this many seconds, so the pool self-heals before "
            "the server (or a network path) drops an idle connection. Guards against "
            "``SSL connection has been closed unexpectedly`` on long-lived pools. "
            "``pool_pre_ping`` still catches connections that died earlier than this; "
            "set to ``-1`` to disable recycling."
        ),
    )
    database_pool_timeout_seconds: int = Field(
        default=30,
        description=(
            "SQLAlchemy QueuePool ``pool_timeout`` -- seconds a checkout waits for a free "
            "connection before raising. Applies to the main pool; the nested pool has its "
            "own, shorter ``database_nested_pool_timeout_seconds``."
        ),
    )
    database_nested_pool_size: int = Field(
        default=2,
        description=(
            "Connections in the separate pool for standalone sessions opened while a "
            "session in the same context holds a connection (no overflow). A request "
            "holds its own pooled connection from its first query to its commit, and "
            "several request paths open a standalone session while they hold it (the "
            "practice lookup, presence, sign-in bookkeeping). On one shared pool, once "
            "every connection belongs to a request waiting for a second one, nothing "
            "moves until the pool timeout. Every other standalone session keeps the main "
            "pool. Counts against "
            "``max_connections`` on top of ``pool_size + max_overflow``. ``0`` shares the "
            "main pool."
        ),
    )
    database_nested_pool_timeout_seconds: float = Field(
        default=5.0,
        gt=0,
        description=(
            "Seconds a checkout from the nested pool (``database_nested_pool_size``) waits "
            "for a free connection before raising. Short on purpose: a session from that "
            "pool is a few reads and then closed, so a wait this long means a caller is "
            "holding one too long, and failing fast says so instead of holding the "
            "request's own connection for ``database_pool_timeout_seconds``. Each "
            "timeout is counted on the ``db_pool_stats`` line."
        ),
    )
    database_pool_stats_interval_seconds: int = Field(
        default=60,
        ge=0,
        description=(
            "How often each connection pool (``main`` and ``nested``) logs one "
            "``db_pool_stats`` line: checkouts, checkout timeouts, connections in use and "
            "the longest checkout wait since the previous line. Counts only; an idle pool "
            "writes nothing. ``0`` turns the line off."
        ),
    )
    worker_thread_limit: int = Field(
        default=200,
        description=(
            "Worker threads available to sync routes, sync dependencies and "
            "``run_in_threadpool`` (the anyio default is 40). A request keeps its pooled "
            "connection between those hops, so if new requests can take every thread "
            "while they wait for a connection, the requests holding the connections never "
            "get a thread back to finish. Keep it above the most requests one process "
            "serves at once (the server's or platform's concurrency limit). Does not "
            "cover ``asyncio.to_thread``, which uses the event loop's default executor."
        ),
    )
    database_connect_timeout_seconds: int = Field(
        default=5,
        description=(
            "libpq ``connect_timeout`` -- abort a connection attempt after this many "
            "seconds instead of hanging on an unreachable/slow server. Bounds the "
            "worst case when the pool has to open a NEW connection (cold start, or "
            "replacing a dropped one); without it a hung connect can stall a request "
            "for minutes. Keep it short since a healthy connect is sub-second."
        ),
    )
    database_tcp_keepalives_idle_seconds: int = Field(
        default=30,
        description=(
            "libpq TCP keepalive idle interval, in seconds. Sends keepalive probes on "
            "otherwise-idle connections so the network path (NAT/LB/firewall) does not "
            "silently drop them -- the usual cause of "
            "``SSL connection has been closed unexpectedly``. Set to ``0`` to disable "
            "keepalives entirely."
        ),
    )
    database_lock_timeout_ms: int = Field(
        default=5000,
        description=(
            "Per-connection ``lock_timeout`` GUC, in milliseconds. A statement waiting on "
            "a lock fails fast rather than stalling for the default deadlock-detection "
            "cycle. Set 0 to disable."
        ),
    )
    database_idle_in_transaction_timeout_ms: int = Field(
        default=30000,
        description=(
            "Per-connection ``idle_in_transaction_session_timeout`` GUC, in milliseconds. "
            "Kills connections that sit idle inside an open transaction (catches "
            "'transaction held across slow external call' regressions). Set 0 to disable."
        ),
    )
    database_statement_timeout_ms: int = Field(
        default=60000,
        description=(
            "Per-connection ``statement_timeout`` GUC, in milliseconds. Generous upper "
            "bound on any single query so runaway scans surface as failures. Set 0 to "
            "disable."
        ),
    )

    # Cloud SQL Python Connector (optional; off by default)
    db_use_cloud_sql_connector: bool = Field(
        default=False,
        description=(
            "When true, connect to PostgreSQL via the Cloud SQL Python connector instead of "
            "a plain TCP/Unix-socket DSN. Requires the ``cloud-sql-python-connector`` package "
            "(install the ``cloudsql`` extras group). Off by default; existing "
            "``DATABASE_URL``-based deployments are completely unaffected."
        ),
    )
    cloud_sql_instance_connection_name: str | None = Field(
        default=None,
        description=(
            "Cloud SQL instance connection name in the form ``PROJECT:REGION:INSTANCE``. "
            "Required when ``db_use_cloud_sql_connector=true``."
        ),
    )
    cloud_sql_ip_type: str = Field(
        default="PRIVATE",
        description=(
            "IP address type used by the Cloud SQL connector. One of ``PRIVATE``, ``PUBLIC``, "
            "or ``PSC``. Defaults to ``PRIVATE`` (VPC-internal, no Cloud SQL proxy needed). "
            "Only used when ``db_use_cloud_sql_connector=true``."
        ),
    )
    db_iam_auth: bool = Field(
        default=False,
        description=(
            "When true, use IAM database authentication instead of a password when connecting "
            "via the Cloud SQL Python connector. The connecting service account must have the "
            "``roles/cloudsql.instanceUser`` role and the database user must be created with "
            "``CREATE USER ... WITH TYPE 'CLOUD_IAM_SERVICE_ACCOUNT'``. Only used when "
            "``db_use_cloud_sql_connector=true``."
        ),
    )

    # Google Cloud
    gcp_project_id: str = Field(default="", description="GCP project ID")

    # Firebase Authentication
    firebase_project_id: str = Field(
        default="",
        description="Firebase project ID for token verification (falls back to gcp_project_id)",
    )

    # Keyless Firebase Admin credentials for hosts without Application Default
    # Credentials (e.g. running on AWS, not GCP). When enabled, the Firebase
    # Admin SDK authenticates via Workload Identity Federation instead of ADC —
    # the runtime's cloud identity is federated to impersonate a service
    # account, so token verification AND custom-token signing (passkeys) work
    # without a static key. Default off; GCP deployments keep using ADC.
    firebase_workload_identity: bool = Field(
        default=False,
        description="Use Workload Identity Federation for Firebase Admin creds (non-GCP hosts)",
    )
    # Application default credentials that impersonate a service account (a
    # developer's own sign-in, off Google Cloud) can sign bytes through IAM but
    # are not a key firebase-admin can sign a custom token with directly. Naming
    # the account routes custom-token signing (passkeys) through IAM signBlob,
    # the same way the workload-identity path does. On Google Cloud the metadata
    # server's credentials already sign that way; leave it empty there.
    firebase_service_account_id: str = Field(
        default="",
        description=(
            "Service account email firebase-admin signs custom tokens as, through "
            "IAM signBlob, when application default credentials impersonate it."
        ),
    )
    firebase_wif_audience: str = Field(
        default="",
        description="WIF provider audience (//iam.googleapis.com/projects/.../providers/...)",
    )
    firebase_wif_sa_impersonation_url: str = Field(
        default="",
        description="IAM Credentials generateAccessToken URL for the impersonated service account",
    )
    # Bounds every Admin SDK HTTP call, which for token verification means the
    # ``check_revoked=True`` round trip on the request hot path. The SDK's own
    # default is 120s -- long enough that a provider stall reads as a hang
    # rather than an error, and long enough for Postgres to reap a request's
    # idle-in-transaction connection underneath it (PABLO-pjdb). Seconds; 0
    # restores the SDK default.
    firebase_http_timeout_seconds: int = Field(
        default=10,
        description="HTTP timeout for Firebase Admin SDK calls (0 = SDK default of 120s)",
    )

    # Upload Settings
    max_upload_mb: int = Field(default=30, description="Maximum file upload size in megabytes")

    # Redis Settings
    use_redis: bool = Field(
        default=False,
        description=(
            "Use Redis for shared state (auth codes, rate limiting, tenant cache). "
            "Required for multi-instance Cloud Run deployments. "
            "When False, uses in-memory stores (fine for single-instance / self-hosted). "
            "Connecting a calendar needs it outside development: the OAuth round trip's "
            "PKCE verifier is kept in memory only in a development environment."
        ),
    )
    redis_host: str = Field(default="localhost", description="Redis host")
    redis_port: int = Field(default=6379, description="Redis port")
    redis_password: SecretStr = Field(default=SecretStr(""), description="Redis password")
    redis_db: int = Field(default=0, description="Redis database number")
    redis_ssl: bool = Field(default=False, description="Use SSL for Redis connection")

    # Cache Settings
    cache_ttl_seconds: int = Field(default=300, description="Default cache TTL in seconds")

    # Google Cloud Secret Manager (optional, for production)
    use_secret_manager: bool = Field(
        default=False,
        description="Load secrets from GCP Secret Manager instead of env vars",
    )

    # Transcription Service Settings
    transcription_enabled: bool = Field(
        default=False,
        description=(
            "Enable server-side audio transcription. "
            "When enabled, audio uploads are accepted and queued for processing "
            "via the configured transcription provider."
        ),
    )
    transcription_provider: Literal["whisper", "assemblyai"] = Field(
        default="assemblyai",
        description=(
            "Transcription provider for session audio. "
            "'assemblyai' = AssemblyAI batch API (requires a signed BAA and "
            "ASSEMBLYAI_API_KEY) — the supported, operational path and the "
            "default. "
            "'whisper' = self-hosted faster-whisper on GCP Batch spot GPUs; "
            "planned but not yet operational (the Batch worker image and queue "
            "are not wired), so it is not a working default."
        ),
    )
    transcription_audio_bucket: str = Field(
        default="pablo-audio",
        description=(
            "Bucket for encrypted audio uploads, on the provider selected by file_storage_provider."
        ),
    )
    transcription_audio_max_bytes: int = Field(
        default=500 * 1024 * 1024,
        ge=1,
        description=(
            "Largest accepted session-audio channel, in bytes (default 500 MiB). "
            "The recorder captures raw 48 kHz 16-bit PCM, and its stereo "
            "system-audio channel reaches 500 MiB at about 45 minutes; a longer "
            "recording is rejected at upload on every retry. Raising this also "
            "raises the transcription submit worker's peak memory, which holds "
            "both channels plus working copies (several times the channel "
            "size), so size the service's memory to match before raising it."
        ),
    )
    transcription_inline_audio_max_bytes: int = Field(
        default=256 * 1024 * 1024,
        ge=1,
        description=(
            "Largest session-audio channel the transcription submit step loads "
            "into memory to trim silence (default 256 MiB, about 23 minutes of "
            "48 kHz stereo). A larger channel in a WAV or AAC container is "
            "handed to AssemblyAI by signed URL and transcribed whole, so peak "
            "memory no longer grows with recording length."
        ),
    )
    transcription_audio_upload_url_ttl_seconds: int = Field(
        default=3600,
        description=(
            "V4 signed PUT URL lifetime for session-audio uploads. Sized for "
            "multi-hundred-MB two-channel raw session recordings on slow "
            "links (~864 MB observed for a 50-minute raw PCM session) — the "
            "300s document-upload TTL expired mid-upload in the 2026-07-16 "
            "e2e run. The PUT URL is still constrained to a single object "
            "name + content type + max-bytes ceiling at sign time, so the "
            "longer window only widens misuse of exactly one pre-named "
            "object, nothing else."
        ),
    )
    # Object-storage provider for file upload/download surfaces (patient
    # documents, signed-URL session audio, hard-purge blob deletes).
    # Bucket-name settings (patient_documents_gcs_bucket,
    # transcription_audio_bucket) name a bucket on whichever provider is
    # selected here.
    file_storage_provider: Literal["gcs", "s3"] = Field(
        default="gcs",
        description=(
            "Object-storage backend for file uploads/downloads. "
            "'gcs' = Google Cloud Storage (default, managed deployments). "
            "'s3' = AWS S3 or S3-compatible (MinIO/LocalStack); requires "
            "boto3-discoverable credentials."
        ),
    )
    aws_region: str | None = Field(
        default=None,
        description=(
            "AWS region for the S3 file storage provider. Leave unset to "
            "use boto3's default resolution (AWS_DEFAULT_REGION, profile)."
        ),
    )
    aws_s3_endpoint_url: str | None = Field(
        default=None,
        description=(
            "Custom S3 endpoint for S3-compatible stores (MinIO, "
            "LocalStack). Leave unset for AWS S3."
        ),
    )
    # Both default to Google's own endpoints. They exist so a local stack can
    # put a GCS stand-in behind the real provider; the signed-URL host is its
    # own setting because it is the address the BROWSER dials, which need not
    # be the one the backend reaches the JSON API on.
    gcs_api_endpoint: str | None = Field(
        default=None,
        description=(
            "JSON API endpoint for the GCS file storage provider. Leave unset "
            "for https://storage.googleapis.com."
        ),
    )
    gcs_signed_url_endpoint: str | None = Field(
        default=None,
        description=(
            "Origin that V4 signed upload/download URLs are minted for. Leave "
            "unset for https://storage.googleapis.com."
        ),
    )
    # Compliance document storage (license copies, insurance declarations,
    # etc.). Accepts ``gs://<bucket>[/prefix]`` (GCS), ``s3://<bucket>[/prefix]``
    # (AWS S3 / S3-compatible), or an absolute local directory path (self-hosted
    # deployments; e.g. an EFS mount). When unset, the
    # /api/compliance/{id}/documents surface returns 503 with a clear
    # configuration message.
    compliance_documents_storage_root: str | None = Field(
        default=None,
        description=(
            "Storage root for clinician-uploaded compliance evidence documents. "
            "Use ``gs://<bucket>[/prefix]`` for GCS, ``s3://<bucket>[/prefix]`` "
            "for AWS S3, or an absolute local directory path (e.g. an EFS "
            "mount) for self-hosted deployments. Leave unset to disable the "
            "compliance-document upload surface."
        ),
    )
    # Maximum size for a single compliance document upload.
    compliance_documents_max_bytes: int = Field(
        default=25 * 1024 * 1024,
        description="Maximum compliance document upload size (bytes).",
    )

    # A practice's static website (app.sites). Files are kept under
    # sites/<practice_id>/ in this bucket; unset turns publishing off and
    # every website host serves nothing.
    practice_site_bucket: str | None = Field(
        default=None,
        description=(
            "Bucket for practices' published websites, on the provider "
            "selected by file_storage_provider. Leave unset to turn practice "
            "websites off."
        ),
    )
    # Serving published websites from object storage (app.sites.mirror and
    # app.jobs.practice_domain_reconcile). Unset, a website host is answered
    # by the frontend, which fetches the files through the backend. Set, the
    # reconciler copies each published version into this world-readable
    # bucket and routes the website's hosts straight at it, so a visitor's
    # request never reaches the deployment. Needs practice_domain_site_backend.
    practice_site_live_bucket: str | None = Field(
        default=None,
        description=(
            "World-readable bucket, on the same provider as practice_site_bucket, "
            "that published websites are copied to and served from by the load "
            "balancer. Leave unset to serve websites through the frontend."
        ),
    )

    # Patient document upload (THERAPY-ak6m.2). When unset, the
    # /api/patients/{id}/documents surface returns 503 with a clear
    # configuration message — keeps self-hosters who haven't provisioned
    # a bucket from quietly getting a broken upload flow.
    patient_documents_gcs_bucket: str | None = Field(
        default=None,
        description=(
            "Bucket for clinician-uploaded patient documents (PDFs, "
            "PNG/JPEG scans), on the provider selected by "
            "file_storage_provider. Per-tenant prefix: "
            "<bucket>/<tenant_id>/<uuid>. Leave unset to disable "
            "the patient_documents API surface."
        ),
    )
    # Days a coverage CSV upload is kept in the documents bucket so a bad import can be
    # re-run; 0 keeps none.
    coverage_upload_retention_days: int = Field(default=30, ge=0)
    # Signed-URL TTLs. Upload URL only needs to live for the browser's
    # PUT round-trip; download URL is consumed immediately by a 302
    # redirect. 5 min on both keeps the window of misuse small. The
    # PUT URL is additionally constrained to a single object name +
    # content type + 25 MB ceiling at sign time so leakage is
    # unforgeable.
    patient_documents_upload_url_ttl_seconds: int = Field(
        default=300,
        description="V4 signed PUT URL lifetime for patient-document uploads.",
    )
    patient_documents_download_url_ttl_seconds: int = Field(
        default=300,
        description="V4 signed GET URL lifetime for patient-document downloads.",
    )
    patient_documents_max_bytes: int = Field(
        default=25 * 1024 * 1024,
        description="Maximum patient-document upload size (bytes).",
    )

    # Email delivery for notification surfaces (booking confirmations,
    # reminders). 'none' logs and drops every message — the seam a
    # delivery-dependent caller must check via EmailSender.can_deliver
    # before it can refuse to arm.
    email_backend: Literal["none", "smtp"] = Field(
        default="none",
        description=(
            "Email backend for notification surfaces. "
            "'none' = log only, no delivery (default) — a bare deployment "
            "behaves exactly as it does today. "
            "'smtp' = deliver via SMTP with STARTTLS; requires smtp_host, "
            "smtp_port, smtp_username, smtp_password, smtp_from."
        ),
    )
    smtp_host: str = Field(default="", description="SMTP server hostname")
    smtp_port: int = Field(default=587, description="SMTP server port (587 for STARTTLS)")
    smtp_username: str = Field(default="", description="SMTP auth username")
    smtp_password: SecretStr = Field(default=SecretStr(""), description="SMTP auth password")
    smtp_from: str = Field(default="", description="From address for outbound email")
    smtp_ca_file: str | None = Field(
        default=None,
        description=(
            "CA bundle to verify the SMTP server against, for a deployment "
            "whose mail server presents a certificate the system store does "
            "not know — the end-to-end harness's stand-in. Scoped to the "
            "mail client deliberately: setting SSL_CERT_FILE instead REPLACES "
            "the trust store for the whole process and silently breaks "
            "certificate verification for every other outbound call. Unset "
            "(the ordinary case) uses the system trust store."
        ),
    )

    # CAPTCHA verification for the public booking write surface
    # (docs/design/public-booking.md). 'none' accepts every request — a
    # bare deployment behaves exactly as it does today, and no vendor
    # script is ever requested by the booker's browser.
    captcha_provider: Literal["none", "turnstile"] = Field(
        default="none",
        description=(
            "CAPTCHA provider for the public booking write surface. "
            "'none' = no verification, every request passes (default) — a "
            "bare deployment behaves exactly as it does today. "
            "'turnstile' = Cloudflare Turnstile; requires turnstile_site_key "
            "and turnstile_secret_key."
        ),
    )
    turnstile_site_key: str = Field(
        default="",
        description="Cloudflare Turnstile site key, rendered into the public booking card.",
    )
    turnstile_secret_key: SecretStr = Field(
        default=SecretStr(""),
        description="Cloudflare Turnstile secret key, used server-side to verify a token.",
    )

    # Document AI OCR fallback for scanned PDFs (THERAPY-ak6m.2.3).
    # Both project and processor id are optional — leave unset and the
    # client derives them at first use. Set allow_document_ai_ocr=False
    # to disable outright — scanned PDFs land with extracted_text=NULL,
    # same as before the feature existed.
    document_ai_project_id: str | None = Field(
        default=None,
        description=(
            "GCP project that owns the Document AI OCR processor. "
            "Optional; derived from GOOGLE_CLOUD_PROJECT or google.auth.default() when unset."
        ),
    )
    document_ai_location: str = Field(
        default="us",
        description="Document AI processor location ('us' or 'eu').",
    )
    document_ai_processor_id: str | None = Field(
        default=None,
        description=(
            "Resource id of the OCR processor (hex suffix of the processor name). "
            "Optional; derived by looking up the processor named "
            "'pablo-patient-doc-ocr' when unset."
        ),
    )
    document_ai_max_pages: int = Field(
        default=30,
        description=(
            "Refuse OCR above this page count. Document AI's sync "
            "processDocument API rejects requests over ~30 pages."
        ),
    )
    allow_document_ai_ocr: bool = Field(
        default=True,
        description="Global kill-switch for the OCR fallback.",
    )
    marketing_site_url: str = Field(
        default="",
        description="Marketing site URL — OIDC audience for M2M provisioning",
    )

    transcription_worker_image: str = Field(
        default="",
        description="Container image for Whisper worker (e.g., gcr.io/PROJECT/pablo-transcription)",
    )
    transcription_backend_callback_url: str = Field(
        default="",
        description="Backend URL the Batch worker calls back to with the transcript",
    )
    transcription_queue_location: str = Field(
        default="us-central1",
        description="GCP region for Batch jobs and Cloud Tasks",
    )
    transcription_task_queue: str = Field(
        default="pablo-transcription",
        description="Cloud Tasks queue name for transcription polling",
    )
    soap_generation_task_queue: str = Field(
        default="pablo-soap-generation",
        description=(
            "Cloud Tasks queue for off-request SOAP generation. The upload "
            "route persists a PROCESSING session, enqueues a job here, and "
            "returns 202; a worker drains the queue and runs the LLM. The "
            "queue's maxConcurrentDispatches (set in queue config, not here) "
            "bounds how many generations run at once — the actual guard against "
            "saturating the request threadpool under concurrent uploads."
        ),
    )
    soap_generation_max_attempts: int = Field(
        default=5,
        description=(
            "Total delivery attempts for a SOAP-generation job before a "
            "transient failure (e.g. an LLM 429) is treated as terminal and the "
            "session is marked failed. Must match the pablo-soap-generation "
            "queue's maxAttempts: the worker reads the Cloud Tasks retry-count "
            "header and, on any attempt before the last, returns 5xx so the "
            "queue retries with backoff instead of failing the session."
        ),
    )
    soap_generation_dispatch_deadline_seconds: int = Field(
        default=900,
        ge=15,
        le=1800,
        description=(
            "How long the queue waits on one generate-soap delivery before it "
            "counts the attempt failed and redelivers (Cloud Tasks allows "
            "15-1800 s; its default is 600 s). Must not exceed the backend's "
            "request timeout: past that the host cuts the request off while "
            "its drafting thread keeps running, and the redelivery drafts the "
            "same note beside it. A drafting attempt holds its session for "
            "this long plus a minute, so a later delivery does not start a "
            "second draft while the first can still finish."
        ),
    )
    document_finalize_task_queue: str = Field(
        default="pablo-soap-generation",
        description=(
            "Cloud Tasks queue for off-request patient-document finalize "
            "(GCS download + PyMuPDF + Document AI). Deliberately reuses the "
            "pablo-soap-generation queue rather than provisioning a dedicated "
            "one — same IAM, same maxAttempts/maxConcurrentDispatches profile, "
            "and this ships with zero new infra. Point this at a dedicated "
            "queue later if the two workloads need different concurrency or "
            "retry limits."
        ),
    )

    # EHR Navigation Settings
    ehr_navigate_daily_limit: int = Field(
        default=50,
        ge=1,
        description="Max LLM fallback calls per user per day for EHR navigation",
    )
    ehr_navigate_model: str = Field(
        default="gemini-2.5-flash-lite",
        description="Gemini model for EHR navigation LLM fallback",
    )

    # Natural-language availability rule entry
    availability_parse_daily_limit: int = Field(
        default=100,
        ge=1,
        description="Max natural-language availability-rule parse calls per user per day",
    )
    availability_parse_confidence_floor: float = Field(
        default=0.8,
        ge=0.0,
        le=1.0,
        description=(
            "Least confidence a parsed availability-rule proposal may carry "
            "and still be shown. Below it the parse degrades to a refusal "
            "and the therapist uses the form — a proposal the model is "
            "unsure of is worse than no proposal, because a wrong rule "
            "silently blocks or opens a calendar."
        ),
    )

    # Per-user burst rate limits. These guard the expensive LLM- and
    # transcription-backed endpoints against a single authenticated caller
    # driving unbounded compute spend. They are per-deployment abuse
    # protection, not usage quotas — the defaults sit well above normal
    # interactive use.
    chat_rate_per_min: int = Field(
        default=20,
        ge=1,
        description="Max chat-send calls per user per minute",
    )
    chat_rate_per_hour: int = Field(
        default=300,
        ge=1,
        description="Max chat-send calls per user per hour",
    )
    patient_message_rate_per_min: int = Field(
        default=10,
        ge=1,
        description="Max secure-message sends per patient per minute",
    )
    patient_message_rate_per_hour: int = Field(
        default=100,
        ge=1,
        description="Max secure-message sends per patient per hour",
    )
    upload_rate_per_min: int = Field(
        default=20,
        ge=1,
        description="Max audio-upload calls per user per minute",
    )
    upload_rate_per_hour: int = Field(
        default=300,
        ge=1,
        description="Max audio-upload calls per user per hour",
    )

    # Patient-context chat primitive (THERAPY-bhv).
    # When false, all /api/chat/* routes return 404 and the frontend
    # ChatPanel is not mounted. The migration runs unconditionally so
    # flipping this flag is a config change, not a deploy.
    enable_patient_chat: bool = Field(
        default=False,
        description=(
            "Enable the OSS patient-context chat primitive. Off by default; "
            "see docs/architecture/patient-context-chat-oss.md."
        ),
    )
    # The client-facing assistant (/api/patient/chat) is a separate switch
    # from the clinician's chart chat above. A clinician's tool and an
    # assistant a client talks to alone have different bars: the client one
    # stays off until its crisis handling is enforced outside the prompt.
    enable_patient_portal_chat: bool = Field(
        default=False,
        description=(
            "Mount the client-facing chat assistant (/api/patient/chat). "
            "Independent of enable_patient_chat."
        ),
    )
    # Companion thin-client launch-intent handoff. When false, the
    # /api/launch/intent + /api/launch/redeem router is NOT mounted, so
    # both endpoints return 404. Kept off until the desktop companions
    # ship the verified-link redemption path. See
    # docs/design/companion-thin-client.md.
    enable_launch_intent: bool = Field(
        default=False,
        description="Mount POST /api/launch/intent + /api/launch/redeem.",
    )

    # Public booking links (docs/design/public-booking.md). Off by default:
    # a deployment opts in to exposing an unauthenticated booking surface.
    public_booking_enabled: bool = Field(
        default=False,
        description="Mount the unauthenticated /api/public/booking-links/* endpoints.",
    )
    # When on, a type whose horizon is still its seeded value uses the practice's.
    booking_type_horizon_seeded_follows_practice: bool = False

    host_answer_cache_ttl_seconds: float = Field(
        default=60.0,
        ge=0,
        description=(
            'How long the answer to "what does this host serve" is kept, found '
            "or not, for a practice's own portal and website hosts. A host that "
            "starts or stops working, or a site that is published, is noticed "
            "within this long here and again, for the same time, in the web "
            "app. The e2e stack shortens it so a spec need not wait a minute; "
            "the web app reads the same variable."
        ),
    )

    # ── A practice's own domains (Settings > Domains) ────────────────────
    practice_domain_cname_target: str = Field(
        default="",
        description=(
            "Hostname a practice points its own portal and website hosts at "
            "with a CNAME record, e.g. sites.example.org. Shown to the practice "
            "as the record to add. Empty means this deployment has no single "
            "target to name, and the practice is told only that the host must "
            "point at this deployment."
        ),
    )
    practice_domain_apex_ips: str = Field(
        default="",
        description=(
            "Comma-separated IP addresses a bare domain (example.org, with "
            "nothing in front) points at with A/AAAA records. Many DNS "
            "providers refuse a CNAME on a bare domain, so a website there is "
            "shown these instead, with the CNAME target offered as an ALIAS/"
            "ANAME alternative. Empty: bare domains are shown the CNAME too."
        ),
    )
    practice_domain_dkim_cname_suffix: str = Field(
        default="dkim.amazonses.com",
        description=(
            "Where a domain's DKIM CNAMEs point: each token t is published as "
            "t._domainkey.<domain> CNAME t.<this suffix>. Only shown once the "
            "domain has an email sending identity with tokens."
        ),
    )
    practice_domain_dns_nameservers: str = Field(
        default="",
        description=(
            "Comma-separated DNS servers (host or host:port) Settings > Domains "
            "asks when a practice checks its records. Empty uses the system's "
            "resolver."
        ),
    )
    practice_domain_stuck_after_seconds: int = Field(
        default=3600,
        ge=60,
        description=(
            "How long a host may stay not active after every record it needs "
            "was found in place before Settings > Domains tells the practice it "
            "is taking too long (with the message from "
            "app.services.practice_domain_stuck) and it is reported once in the "
            "logs and the audit trail as practice_domain_stuck. Checking goes on "
            "regardless."
        ),
    )
    # Serving the hosts (app.jobs.practice_domain_reconcile). The job gives each
    # host a Google-managed certificate in Certificate Manager, a certificate
    # map entry, and a host rule on the load balancer's URL map. All four empty
    # (the default) leaves it off: hosts are recorded and their records shown,
    # and serving them is left to the deployment.
    practice_domain_serving_project: str = Field(
        default="",
        description=(
            "Google Cloud project holding the certificate map and URL map that "
            "serve practice hosts. Empty: this deployment does not serve them "
            "through the domain reconciler."
        ),
    )
    practice_domain_certificate_map: str = Field(
        default="",
        description=(
            "Certificate Manager certificate map (location global) the reconciler "
            "adds an entry to for each practice host."
        ),
    )
    practice_domain_url_map: str = Field(
        default="",
        description=(
            "Global URL map whose host rules list the practice hosts it serves. "
            "The reconciler edits only host rules naming practice hosts."
        ),
    )
    practice_domain_path_matcher: str = Field(
        default="",
        description=(
            "Path matcher in practice_domain_url_map that a practice host's host "
            "rule points at. Must already exist in the URL map."
        ),
    )
    practice_domain_site_backend: str = Field(
        default="",
        description=(
            "Backend bucket that fronts practice_site_live_bucket: a name, for one "
            "in practice_domain_serving_project, or "
            "projects/<project>/global/backendBuckets/<name> for one in the project "
            "that owns the bucket (a backend bucket lives with its bucket). Set "
            "with practice_site_live_bucket: the reconciler then routes each "
            "published website's hosts to a path matcher of the practice's own, "
            "serving the live version's folder from the bucket."
        ),
    )
    # Every practice's addresses under a domain of the deployment's
    # (app.portal.hosted): <slug>.<domain> for its website and
    # <slug>.portal.<domain> for its portal. Serving them needs the two
    # wildcards pointed at whatever serves practice hosts, with a certificate.
    practice_hosted_domain: str = Field(
        default="",
        description=(
            "Domain under which every practice has a website address "
            "(<slug>.<domain>) and a portal address (<slug>.portal.<domain>), "
            "e.g. hosted.example.org. Empty: practices have only the hosts "
            "they add themselves."
        ),
    )

    # Whether the hosted domain's wildcards are actually served yet: DNS in
    # place and the certificate issued. Hosted hosts resolve either way; until
    # this is set Settings shows no hosted address and portal links stay where
    # they were, so naming the domain ahead of time sends nobody anywhere.
    practice_hosted_domain_ready: bool = Field(
        default=False,
        description=(
            "Set once practice_hosted_domain is served: its two wildcards point "
            "at this deployment and their certificate is issued. Off, hosted "
            "addresses still resolve but are not shown in Settings or used in "
            "portal links."
        ),
    )

    @field_validator("practice_hosted_domain", mode="before")
    @classmethod
    def _normalize_hosted_domain(cls, v: object) -> object:
        # Stored the way hosts are compared: lowercase, no trailing dot. A
        # value that is not a hostname would give no practice an address that
        # resolves, so it stops the deployment instead.
        if not isinstance(v, str):
            return v
        domain = v.strip().lower().removesuffix(".")
        labels = domain.split(".")
        # A name with no dot is not on the public internet.
        if domain and ("." not in domain or not all(_DNS_LABEL.match(lbl) for lbl in labels)):
            msg = f"PRACTICE_HOSTED_DOMAIN is not a domain name: {v!r}"
            raise ValueError(msg)
        return domain

    # One-click DNS setup through Domain Connect (app/services/domain_connect.py).
    # Off unless the provider id, key host and KMS key version are all set. The
    # templates themselves are published in the public Domain Connect template
    # registry, and their syncRedirectDomain must include app_url's host.
    practice_domain_connect_provider_id: str = Field(
        default="",
        description=(
            "The providerId the deployment's Domain Connect templates are "
            "published under, e.g. example.org. Empty turns one-click DNS "
            "setup off."
        ),
    )
    practice_domain_connect_portal_service_id: str = Field(
        default="",
        description=(
            "serviceId of the template that sets up portal.<domain>, the "
            "domain's ownership TXT and its email DKIM records. Empty: not offered."
        ),
    )
    practice_domain_connect_website_service_id: str = Field(
        default="",
        description=(
            "serviceId of the template that points <domain> and www.<domain> "
            "at the practice website. Empty: not offered."
        ),
    )
    practice_domain_connect_key_host: str = Field(
        default="",
        description=(
            "The 'key' sent with signed apply links: the label under the "
            "templates' syncPubKeyDomain where the public key is published."
        ),
    )
    practice_domain_connect_kms_key_version: str = Field(
        default="",
        description=(
            "Cloud KMS key version that signs apply links (RSA PKCS#1 SHA-256), "
            "projects/<p>/locations/<l>/keyRings/<r>/cryptoKeys/<k>/cryptoKeyVersions/<n>."
        ),
    )
    practice_domain_connect_portal_target: str = Field(
        default="",
        description=(
            "Value of the portal template's portaltarget variable: the leading "
            "label(s) of practice_domain_cname_target that the template's fixed "
            "suffix completes. The portal template is offered only when "
            "practice_domain_cname_target starts with this plus a dot."
        ),
    )

    # ── Patient portal sign-in (app.portal) ──────────────────────────────
    # Off by default: turning it on publishes a surface that mints
    # credentials for people who had none, and that is a decision a
    # deployment makes rather than inherits. When off the whole router is
    # unmounted, so every portal path answers 404.
    enable_patient_portal: bool = Field(
        default=False,
        description=(
            "Mount the patient portal sign-in routes (invitations, "
            "redemption, session rotation). Off by default."
        ),
    )
    # Signs invite and patient-session tokens AND peppers the hash of the
    # one-time code. Empty fails closed: the service refuses to start
    # rather than sign forgeable tokens.
    portal_token_signing_key: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "HS256 key for portal invite and patient-session tokens, also "
            "the HMAC pepper for the one-time-code hash. Empty fails closed."
        ),
    )
    portal_web_base_url: str = Field(
        default="",
        description=(
            "Origin the magic link points at, e.g. https://app.example.org. "
            "Empty fails closed: with nowhere to send the patient there is "
            "no link to mint, and the invite route answers 503 rather than "
            "emailing a dead one."
        ),
    )
    portal_invite_ttl_seconds: int = Field(
        default=604_800,
        ge=60,
        description=(
            "How long a portal invitation link keeps working. The link alone "
            "never signs anyone in — the patient still has to ask for a "
            "texted code from the page it opens, and that code lasts 15 "
            "minutes — so this can be days. Default 7 days."
        ),
    )
    portal_session_max_lifetime_seconds: int = Field(
        default=2_592_000,
        ge=60,
        description=(
            "Ceiling on sliding renewal of a patient session, measured from "
            "the ORIGINAL redemption rather than the current token. Refresh "
            "rotates the token id, so without a ceiling one two-factor proof "
            "would authorize access indefinitely. Default 30 days."
        ),
    )
    portal_invite_delivery: Literal["none", "smtp"] = Field(
        default="none",
        description=(
            "How the magic link is emailed. 'none' (the default) is the "
            "refusing stub: the invite route answers 503 rather than "
            "pretending. 'smtp' sends through the smtp_* settings below. A "
            "deployment with a different provider registers its own adapter "
            "through app.portal.factory instead of setting this."
        ),
    )
    portal_sms_gateway: Literal["none", "console", "capture"] = Field(
        default="none",
        description=(
            "How the one-time code is texted. 'none' (the default) is the "
            "refusing stub. 'console' writes the code to the log and "
            "'capture' posts it to portal_sms_capture_url; both hand the "
            "second factor to whoever can read a log or that service, so "
            "both are refused outside a development environment. A "
            "deployment that really texts registers its own gateway through "
            "app.portal.factory."
        ),
    )
    portal_sms_capture_url: str = Field(
        default="",
        description=(
            "Where the 'capture' gateway posts each message, e.g. "
            "http://fake-sms:8026. Development only; see "
            "portal_sms_gateway."
        ),
    )
    # Per-address burst limits on the portal's unauthenticated surface. Each
    # keys on the caller's IP, so a stack driving many patients through
    # sign-in from one address (a shared local-stack test suite, a household,
    # a waiting-room network) shares one budget across all of them. The
    # defaults are the production posture described beside each route in
    # app.rate_limit; a deployment that legitimately drives more traffic
    # through one address raises the setting rather than the code.
    portal_redeem_ip_rate_per_min: int = Field(
        default=20,
        ge=1,
        description="Max portal invitation redemptions per source address per minute.",
    )
    portal_request_code_ip_rate_per_min: int = Field(
        default=20,
        ge=1,
        description="Max portal sign-in code requests per source address per minute.",
    )
    portal_refresh_ip_rate_per_min: int = Field(
        default=60,
        ge=1,
        description="Max portal session refreshes per source address per minute.",
    )
    portal_practice_resolve_ip_rate_per_min: int = Field(
        default=30,
        ge=1,
        description="Max portal practice-slug lookups per source address per minute.",
    )
    portal_recover_ip_rate_per_hour: int = Field(
        default=5,
        ge=1,
        description="Max portal account-recovery requests per source address per hour.",
    )
    # Which patient-facing modules this deployment serves in the portal.
    #
    # A comma-separated string rather than a list field: pydantic-settings
    # parses a ``list[str]`` from the environment as JSON, so
    # ``PORTAL_MODULES=intake,messaging`` would fail to load rather than
    # mean what it plainly says. ``portal_module_names`` does the splitting.
    #
    # This is a MOUNT decision, not a display one. A module not named here
    # has its patient-facing router left unmounted in ``app.main``, so its
    # paths answer 404 — which is what keeps "the portal doesn't show it"
    # from being the only thing standing in front of it.
    portal_modules: str = Field(
        default="intake,messaging,appointments",
        description=(
            "Comma-separated patient-facing portal modules to serve: any of "
            "intake, messaging, documents, appointments, homework, refills, billing, "
            "chat. A "
            "module left out has its patient-facing routes unmounted, so "
            "they answer 404 rather than merely being hidden. Unknown names "
            "are ignored."
        ),
    )

    # Names a practice website's portal header may not take (app.sites.header),
    # so a website can't dress its portal up as the software's own sign-in
    # page. Comma-separated for the same reason as portal_modules.
    portal_header_brand_names: str = Field(
        default="Pablo",
        description=(
            "Comma-separated names a practice's portal header may not use as a "
            "link label or begin its wordmark with: the name this deployment's "
            "portal goes by. Compared without case."
        ),
    )

    @property
    def portal_header_brand_name_list(self) -> tuple[str, ...]:
        """``portal_header_brand_names`` split and trimmed."""
        return tuple(n.strip() for n in self.portal_header_brand_names.split(",") if n.strip())

    @property
    def portal_module_names(self) -> tuple[str, ...]:
        """``portal_modules`` split, trimmed, lowercased, de-duplicated.

        Order is the configured order, so a deployment that cares about the
        order its navigation reads in can say so. Unknown names survive this
        and are dropped later, where the known set lives — this property
        only parses.
        """
        seen: dict[str, None] = {}
        for raw in self.portal_modules.split(","):
            name = raw.strip().lower()
            if name:
                seen.setdefault(name, None)
        return tuple(seen)

    # Companion device-binding proof enforcement (DPoP, RFC 9449-style).
    # When false the DPoP middleware is a hard no-op pass-through, so the
    # validation layer can ship dark while native companions add signing
    # support. When true, any request carrying an ``X-Install-ID`` header
    # must also carry a valid ``DPoP`` proof signed by that device's
    # enrolled key; requests without the header keep working (legacy web
    # + un-upgraded companions). See
    # docs/design/companion-dpop-binding.md § Stage 2.
    enable_dpop_validation: bool = Field(
        default=False,
        description=(
            "Enforce X-Install-ID + DPoP proofs on authenticated routes. "
            "Off by default; hard no-op when disabled. See "
            "docs/design/companion-dpop-binding.md."
        ),
    )
    # Default chat model — used by ``resolve_chat_model`` when no
    # downstream resolver overrides it. Downstream consumers may swap
    # this per ``caller_feature_key``.
    ai_model: str = Field(
        default="gemini-3.1-pro-preview",
        description=(
            "Default Gemini model for chat (and any other generation "
            "surface that calls the default resolver). Per design doc "
            "§11.7, Pro-tier work (SOAP, justifications) targets this; "
            "Flash-tier chat falls through to ai_model_flash when set."
        ),
    )
    ai_model_flash: str = Field(
        default="gemini-3.5-flash",
        description=(
            "Flash-tier model used by chat callers by default. Cheaper "
            "than ``ai_model`` and sufficient for grounded chat. When "
            "unset, chat callers fall through to ``ai_model``."
        ),
    )
    # Comma-separated rather than a list field, for the reason given on
    # ``portal_modules``: a list is parsed from the environment as JSON.
    ai_model_flash_fallbacks: str = Field(
        default="",
        description=(
            "Comma-separated models an interactive structured call (parsing "
            "availability) moves on to, in order, when ai_model_flash fails "
            "or stalls. A provider prefix selects the provider, e.g. "
            "``anthropic:claude-haiku-4-5`` or, on Amazon Bedrock, "
            "``bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0`` (see "
            "the aws_bedrock_* settings). Empty (default) keeps one model: "
            "one attempt and one retry on it, the retry serving as the "
            "fallback."
        ),
    )
    ai_models: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "The primary model per AI feature, as a JSON object from feature "
            "key (the keys listed on ai_fallbacks) to one model id, provider "
            "prefix allowed. A feature named here uses that model in place "
            "of its tier's default (ai_model, or ai_model_flash for the "
            "interactive features); one not named keeps the default. With "
            "ai_fallbacks, a feature can run on any provider and fall back to "
            "any other, the tier default included. Empty by default.\n\n"
            "A section of a note drafted by a call of its own also has a key "
            "here: ``note_generation.risk_mse`` names the model for the risk, "
            "mental status and measures sections, ``note_generation.hpi`` the "
            "model for the history of present illness, "
            "``note_generation.psychotherapy`` the model for the psychotherapy "
            "block, and the note model "
            "(``note_generation``) drafts each when it is not named. Such a "
            "call falls back as ``note_generation`` does."
        ),
    )
    ai_fallbacks: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Fallback models per AI feature, as a JSON object from feature "
            "key to comma-separated model ids (provider prefix allowed), e.g. "
            '``{"note_generation": "<provider>:<model>"}``. A feature moves '
            "on to its fallbacks, in order, only when its own model fails "
            "transiently, gives an unusable answer or runs out of time. A "
            "feature not named here has no fallback: there is deliberately "
            "no default list, so a feature is never answered by a model "
            "nobody chose for it. Which models suit which feature is "
            "configurable per deployment; nothing is set by default.\n\n"
            "Keys read by this codebase (others may be read by extensions):\n"
            "- ``note_generation``: drafting a note of any type, and the "
            "source-attribution, chart-update and homework calls that follow it.\n"
            "- ``note_import``: reading an imported note into a note type.\n"
            "- ``note_type_derive``: proposing a note type from samples.\n"
            "- ``availability_parse``: reading hours a clinician describes. "
            "Falls back to ai_model_flash_fallbacks when not named here.\n"
            "- ``chat``: the clinician's assistant chat.\n"
            "- ``patient_chat``: chat with a client. Client-facing: name a "
            "fallback here only once that model has passed the same crisis "
            "evaluation as the primary.\n\n"
            "Long calls (the note keys) run one model at a time unless "
            "ai_hedge_delays_ms names them; chat changes model only before "
            "the first word of an answer is streamed, never part-way through "
            "one."
        ),
    )
    ai_hedge_after_seconds: float | None = Field(
        default=None,
        gt=0,
        description=(
            "The stall threshold for interactive structured calls: start the "
            "next leg (a fallback, or the one retry) beside one that has run "
            "this long; the first usable answer wins and the other is "
            "abandoned (and still billed). A failure hands over at once "
            "regardless. Unset (default) uses 4 seconds."
        ),
    )
    ai_hedge_delays_ms: dict[str, PositiveInt] = Field(
        default_factory=dict,
        description=(
            "The stall threshold per AI feature, in milliseconds, as a JSON "
            "object from feature key (the keys listed on ai_fallbacks) to a "
            'whole number, e.g. ``{"availability_parse": 7000}``. A feature '
            "named here uses it in place of ai_hedge_after_seconds, so a "
            "primary model that is slower than the default threshold but "
            "healthy is not given a second, discarded call on most requests: "
            "set it above that model's usual worst answer time (its p95). "
            "An interactive call (availability_parse) not named here uses "
            "ai_hedge_after_seconds. A long call (the note keys) is raced "
            "only when named here, since the interactive default would start "
            "a second draft on nearly every request: set it above the "
            "primary's usual worst healthy answer time, e.g. 20000 for a "
            "draft that is normally done within 20 s. The value is not "
            "clamped: the next leg starts only if the threshold falls inside "
            "the call's budget (25 s interactive, 300 s long), and it gets "
            "its normal attempt timeout or what is left of the budget, "
            "whichever is less. A threshold at or past the primary's own "
            "attempt timeout (15 s for availability_parse, 180 s for a long "
            "call) means a stall is waited out to that timeout before the "
            "next leg starts. Empty (default) leaves interactive calls on "
            "ai_hedge_after_seconds and long calls unraced."
        ),
    )
    ai_efforts: dict[str, Literal["low", "medium", "high", "xhigh", "max"]] = Field(
        default_factory=dict,
        description=(
            "The reasoning effort per AI feature, as a JSON object from "
            "feature key (the keys listed on ai_fallbacks) to ``low``, "
            '``medium``, ``high``, ``xhigh`` or ``max``, e.g. ``{"chat": '
            '"low"}``. It applies to a Claude model on Vertex AI '
            "(``anthropic:``) of the 5 family, which reasons before it "
            "answers and bills that reasoning as output; at the default, "
            "which behaves like ``high``, a short reply can bill several "
            "times its visible length and wait on that reasoning before the "
            "first word. ``low`` removes most of both: on a streamed reply "
            "Haiku 5.5 went from 2.1 s to 0.7 s to first text. A feature not "
            "named here, and any model that takes no effort, is unchanged. A "
            "value outside the list fails at startup. Empty by default."
        ),
    )

    # Amazon Bedrock, for ``bedrock:``-prefixed models (most usefully as an
    # entry in ai_model_flash_fallbacks or ai_fallbacks, a second provider
    # on a second cloud).
    aws_bedrock_region: str = Field(
        default="us-east-1",
        description=(
            "AWS region Bedrock calls (and the STS role exchange) go to. A "
            "cross-region inference profile id such as "
            "``us.anthropic.claude-haiku-4-5-20251001-v1:0`` is called in "
            "its home region."
        ),
    )
    aws_bedrock_role_arn: str | None = Field(
        default=None,
        description=(
            "IAM role the backend assumes to call Bedrock, by web identity "
            "federation: it presents a Google-signed ID token for its own "
            "service account to AssumeRoleWithWebIdentity, so no AWS keys "
            "are stored. Unset (default) uses the standard AWS credential "
            "chain (environment, AWS_PROFILE, AWS_WEB_IDENTITY_TOKEN_FILE, "
            "an instance or task role)."
        ),
    )
    aws_bedrock_web_identity_audience: str = Field(
        default="sts.amazonaws.com",
        description=(
            "Audience requested for the Google ID token presented to AWS "
            "when aws_bedrock_role_arn is set."
        ),
    )

    # Anthropic's own API, for ``anthropic-direct:``-prefixed models: a
    # deployment that holds its own Anthropic key calls the API directly
    # rather than through a cloud provider.
    anthropic_direct_api_key: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "API key for ``anthropic-direct:<model>`` calls, which go to "
            "Anthropic's API directly. Deliberately not ANTHROPIC_API_KEY, "
            "which SDKs and CLIs pick up on their own: this key reaches only "
            "calls that name the ``anthropic-direct:`` prefix, from a feature "
            "listed in anthropic_direct_features. Empty (default) means the "
            "route is not configured, and such a call fails before contacting "
            "the API. A rotated key reaches calls only after a restart: the "
            "client is built once per process, with the key set at the time."
        ),
    )
    anthropic_direct_features: str = Field(
        default="",
        description=(
            "Comma-separated AI features (the labels on the usage record) "
            "allowed to call ``anthropic-direct:`` models, or ``*`` for any. "
            "A call from any other feature fails before contacting the API, "
            "so a model setting naming the prefix cannot send a feature's "
            "data somewhere the deployment did not mean it to go. Check the "
            "data processing terms that cover the key before listing a "
            "feature that sends anything sensitive. Empty (default) allows "
            "none."
        ),
    )

    @property
    def flash_fallback_models(self) -> tuple[str, ...]:
        """``ai_model_flash_fallbacks`` split into model ids, in order."""
        return tuple(m.strip() for m in self.ai_model_flash_fallbacks.split(",") if m.strip())

    def model_for(self, feature: str, default: str) -> str:
        """``feature``'s primary model: its ``ai_models`` entry, else ``default``."""
        return (self.ai_models.get(feature) or "").strip() or default

    def effort_for(self, feature: str | None) -> str | None:
        """``feature``'s reasoning effort: its ``ai_efforts`` entry, else ``None``."""
        return self.ai_efforts.get(feature) if feature else None

    def fallbacks_for(self, feature: str) -> tuple[str, ...]:
        """The fallback models ``ai_fallbacks`` names for ``feature``, in order.

        Empty for a feature it does not name. ``availability_parse`` alone
        also reads ai_model_flash_fallbacks, the setting it had before
        features were keyed; no other feature reads that list.
        """
        if feature in self.ai_fallbacks:
            return tuple(m.strip() for m in self.ai_fallbacks[feature].split(",") if m.strip())
        if feature == "availability_parse":
            return self.flash_fallback_models
        return ()

    def hedge_after_for(self, feature: str) -> float | None:
        """``feature``'s stall threshold in seconds, if one is configured.

        Its ``ai_hedge_delays_ms`` entry, else ``ai_hedge_after_seconds``;
        ``None`` when neither is set, for the caller's own default.
        """
        if feature in self.ai_hedge_delays_ms:
            return self.ai_hedge_delays_ms[feature] / 1000
        return self.ai_hedge_after_seconds

    def long_call_hedge_after_for(self, feature: str) -> float | None:
        """``feature``'s stall threshold in seconds for a long call, if one
        is configured.

        Its ``ai_hedge_delays_ms`` entry alone; ``None`` otherwise, so that a
        long call is never raced on the interactive default.
        """
        if feature in self.ai_hedge_delays_ms:
            return self.ai_hedge_delays_ms[feature] / 1000
        return None

    note_max_output_tokens: int = Field(
        default=16384,
        description=(
            "Output-token budget for structured note generation (SOAP and "
            "other registry note types). Must be generous: thinking models "
            "(e.g. gemini-3.x pro) spend part of the output budget on "
            "reasoning tokens before emitting the JSON, so a value sized for "
            "a non-thinking model truncates the note on real, full-length "
            "transcripts. On truncation the generator retries once at twice "
            "this value. Tune per-deployment via NOTE_MAX_OUTPUT_TOKENS."
        ),
    )
    note_generation_temperature: float = Field(
        default=0.0,
        description=(
            "Sampling temperature for structured note (SOAP) generation. A "
            "clinical note is faithful extraction, not creative writing: the "
            "same transcript should yield the same note, and any sampling "
            "variance is a chance to draw an unfaithful note (e.g. inflating a "
            "diagnosis). Default 0.0 for reproducibility; source attribution is "
            "already deterministic. Tune via NOTE_GENERATION_TEMPERATURE."
        ),
    )
    note_thinking_budget: int | None = Field(
        default=None,
        description=(
            "Reasoning-token cap for SOAP (Call-1) generation. None uses the "
            "model's default dynamic thinking, which on a reasoning model (e.g. "
            "gemini-3.x pro) can spend 40-100s deliberating on a task the small, "
            "flat SOAP schema does not require — the dominant latency cost. A "
            "cap looks tempting but a faithfulness-eval sweep found it both "
            "DEGRADES faithfulness (the model needs the reasoning to resist "
            "inflating a diagnosis on adversarial transcripts) AND does not "
            "reduce latency (a low cap triggers a truncation retry, doubling "
            "it). Left uncapped by default; validate against the note-generation "
            "faithfulness eval before changing. Tune via NOTE_THINKING_BUDGET."
        ),
    )
    note_source_attribution_max_output_tokens: int = Field(
        default=32768,
        description=(
            "Output-token budget for the source-attribution call (Call 2) that "
            "grounds each SOAP claim to transcript segments. This is a separate, "
            "larger budget than note generation because a thinking model shares "
            "the output budget with its reasoning tokens: on a long indexed "
            "transcript the reasoning alone can exhaust a small budget and the "
            "call truncates with zero output (the claim->segment JSON never "
            "emits). Sized so reasoning (capped by "
            "NOTE_SOURCE_ATTRIBUTION_THINKING_BUDGET) plus the mapping always "
            "fit. Tune via NOTE_SOURCE_ATTRIBUTION_MAX_OUTPUT_TOKENS."
        ),
    )
    note_source_attribution_thinking_budget: int = Field(
        default=8192,
        description=(
            "Reasoning-token cap for the source-attribution call (Call 2). "
            "Attribution is a near-mechanical claim->segment mapping, so we cap "
            "thinking rather than letting it run to the model default — an "
            "uncapped budget on a long transcript consumes the whole output "
            "window on reasoning and returns zero characters. Capping it "
            "guarantees output room (max_output_tokens minus this) and bounds "
            "latency. Tune via NOTE_SOURCE_ATTRIBUTION_THINKING_BUDGET."
        ),
    )
    # LLM quota enforcement switch for the chat primitive
    # (THERAPY-f6eg). ``off`` (the default) records usage but never
    # rejects a turn; ``on`` lets ``LlmUsageMeter.check_quota`` consult
    # tenant-config limits. Operators who want their own caps flip
    # this on and subclass the meter. See design doc §11.6.
    llm_quota_enforcement: str = Field(
        default="off",
        description=(
            "Enable LLM quota enforcement on chat turns. ``off`` "
            "(default) records usage only; ``on`` lets the meter "
            "consult tenant-config limits and reject over-quota turns."
        ),
    )

    # LLM trace telemetry (OpenInference over OTLP/HTTP).
    # Unset endpoint => the tracer stays a no-op and no spans are
    # exported, so a deployment runs with LLM tracing off until an
    # operator points this at a collector. Any OTLP/HTTP backend works
    # (Phoenix, Honeycomb, Tempo, Cloud Trace) — switching is an endpoint
    # change, not a re-instrumentation. Spans carry metadata only (model,
    # token counts, latency, error class, request/user/tenant ids); never
    # prompt or response content.
    phoenix_collector_endpoint: str = Field(
        default="",
        description=(
            "OTLP/HTTP traces endpoint for content-free LLM spans (e.g. "
            "https://collector.example/v1/traces). Unset disables export."
        ),
    )
    llm_trace_use_id_token: bool = Field(
        default=True,
        description=(
            "Authenticate trace export with a Google-minted ID token whose "
            "audience is the collector origin (Cloud Run + run.invoker). "
            "Disable for a collector using static OTEL_EXPORTER_OTLP_* headers."
        ),
    )
    llm_trace_service_name: str = Field(
        default="pablo-backend",
        description="OTel resource service.name attached to exported LLM spans.",
    )
    llm_trace_project: str = Field(
        default="",
        description=(
            "Phoenix project the exported LLM spans land in (set as the "
            "OpenInference 'openinference.project.name' resource attribute). "
            "Use a per-deployment name (e.g. one per environment) to keep "
            "traces from different deployments from mixing. Empty groups them "
            "under the collector's 'default' project."
        ),
    )

    # Clearinghouse (claim submission and eligibility checks; see app.claims)
    clearinghouse_api_key: str | None = Field(
        default=None,
        description=(
            "API key for the practice's own clearinghouse account, used by the "
            "default credential provider (see app.claims.credentials). Whether "
            "this is a test or production key is read off the key itself, not "
            "a separate setting. Unset means claim submission and eligibility "
            "checks report unavailable rather than half-working."
        ),
    )

    clearinghouse_base_url: str | None = Field(
        default=None,
        description=(
            "Origin that answers the clearinghouse API, for a deployment that "
            "is not talking to the vendor itself — the end-to-end harness's "
            "stand-in, or a recording proxy. All of the vendor's APIs are then "
            "read from this one origin under their usual version paths. Unset "
            "(the ordinary case) means the vendor's own hosts."
        ),
    )

    nppes_base_url: str | None = Field(
        default=None,
        description=(
            "Origin that answers the NPPES registry API, for a deployment "
            "that should not call CMS directly — the end-to-end harness's "
            "stand-in, or a caching proxy. Unset (the ordinary case) means "
            "the public registry itself, which needs no key."
        ),
    )

    ical_feed_base_url: str | None = Field(
        default=None,
        description=(
            "Origin that answers calendar-feed fetches instead of the "
            "provider's own host, for a deployment that should not reach "
            "SimplePractice or Sessions Health — the end-to-end harness's "
            "stand-in. A feed URL is still checked against the provider's "
            "host and path allowlist as typed; only the fetch is redirected, "
            "keeping the validated path. Unset (the ordinary case) means the "
            "provider itself."
        ),
    )

    availability_parse_base_url: str | None = Field(
        default=None,
        description=(
            "Origin that answers availability-sentence parses instead of the "
            "model — the end-to-end harness's stand-in, which returns a fixed "
            "reading for each sentence a spec types. The answer still goes "
            "through the same validation a model's does. Unset (the ordinary "
            "case) means the model."
        ),
    )

    note_generation_base_url: str | None = Field(
        default=None,
        description=(
            "Origin that drafts notes instead of the model for standalone "
            "notes and note-type previews — the end-to-end harness's "
            "stand-in, which returns a fixed draft shaped by the note type. "
            "The draft is validated as a model's would be. Unset (the "
            "ordinary case) means the model."
        ),
    )

    dictation_transcription_base_url: str | None = Field(
        default=None,
        description=(
            "Origin that transcribes a clinician's dictated clip instead of "
            "the transcription provider — the end-to-end harness's stand-in, "
            "which answers every clip with the same words. Unset (the "
            "ordinary case) means the configured provider."
        ),
    )

    model_standin_practices_raw: str = Field(
        default="",
        alias="MODEL_STANDIN_PRACTICES",
        description=(
            "Comma-separated practice ids whose model calls go to "
            "MODEL_STANDIN_BASE_URL instead of a model: structured calls, "
            "chat answers and dictation transcription. For a deployment that "
            "runs automated suites under practices of its own and wants their "
            "calls deterministic and free, while every other practice keeps "
            "its real models. Empty (default): no practice is routed. "
            "Configure per-deployment; requires MODEL_STANDIN_BASE_URL."
        ),
    )

    model_standin_base_url: str = Field(
        default="",
        description=(
            "Base URL of the stand-in that answers the model calls of the "
            "practices in MODEL_STANDIN_PRACTICES (scripts/fake_llm.py serves "
            "it under /standin): POST {base}/v1/structured, {base}/v1/chat and "
            "{base}/v1/transcribe. Refused without a practice list, since it "
            "would route no one."
        ),
    )

    @property
    def model_standin_practices(self) -> frozenset[str]:
        """Parse comma-separated MODEL_STANDIN_PRACTICES into a set."""
        raw = self.model_standin_practices_raw
        return frozenset(p.strip() for p in raw.split(",") if p.strip())

    @model_validator(mode="after")
    def _validate_model_standin(self) -> "Settings":
        """Both halves of the model stand-in, or neither.

        Not tied to ENVIRONMENT, unlike the per-feature stand-in origins: this
        one reaches only the practices it names, so a deployment run in
        production mode can route its own test practices and no one else's.
        """
        if self.model_standin_practices and not self.model_standin_base_url:
            raise ValueError("MODEL_STANDIN_PRACTICES requires MODEL_STANDIN_BASE_URL")
        if self.model_standin_base_url and not self.model_standin_practices:
            raise ValueError(
                "MODEL_STANDIN_BASE_URL is set but MODEL_STANDIN_PRACTICES names no practice"
            )
        return self

    clearinghouse_webhook_secret: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "Signing secret of the clearinghouse event destination that posts "
            "transaction events to /api/webhooks/clearinghouse. Unset rejects "
            "every delivery; acknowledgements then arrive by the status poll "
            "alone."
        ),
    )
    clearinghouse_webhook_secret_previous: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "Optional outgoing secret for the same event destination, accepted "
            "alongside the current one while rotating so no delivery is "
            "dropped mid-rotation. Clear it once the rotation is done."
        ),
    )
    claims_pipeline_enabled: bool = Field(
        default=True,
        description=(
            "Run the claims pipeline (submit validated claims, poll for "
            "acknowledgements, raise stalled and deadline alerts) inside the "
            "API process every CLAIMS_PIPELINE_INTERVAL_MINUTES. A deployment "
            "with its own scheduler turns this off and runs "
            "python -m app.jobs.claims_pipeline on a schedule instead."
        ),
    )
    claims_pipeline_interval_minutes: int = Field(
        default=5,
        ge=1,
        description="How often the in-process claims pipeline runs.",
    )

    hold_first_claim_to_payer: bool = Field(
        default=False,
        description=(
            "Hold the first claim to each payer in `in_review` until a person "
            "releases it. Everything payer-specific is unproven until a claim "
            "actually goes, and a mistake comes back as a denial days later "
            "with every claim since made the same way. OFF by default: a hold "
            "nobody clears is a claim that never gets filed, which is worse "
            "than the denial it guards against, so a deployment has to mean it."
        ),
    )

    eligibility_check_task_queue: str = Field(
        default="pablo-soap-generation",
        description=(
            "Cloud Tasks queue for the eligibility check that runs on its own "
            "after coverage lands (intake, chart save). Reuses the "
            "pablo-soap-generation queue for the same reason document finalize "
            "does: same IAM, same retry profile, no new infra."
        ),
    )

    # AssemblyAI (batch transcription for SOAP pipeline)
    assemblyai_api_key: SecretStr = Field(
        default=SecretStr(""),
        description="AssemblyAI API key (used when transcription_provider='assemblyai')",
    )
    assemblyai_speech_model: str = Field(
        default="best",
        description="AssemblyAI speech model, e.g. best, nano, slam-1.",
    )
    assemblyai_medical_speech_model: str = Field(
        default="universal-3-5-pro",
        description="AssemblyAI pre-recorded model used with Medical Mode for prescribers.",
    )
    assemblyai_vad_enabled: bool = Field(
        default=False,
        description=(
            "Pre-trim each channel to speech-only regions before submitting "
            "(one job/channel, timestamps remapped). Requires decodable PCM/WAV; "
            "compressed uploads are always submitted whole. Off by default: the "
            "whole file is submitted per channel, which keeps the submit path "
            "simple. Turn on to trade a small recognition/cost win for that "
            "complexity once volume warrants it."
        ),
    )
    assemblyai_speaker_labels_channels: list[str] = Field(
        default_factory=list,
        description=(
            "Channels ('Therapist' / 'Client') submitted with AssemblyAI's "
            "speaker_labels option, so several people talking on one channel "
            'are told apart in the transcript (e.g. "Client A", "Client '
            'B"). Comma-separated in the environment, e.g. '
            "ASSEMBLYAI_SPEAKER_LABELS_CHANNELS=Client. Empty (default) keeps "
            "today's one-speaker-per-channel behavior."
        ),
    )

    assemblyai_chart_keyterms: bool = Field(
        default=False,
        description=(
            "Send each session's vocabulary to AssemblyAI as keyterms_prompt: the "
            "client's medication and allergy names from the chart, generic and "
            "brand, at most 200 words (app.drug_names.keyterms). A session whose "
            "chart names nothing is sent none. Off (default) sends no vocabulary."
        ),
    )

    @field_validator("assemblyai_speaker_labels_channels", mode="before")
    @classmethod
    def _parse_speaker_labels_channels(cls, v: object) -> object:
        if isinstance(v, str):
            return [c.strip() for c in v.split(",") if c.strip()]
        return v

    # Calendar Auto-Sync (Cloud Scheduler + Cloud Tasks)
    calendar_auto_sync_enabled: bool = Field(
        default=True,
        description="Enable periodic calendar sync via Cloud Scheduler",
    )
    calendar_sync_max_consecutive_failures: int = Field(
        default=5,
        description="Disable auto-sync for a feed after this many consecutive failures",
    )
    calendar_sync_task_queue: str = Field(
        default="pablo-calendar-sync",
        description="Cloud Tasks queue name for calendar sync fan-out",
    )
    calendar_sync_task_location: str = Field(
        default="us-central1",
        description="Cloud Tasks queue region",
    )

    # Google Calendar Integration
    google_calendar_client_id: str = Field(
        default="",
        description="Google OAuth client ID for Calendar integration",
    )
    google_calendar_client_secret: SecretStr = Field(
        default=SecretStr(""),
        description="Google OAuth client secret for Calendar integration",
    )
    google_calendar_encryption_key: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "AES-256 encryption key (base64-encoded, 32 bytes) for "
            "encrypting OAuth tokens at rest. HIPAA requirement."
        ),
    )
    google_calendar_base_url: str | None = Field(
        default=None,
        description=(
            "Origin that stands in for Google's OAuth and Calendar endpoints, "
            "for a deployment that should not talk to Google — the "
            "end-to-end harness's stand-in. The three hosts are then served "
            "from this one origin under their usual paths: /o/oauth2/auth, "
            "/token and /calendar/v3/. Refused outside a development "
            "environment (see _validate_deployment_posture), and ignored by "
            "the provider even then unless the environment is development. "
            "A plain-HTTP origin also needs OAUTHLIB_INSECURE_TRANSPORT=1 in "
            "the process environment, which relaxes EVERY oauthlib flow in "
            "the process; neither belongs anywhere near a real deployment. "
            "Unset (the ordinary case) means Google itself."
        ),
    )
    # Weekly practice copy to the practice's own Google Drive, with its own OAuth client
    # and token key; off unless both the client id and the key are set.
    google_drive_client_id: str = Field(default="", description="Google OAuth client ID for Drive")
    google_drive_client_secret: SecretStr = Field(
        default=SecretStr(""), description="Google OAuth client secret for Drive"
    )
    google_drive_encryption_key: SecretStr = Field(
        default=SecretStr(""), description="AES-256 key (base64, 32 bytes) for the Drive token"
    )
    google_drive_base_url: str | None = Field(
        default=None,
        description="Stand-in origin for Google's OAuth and Drive (e2e); development only.",
    )
    google_meet_link_wait_seconds: float = Field(
        default=2.0,
        ge=0,
        le=10,
        description=(
            "How long saving a Google Meet appointment may wait for the Meet "
            "link when Google is still making the conference, so the link is "
            "on the appointment the save returns. Past this the save returns "
            "without it and the link is read once more shortly after. 0 never "
            "waits."
        ),
    )
    calendar_sync_rate_per_min: int = Field(
        default=2,
        ge=1,
        description=(
            "Max on-demand calendar passes (POST /api/calendar/sync) per user "
            "per minute. A pass reads Google and follows what it finds, so a "
            "caller looping it would hold a worker and spend the account's "
            "quota; the schedule already runs one every fifteen minutes."
        ),
    )

    # Telehealth
    #
    # Pablo hosts no video of its own. A practice brings the room it already
    # uses and already has an agreement with, and these settings say which of
    # those rooms this deployment is able to offer.
    #: Declared as a STRING, not a list, and read through
    #: :attr:`telehealth_provider_names`.
    #:
    #: pydantic-settings JSON-decodes any field whose annotation is a complex
    #: type before a validator can see it, so a list field set to
    #: ``manual,doxy_me`` in the environment does not fall back to a
    #: comma-split — it refuses to build Settings at all, and the process
    #: never starts. A string field takes whatever the environment says and
    #: the splitting happens where it can be read.
    telehealth_providers_enabled: str = Field(
        default="manual",
        description=(
            "Which meeting providers this deployment offers, comma-separated, "
            "from google_meet, zoom, doxy_me and manual. Listing one is not "
            "the same as a clinician having connected it — a provider with no "
            "connection behind it is not offered."
        ),
    )
    telehealth_join_window_before_minutes: int = Field(
        default=15,
        ge=0,
        le=1440,
        description=(
            "How long before the start a join link is offered. The link stays "
            "offered until the scheduled end."
        ),
    )
    telehealth_include_join_link_in_reminders: bool = Field(
        default=True,
        description=(
            "Let messages to clients carry a video appointment's join link. "
            "On by default, and each practice can still turn it off for its "
            "own clients. Off sends no link to anybody, whatever a practice "
            "chose: the switch for a deployment that must never put one in a "
            "message."
        ),
    )
    telehealth_doxy_clinic_features: bool = Field(
        default=False,
        description=(
            "Compose doxy.me room URLs with the Clinic check-in parameters. "
            "Off gives the plain room URL, which every doxy.me plan accepts."
        ),
    )
    telehealth_doxy_webhook_secret: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "Shared secret for the doxy.me webhook receiver. The receiver is "
            "disabled — 404 — until this is set."
        ),
    )
    zoom_client_id: str = Field(
        default="",
        description="Zoom OAuth client id for the deployment's Zoom app",
    )
    zoom_client_secret: SecretStr = Field(
        default=SecretStr(""),
        description="Zoom OAuth client secret for the deployment's Zoom app",
    )

    @property
    def telehealth_provider_names(self) -> tuple[str, ...]:
        """The configured provider names, as written. Never normalised here.

        Reading what the deployment said is this property's whole job;
        deciding which of those names the engine recognises belongs to
        ``app.services.telehealth.enabled_provider_ids``, so a typo costs one
        provider rather than the ability to start.
        """
        return tuple(
            name.strip() for name in self.telehealth_providers_enabled.split(",") if name.strip()
        )

    @property
    def redis_url(self) -> str:
        """Construct Redis connection URL."""
        protocol = "rediss" if self.redis_ssl else "redis"
        password_part = (
            f":{self.redis_password.get_secret_value()}@"
            if self.redis_password.get_secret_value()
            else ""
        )
        return f"{protocol}://{password_part}{self.redis_host}:{self.redis_port}/{self.redis_db}"

    @property
    def is_saas(self) -> bool:
        """Check if running as a hosted edition (Solo or Practice)."""
        return self.pablo_edition in ("solo", "practice")

    @property
    def is_core(self) -> bool:
        """Check if running as self-hosted open-source (Pablo Core)."""
        return self.pablo_edition == "core"

    @property
    def is_development(self) -> bool:
        """Check if running in development environment."""
        return self.environment == "development"

    @property
    def is_production(self) -> bool:
        """Check if running in production environment."""
        return self.environment == "production"

    @property
    def is_prod_project(self) -> bool:
        """True if running against the production project.

        Keys on the PROJECT id, not the environment string: a deployment may
        deliberately run non-prod projects with ENVIRONMENT=production so
        every code path behaves exactly as it will in production, and this
        property's only consumers are the reserved test-identity bypasses —
        which must be scoped by which project holds real data, not by how
        the environment is labeled. A deployment with no project id at all
        (self-hosted off GCP) falls back to the environment string, so
        "production" still means no test bypasses there.
        """
        if self.gcp_project_id:
            return bool(_PROD_PROJECT_PATTERN.search(self.gcp_project_id))
        return self.environment == "production"

    @property
    def reserved_test_identities_honoured(self) -> bool:
        """The reserved addresses work only where asked for, and never in production."""
        return self.allow_reserved_test_identities and not self.is_prod_project

    @property
    def reserved_e2e_email_pattern(self) -> re.Pattern[str] | None:
        """The e2e address shape the audit review treats as internal; None where not honoured."""
        return E2E_EMAIL_PATTERN if self.reserved_test_identities_honoured else None

    @property
    def effective_firebase_project_id(self) -> str:
        """Firebase project ID, falling back to GCP project ID."""
        return self.firebase_project_id or self.gcp_project_id


@lru_cache
def get_settings() -> Settings:
    """Get cached application settings."""
    return Settings()


def log_startup_posture(settings: Settings, logger: logging.Logger) -> None:
    """Log a one-line summary of the security-relevant startup posture.

    An operator scanning boot logs should be able to see at a glance
    whether MFA, the signup allowlist, Redis-backed shared state, DPoP
    proof enforcement, and the test-identity bypass are on, without
    grepping for each setting individually. Booleans and counts only —
    no PHI, no secrets.
    """
    cors_origin_count = len([o for o in settings.cors_origins.split(",") if o.strip()])
    # Whether an outside service is being answered by something other than
    # itself. Each is a legitimate proxy on some deployments and a stand-in
    # on the end-to-end stack; the feed origin is refused outside development
    # (see _validate_deployment_posture) and is here so a boot log says so.
    # The model stand-in is reported as how many practices it routes, never
    # which ones.
    logger.info(
        "startup posture: mfa=%s restrict_signups=%s use_redis=%s "
        "dpop=%s cors_origins=%d "
        "nppes_origin_override=%s clearinghouse_origin_override=%s "
        "ical_feed_origin_override=%s google_calendar_origin_override=%s "
        "model_standin_practices=%d model_standin_origin=%s",
        settings.require_mfa,
        settings.restrict_signups,
        settings.use_redis,
        settings.enable_dpop_validation,
        cors_origin_count,
        bool(settings.nppes_base_url),
        bool(settings.clearinghouse_base_url),
        bool(settings.ical_feed_base_url),
        bool(settings.google_calendar_base_url),
        len(settings.model_standin_practices),
        bool(settings.model_standin_base_url),
    )
    if not settings.use_redis and not settings.is_development:
        # Every rate-limit window lives in one process, so each replica
        # grants the full budget again and a restart clears it. Right for a
        # single-instance self-host, which is why this is a warning and not
        # a refusal; wrong, silently, for anything that scales out.
        logger.warning(
            "Rate limits are kept in memory (USE_REDIS=false): each replica "
            "enforces its own budget and a restart resets it. Set USE_REDIS=true "
            "for any deployment running more than one instance."
        )


# Global settings instance for backwards compatibility
# Prefer using get_settings() for dependency injection
settings = get_settings()
