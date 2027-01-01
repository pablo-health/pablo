# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which services outside the database may receive client data, read from settings.

The attestation used to say, as a fixed sentence, that no client data leaves
one cloud project. That is a property of a deployment's configuration, not of
the code: a deployment can switch on a transcription provider, a second model
provider, a clearinghouse, a mail server. So the report builds the list from the
settings of the process that generates it.

Each row names the settings it reads. ``NOT_A_RECIPIENT`` lists the settings
that look like they name a provider and do not put client data anywhere, with
the reason. A test walks ``Settings`` and fails when a provider-shaped setting
is in neither, so a new integration cannot ship without a row or a reason.

What this cannot see: an adapter a deployment adds in code (its own mail or
text-message gateway, a model provider registered by an extension). The report
says so next to the table.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..services.llm_provider import LLMProvider

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..settings import Settings

_MODEL_SETTINGS = (
    "ai_model",
    "ai_model_flash",
    "ai_model_flash_fallbacks",
    "ai_models",
    "ai_fallbacks",
    "ehr_navigate_model",
)
_MODEL_TEXT = (
    "The text a model is asked about: session transcripts, note drafts, questions "
    "and the chart extracts they draw on"
)
# Model ids with one of these prefixes, or with none, are called on Vertex AI.
_VERTEX_PREFIXES = frozenset({LLMProvider.GOOGLE, LLMProvider.ANTHROPIC, LLMProvider.MISTRALAI})
_MEETING_PROVIDERS = frozenset({"google_meet", "zoom", "doxy_me"})
# Each replaces a real service with another origin; what it is sent is what that
# service would have been sent.
_STAND_IN_SETTINGS = (
    "note_generation_base_url",
    "availability_parse_base_url",
    "dictation_transcription_base_url",
    "model_standin_base_url",
    "clearinghouse_base_url",
    "google_calendar_base_url",
    "google_drive_base_url",
    "ical_feed_base_url",
    "aws_s3_endpoint_url",
    "gcs_api_endpoint",
    "gcs_signed_url_endpoint",
    "portal_sms_capture_url",
)


@dataclass(frozen=True)
class OutsideService:
    """One service that receives client data when ``switched_on`` says so."""

    name: str
    receives: str
    reads: tuple[str, ...]
    switched_on: Callable[[Settings], bool]


def model_ids(settings: Settings) -> list[str]:
    """Every model id the settings name, primary or fallback."""
    listed = [
        settings.ai_model,
        settings.ai_model_flash,
        settings.ai_model_flash_fallbacks,
        settings.ehr_navigate_model,
        *settings.ai_models.values(),
        *settings.ai_fallbacks.values(),
    ]
    return [m.strip() for entry in listed for m in (entry or "").split(",") if m.strip()]


def _prefix(model: str) -> str:
    provider, sep, _ = model.partition(":")
    return provider if sep else ""


def _on_vertex(settings: Settings) -> bool:
    return any(_prefix(m) in _VERTEX_PREFIXES or not _prefix(m) for m in model_ids(settings))


def _names(prefix: str) -> Callable[[Settings], bool]:
    return lambda settings: any(_prefix(m) == prefix for m in model_ids(settings))


def other_model_prefixes(settings: Settings) -> list[str]:
    """Provider prefixes on configured models that this codebase does not know."""
    known = {p.value for p in LLMProvider}
    return sorted({_prefix(m) for m in model_ids(settings)} - known - {""})


def _anthropic_direct(settings: Settings) -> bool:
    # Without the key the route is not configured and the call fails before it is sent.
    return _names(LLMProvider.ANTHROPIC_DIRECT)(settings) and bool(
        settings.anthropic_direct_api_key.get_secret_value()
    )


def _transcription(settings: Settings) -> bool:
    return settings.transcription_enabled and settings.transcription_provider == "assemblyai"


def _meetings(settings: Settings) -> bool:
    offered = {p.strip() for p in settings.telehealth_providers_enabled.split(",")}
    return bool(offered & _MEETING_PROVIDERS)


def _stand_in(settings: Settings) -> bool:
    return any(getattr(settings, name) for name in _STAND_IN_SETTINGS)


