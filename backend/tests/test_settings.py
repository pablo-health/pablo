# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Tests for Settings."""

from __future__ import annotations

import logging

import pytest
from app.settings import Settings, log_startup_posture


def _make(**overrides: object) -> Settings:
    return Settings(
        database_url="postgresql://x:x@localhost:5432/x",
        **overrides,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    "project_id",
    [
        "pablohealth-prod",
        "pablohealth-production",
        "pablohealth-prod1",
        "pablohealth-prod2",
    ],
)
def test_is_prod_project_matches_prod_variants(project_id: str) -> None:
    assert _make(environment="staging", gcp_project_id=project_id).is_prod_project


@pytest.mark.parametrize(
    "project_id",
    [
        "pablohealth-dev",
        "pablohealth-staging",
        "pablohealth-pentest",
        "pablohealth-test",
        "pablohealth-reproduction",
        "pablohealth-approved",
        "pablohealth-product-dev",
        "pablohealth-prod-us",
        "",
    ],
)
def test_is_prod_project_rejects_non_prod_variants(project_id: str) -> None:
    assert not _make(environment="staging", gcp_project_id=project_id).is_prod_project


def test_is_prod_project_keys_on_project_not_environment_label() -> None:
    """A non-prod project may run ENVIRONMENT=production on purpose (so every
    code path behaves as it will in production). That label must NOT make the
    project count as prod — this property only gates the reserved
    test-identity bypasses, which scope by which project holds real data."""
    assert not _make(environment="production", gcp_project_id="pablohealth-dev").is_prod_project


def test_is_prod_project_environment_fallback_without_project_id() -> None:
    """Self-hosted off GCP (no project id): the environment string is the only
    signal left, and "production" must still mean no test bypasses."""
    assert _make(environment="production", gcp_project_id="").is_prod_project
    assert not _make(environment="development", gcp_project_id="").is_prod_project


def test_is_prod_project_default_is_false() -> None:
    assert not _make(environment="development").is_prod_project


def test_reserved_test_identities_are_off_unless_asked_for() -> None:
    """The self-hosted installer names projects ``pablo-<hex>``, which does
    not read as production, so the project name cannot be the only guard."""
    settings = _make(environment="production", gcp_project_id="pablo-a1b2c3")
    assert not settings.is_prod_project
    assert not settings.allow_reserved_test_identities
    assert not settings.reserved_test_identities_honoured


def test_reserved_test_identities_need_the_setting_and_a_non_production_project() -> None:
    asked = {"allow_reserved_test_identities": True}
    assert _make(gcp_project_id="pablohealth-dev", **asked).reserved_test_identities_honoured
    assert not _make(gcp_project_id="pablohealth-prod", **asked).reserved_test_identities_honoured
    assert not _make(gcp_project_id="pablohealth-dev").reserved_test_identities_honoured


def test_the_e2e_pattern_is_withheld_where_reserved_identities_are_not_honoured() -> None:
    asked = {"allow_reserved_test_identities": True}
    assert _make(gcp_project_id="pablohealth-dev", **asked).reserved_e2e_email_pattern
    assert _make(gcp_project_id="pablohealth-prod", **asked).reserved_e2e_email_pattern is None
    assert _make(gcp_project_id="pablohealth-dev").reserved_e2e_email_pattern is None


def test_internal_actor_user_ids_default_is_empty() -> None:
    assert _make().internal_actor_user_ids == set()


def test_internal_actor_user_ids_parses_and_strips() -> None:
    settings = _make(INTERNAL_ACTOR_USER_IDS=" bot-1 , bot-2 ,, ")
    assert settings.internal_actor_user_ids == {"bot-1", "bot-2"}


def test_assemblyai_speaker_labels_channels_default_is_empty() -> None:
    assert _make().assemblyai_speaker_labels_channels == []


def test_assemblyai_speaker_labels_channels_parses_and_strips() -> None:
    settings = _make(assemblyai_speaker_labels_channels=" Client , , ")
    assert settings.assemblyai_speaker_labels_channels == ["Client"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"debug": True},
        {"require_mfa": False},
        {"debug": True, "require_mfa": False},
    ],
)
def test_debug_and_mfa_bypass_rejected_outside_development(
    overrides: dict[str, object],
) -> None:
    with pytest.raises(ValueError, match="ENVIRONMENT=development"):
        _make(environment="production", **overrides)


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_debug_and_mfa_bypass_rejected_in_staging_too(environment: str) -> None:
    with pytest.raises(ValueError, match="ENVIRONMENT=development"):
        _make(environment=environment, debug=True)


def test_debug_and_mfa_bypass_allowed_in_development() -> None:
    settings = _make(environment="development", debug=True, require_mfa=False)
    assert settings.debug
    assert not settings.require_mfa


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_feed_origin_override_rejected_outside_development(environment: str) -> None:
    with pytest.raises(ValueError, match="ICAL_FEED_BASE_URL must not be set"):
        _make(environment=environment, ical_feed_base_url="http://fake-ical:8082")


