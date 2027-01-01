# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which services outside the database may receive client data, read from settings.

The attestation used to say, as a fixed sentence, that no client data leaves
one cloud project. That is a property of a deployment's configuration, not of
the code: a deployment can switch on a transcription provider, a second model
provider, a clearinghouse, a mail server. So the report builds the list from the
settings of the process that generates it.

Each row names the settings it reads, and reads the deployment's choice of
provider, never whether a key is present: the job that writes the report is
not given vendor secrets. ``CREDENTIALS`` lists the keys, each against the row
whose service it unlocks. ``NOT_A_RECIPIENT`` lists the settings that look like
they name a provider and do not put client data anywhere, with the reason. A
test walks ``Settings`` and fails when a setting whose name has one of the
shapes in :func:`provider_shaped` is in none of the three. That is a check on
names: it catches a new integration whose setting is named like the ones
before it (a provider, a key, a client id, an address), and it cannot see one
named some other way. A reviewer still has to ask where a new call goes.

What settings cannot show is an adapter a deployment adds in code (its own mail
or text-message gateway, a model provider registered by an extension). A
deployment names those itself, in ``ATTESTATION_NAMED_SERVICES``, and they are
printed as named, not detected.
"""

from __future__ import annotations

import json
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
        reads=_MODEL_SETTINGS,
        switched_on=_names(LLMProvider.BEDROCK),
    ),
    OutsideService(
        name="AI models on Anthropic's API",
        receives=_MODEL_TEXT,
        reads=_MODEL_SETTINGS,
        switched_on=_names(LLMProvider.ANTHROPIC_DIRECT),
    ),
    OutsideService(
        name="Transcription by AssemblyAI",
        receives="Session audio and dictated clips",
        reads=("transcription_enabled", "transcription_provider"),
        switched_on=_transcription,
    ),
    OutsideService(
        name="Text recognition by Google Document AI",
        receives="Pages of uploaded documents that need their text read",
        reads=("allow_document_ai_ocr",),
        switched_on=lambda settings: settings.allow_document_ai_ocr,
    ),
    OutsideService(
        name="Malware scanning of uploaded files",
        receives="Files clients and clinicians upload",
        reads=("malware_scanner", "malware_scanner_url"),
        switched_on=lambda settings: settings.malware_scanner == "http",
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
        reads=("email_backend", "portal_invite_delivery"),
        switched_on=lambda settings: (
            "smtp" in (settings.email_backend, settings.portal_invite_delivery)
        ),
    ),
    OutsideService(
        name="Card payments by Stripe",
        receives="What a card payment needs: the payer's card and contact details, and amounts",
        # The publishable key is public by design and sits in the browser; it is
        # the deployment's choice to take cards, not a secret.
        reads=("stripe_patient_billing_publishable_key",),
        switched_on=lambda settings: bool(settings.stripe_patient_billing_publishable_key),
    ),
    OutsideService(
        # No setting but the account's key says a clearinghouse is in use, and a
        # practice can hold an account of its own. So the row is always shown.
        name="Claims clearinghouse, once the deployment or a practice connects an account",
        receives="Claims and eligibility checks: identity, insurance, diagnoses and services",
        reads=(),
        switched_on=lambda _settings: True,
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
        reads=("telehealth_providers_enabled",),
        switched_on=_meetings,
    ),
    OutsideService(
        name="A stand-in origin in place of a real service",
        receives="Whatever the service it stands in for would have received",
        reads=_STAND_IN_SETTINGS,
        switched_on=_stand_in,
    ),
)

#: Keys and identities, each against the row whose service it unlocks. No row
#: reads one: a job is not given vendor secrets, so their absence says nothing.
CREDENTIALS: dict[str, str] = {
    "aws_bedrock_role_arn": "AI models on Amazon Bedrock",
    "anthropic_direct_api_key": "AI models on Anthropic's API",
    "assemblyai_api_key": "Transcription by AssemblyAI",
    "stripe_secret_key": "Card payments by Stripe",
    "clearinghouse_api_key": "Claims clearinghouse",
    "zoom_client_id": "Video meetings (Google Meet, Zoom, Doxy.me)",
    "smtp_host": "Email through an SMTP server",
}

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
    "malware_scanner_timeout_seconds": "a number of seconds",
    "app_url": "this deployment's own web address",
    "companion_launch_url": "this deployment's own address for hand-off links",
    "marketing_site_url": "the deployment's public site; named as a token audience only",
    "transcription_backend_callback_url": "this service's own address, for its worker to call",
    "database_url": "the database itself; the table lists what is outside it",
    "redis_host": (
        "the deployment's own shared state: sign-in codes, rate limits and which "
        "practice a user belongs to; no client record"
    ),
    "oidc_jwks_uri": "the sign-in provider's public keys are fetched; nothing is sent",
    "firebase_wif_sa_impersonation_url": (
        "the cloud account's token service; it is sent this service's identity"
    ),
    "practice_domain_connect_key_host": "a DNS label a public key is published under",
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
        "scanner",
    )
    # Any address: a setting that holds one is somewhere this service can send to.
    endings = ("_backend", "_url", "_uri", "_endpoint", "_host")
    return any(f in name for f in fragments) or name.endswith(endings)


def configured_services(settings: Settings) -> list[OutsideService]:
    """The rows that are switched on, in the order they are declared."""
    return [service for service in SERVICES if service.switched_on(settings)]


def _named(entry: object) -> tuple[str, str] | None:
    """One named service as (name, what it receives), or None when it is not one."""
    if not isinstance(entry, dict):
        return None
    name, receives = entry.get("name"), entry.get("receives")
    if not (isinstance(name, str) and name.strip()):
        return None
    if not (isinstance(receives, str) and receives.strip()):
        return None
    # One line each, and no cell separator: they are printed in a table row.
    return (" ".join(name.replace("|", "/").split()), " ".join(receives.replace("|", "/").split()))


def named_services(raw: str) -> list[tuple[str, str]] | None:
    """The services a deployment names for itself, or None when the value is unusable.

    ``raw`` is ``ATTESTATION_NAMED_SERVICES``: a JSON list of objects with a
    ``name`` and what it ``receives``. Empty means none are named. Anything
    that is not that shape answers None, and the report prints it as a gap; a
    bad value must never stop the report being written.
    """
    if not raw.strip():
        return []
    try:
        entries = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(entries, list):
        return None
    named = [_named(entry) for entry in entries]
    return None if None in named else [n for n in named if n is not None]