SERVICES: tuple[OutsideService, ...] = (
    OutsideService(
        name="AI models on Google Cloud Vertex AI",
        receives=_MODEL_TEXT,
        reads=_MODEL_SETTINGS,
        switched_on=_on_vertex,
    ),
    OutsideService(
        name="AI models on Amazon Bedrock",
        receives=_MODEL_TEXT,
        reads=(*_MODEL_SETTINGS, "aws_bedrock_role_arn"),
        switched_on=_names(LLMProvider.BEDROCK),
    ),
    OutsideService(
        name="AI models on Anthropic's API",
        receives=_MODEL_TEXT,
        reads=(*_MODEL_SETTINGS, "anthropic_direct_api_key"),
        switched_on=_anthropic_direct,
    ),
    OutsideService(
        name="Transcription by AssemblyAI",
        receives="Session audio and dictated clips",
        reads=("transcription_enabled", "transcription_provider", "assemblyai_api_key"),
        switched_on=_transcription,
    ),
    OutsideService(
        name="Text recognition by Google Document AI",
        receives="Pages of uploaded documents that need their text read",
        reads=("allow_document_ai_ocr",),
        switched_on=lambda settings: settings.allow_document_ai_ocr,
    ),
    OutsideService(
        name="File storage on Google Cloud Storage",
        receives="Uploaded files, documents and recordings",
        reads=("file_storage_provider",),
        switched_on=lambda settings: settings.file_storage_provider == "gcs",
    ),
    OutsideService(
        name="File storage on Amazon S3 or a compatible store",
        receives="Uploaded files, documents and recordings",
        reads=("file_storage_provider",),
        switched_on=lambda settings: settings.file_storage_provider == "s3",
    ),
    OutsideService(
        name="Email through an SMTP server",
        receives="Email addresses of clients and clinicians, and the messages sent to them",
        reads=("email_backend", "portal_invite_delivery", "smtp_host"),
        switched_on=lambda settings: (
            "smtp" in (settings.email_backend, settings.portal_invite_delivery)
        ),
    ),
    OutsideService(
        name="Card payments by Stripe",
        receives="What a card payment needs: the payer's card and contact details, and amounts",
        reads=("stripe_secret_key",),
        switched_on=lambda settings: bool(settings.stripe_secret_key.get_secret_value()),
    ),
    OutsideService(
        name="Claims clearinghouse",
        receives="Claims and eligibility checks: identity, insurance, diagnoses and services",
        reads=("clearinghouse_api_key",),
        switched_on=lambda settings: bool(settings.clearinghouse_api_key),
    ),
    OutsideService(
        name="Google Calendar",
        receives="Appointment times and titles, on a clinician's connected calendar",
        reads=("google_calendar_client_id",),
        switched_on=lambda settings: bool(settings.google_calendar_client_id),
    ),
    OutsideService(
        name="Google Drive",
        receives="The records a practice chooses to copy to its own Drive",
        reads=("google_drive_client_id",),
        switched_on=lambda settings: bool(settings.google_drive_client_id),
    ),
    OutsideService(
        name="Video meetings (Google Meet, Zoom, Doxy.me)",
        receives="Meeting times, and the session itself is held there",
        reads=("telehealth_providers_enabled", "zoom_client_id"),
        switched_on=_meetings,
    ),
    OutsideService(
        name="A stand-in origin in place of a real service",
        receives="Whatever the service it stands in for would have received",
        reads=_STAND_IN_SETTINGS,
        switched_on=_stand_in,
    ),
)

#: Settings that look like they name a provider and send no client data, and why.
NOT_A_RECIPIENT: dict[str, str] = {
    "backend_base_url": "this service's own address",
    "portal_web_base_url": "this deployment's own web address",
    "captcha_provider": "checks a visitor to the public booking page; no client record",
    "turnstile_secret_key": "the key for that visitor check",
    "practice_domain_site_backend": "where a practice's public website is served from",
    "practice_domain_connect_provider_id": "the name a domain set-up template is published under",
    "portal_sms_gateway": (
        "the built-in choices only write a code to the log or to the capture "
        "origin, which is listed as a stand-in; refused outside development"
    ),
    "phoenix_collector_endpoint": (
        "model call timings, token counts and ids; never the text sent or returned"
    ),
    "nppes_base_url": "public registry lookups about clinicians, not clients",
}


def provider_shaped(name: str) -> bool:
    """Whether a setting's name suggests it names or reaches an outside service."""
    fragments = (
        "provider",
        "api_key",
        "secret_key",
        "client_id",
        "gateway",
        "collector",
        "role_arn",
        "delivery",
    )
    endings = ("_backend", "_base_url", "_endpoint", "_endpoint_url", "capture_url")
    return any(f in name for f in fragments) or name.endswith(endings) or name == "smtp_host"


def configured_services(settings: Settings) -> list[OutsideService]:
    """The rows that are switched on, in the order they are declared."""
    return [service for service in SERVICES if service.switched_on(settings)]