def test_feed_origin_override_allowed_in_development() -> None:
    settings = _make(environment="development", ical_feed_base_url="http://fake-ical:8082")
    assert settings.ical_feed_base_url == "http://fake-ical:8082"


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_availability_parse_override_rejected_outside_development(environment: str) -> None:
    with pytest.raises(ValueError, match="AVAILABILITY_PARSE_BASE_URL must not be set"):
        _make(environment=environment, availability_parse_base_url="http://fake-llm:8083")


def test_availability_parse_override_allowed_in_development() -> None:
    settings = _make(environment="development", availability_parse_base_url="http://fake-llm:8083")
    assert settings.availability_parse_base_url == "http://fake-llm:8083"


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_note_generation_override_rejected_outside_development(environment: str) -> None:
    with pytest.raises(ValueError, match="NOTE_GENERATION_BASE_URL must not be set"):
        _make(environment=environment, note_generation_base_url="http://fake-llm:8083/notes")


def test_note_generation_override_allowed_in_development() -> None:
    settings = _make(
        environment="development", note_generation_base_url="http://fake-llm:8083/notes"
    )
    assert settings.note_generation_base_url == "http://fake-llm:8083/notes"


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_google_origin_override_rejected_outside_development(environment: str) -> None:
    with pytest.raises(ValueError, match="GOOGLE_CALENDAR_BASE_URL must not be set"):
        _make(environment=environment, google_calendar_base_url="http://localhost:8090")


def test_google_origin_override_allowed_in_development() -> None:
    settings = _make(environment="development", google_calendar_base_url="http://localhost:8090")
    assert settings.google_calendar_base_url == "http://localhost:8090"


def test_proxyable_origins_are_allowed_in_production_and_reported(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A caching proxy for the registry, or a recording proxy for the
    # clearinghouse, is a deployment's own business; the boot log says so.
    settings = _make(
        environment="production",
        nppes_base_url="https://nppes-cache.internal/",
        clearinghouse_base_url="https://clearinghouse-proxy.internal",
    )
    logger = logging.getLogger("app.settings.test_origin_posture")
    with caplog.at_level(logging.INFO, logger=logger.name):
        log_startup_posture(settings, logger)
    [record] = [r for r in caplog.records if r.name == logger.name and r.levelno == logging.INFO]
    message = record.getMessage()
    assert "nppes_origin_override=True" in message
    assert "clearinghouse_origin_override=True" in message
    assert "ical_feed_origin_override=False" in message
    assert "google_calendar_origin_override=False" in message


def test_log_startup_posture_emits_summary_line(caplog: pytest.LogCaptureFixture) -> None:
    settings = _make(environment="development")
    logger = logging.getLogger("app.settings.test_startup_posture")
    with caplog.at_level(logging.INFO, logger=logger.name):
        log_startup_posture(settings, logger)
    [record] = [r for r in caplog.records if r.name == logger.name]
    message = record.getMessage()
    assert "startup posture" in message
    assert "mfa=True" in message
    assert "restrict_signups=False" in message
    assert "use_redis=False" in message
    assert "dpop=False" in message
    assert "cors_origins=1" in message
    assert "nppes_origin_override=False" in message
    assert "clearinghouse_origin_override=False" in message
    assert "ical_feed_origin_override=False" in message
    assert "google_calendar_origin_override=False" in message
    assert "model_standin_practices=0" in message
    assert "model_standin_origin=False" in message


def test_startup_posture_counts_model_standin_practices_without_naming_them(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _make(
        environment="production",
        MODEL_STANDIN_PRACTICES="practice-one, practice-two",
        model_standin_base_url="http://stand-in.internal/standin",
    )
    logger = logging.getLogger("app.settings.test_model_standin_posture")
    with caplog.at_level(logging.INFO, logger=logger.name):
        log_startup_posture(settings, logger)
    [record] = [r for r in caplog.records if r.name == logger.name and r.levelno == logging.INFO]
    message = record.getMessage()
    assert "model_standin_practices=2" in message
    assert "model_standin_origin=True" in message
    assert "practice-one" not in message
    assert "stand-in.internal" not in message


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_in_memory_rate_limits_warn_outside_development(
    environment: str, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _make(environment=environment, use_redis=False)
    logger = logging.getLogger("app.settings.test_in_memory_limits")
    with caplog.at_level(logging.INFO, logger=logger.name):
        log_startup_posture(settings, logger)
    [warning] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "USE_REDIS=false" in warning.getMessage()


@pytest.mark.parametrize(
    ("environment", "use_redis"),
    [("development", False), ("production", True)],
)
def test_in_memory_rate_limits_do_not_warn_in_development_or_with_redis(
    environment: str, use_redis: bool, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _make(environment=environment, use_redis=use_redis)
    logger = logging.getLogger("app.settings.test_in_memory_limits")
    with caplog.at_level(logging.INFO, logger=logger.name):
        log_startup_posture(settings, logger)
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]
