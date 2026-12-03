# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""One-shot structured-output Gemini gateway (THERAPY-71d5 / 9ijg).

Sibling to :mod:`chat_llm_gateway`. Where ``ChatLLMGateway`` streams
free-form chat deltas with prior turns, this gateway issues a single
non-streaming request that returns a JSON object validated against a
caller-supplied schema. Used by note generation and the eval scorers.

Two implementations ship:

- :class:`GeminiStructuredLLMGateway` — production. Initializes the
  ``google.genai`` client in Vertex AI mode (BAA-covered endpoint per
  design doc §2.3, *not* AI Studio). Uses Gemini's
  ``response_mime_type="application/json"`` + ``response_schema`` so
  the model returns a parsed JSON object directly.
- :class:`FakeStructuredLLMGateway` — used by tests. Deterministically
  replays a queued list of responses so note-gen tests don't need
  network or credentials.

Retries and quota live one layer up (in the calling service), matching
the pattern used by :mod:`chat_llm_gateway`.
"""

from __future__ import annotations

import json
import logging
import os
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..reliability import RetryPolicy

from ..reliability import LLM_JOB, LLM_REQUEST, SINGLE_ATTEMPT, Idempotency, call_with_retry
from ..settings import get_settings
from .anthropic_direct_client import anthropic_direct_client, check_anthropic_direct_call
from .claude_models import (
    capabilities_for,
    effort_kwargs,
    sampling_kwargs,
    tool_description,
    with_tool_instruction,
)
from .llm_provider import LLMProvider, strip_provider_prefix
from .llm_telemetry import LLMSpanRequest, llm_span, usage_detail_tokens, usage_tokens
from .model_standin import model_standin_base_url
from .vertex_client import (
    anthropic_vertex_client,
    seconds_to_genai_timeout_ms,
    vertex_genai_client,
)

logger = logging.getLogger(__name__)

# The long bound: what an attempt gets under a policy that names no bound of
# its own (``LLM_JOB``, a hedged leg's ``SINGLE_ATTEMPT``). A reasoning model
# working a real multi-turn transcript into a full note routinely spends more
# than the 60 s default client read timeout, long enough to trip an
# httpcore.ReadTimeout and fail the draft, so a long call keeps this generous
# bound. A request-path call takes its shorter bound from its policy instead
# (``LLM_REQUEST.attempt_timeout``, sized so two attempts fit the deadline):
# under this bound a slow failure could never be retried, because the first
# attempt alone outlasted the deadline.
_STRUCTURED_LLM_TIMEOUT_SECONDS = 180.0

# Mistral publisher models on Vertex are reached via the regional rawPredict
# endpoint (no global endpoint); default to us-central1, overridable.
_MISTRAL_VERTEX_REGION = os.environ.get("MISTRAL_VERTEX_REGION", "us-central1")


#: Floor on an attempt's timeout, so a spent budget still times out at once
#: rather than reading as "no timeout" to the SDK.
_MIN_ATTEMPT_TIMEOUT_SECONDS = 0.001
_GEMINI_THINKING_LOW_MAX_BUDGET = 2_048
_GEMINI_THINKING_MEDIUM_MAX_BUDGET = 8_192


def _log_failure(provider: str, policy: RetryPolicy, exc: BaseException) -> None:
    """Log a failed structured call from inside its ``except`` block.

    A hedged leg (the only caller that passes ``SINGLE_ATTEMPT``) is not the
    call: the hedge may still answer it through the next leg, and it logs the
    call's outcome itself, at ERROR when every leg failed. So a leg's failure
    is a WARNING naming the error class, and a call the hedge rescued logs no
    error at all. Any other caller's failure is the call's, logged with its
    traceback.
    """
    if policy == SINGLE_ATTEMPT:
        logger.warning(
            "%s structured completion failed as a hedged leg: %s",
            provider,
            type(exc).__name__,
        )
    else:
        logger.exception("%s structured completion failed", provider)


def _attempt_bound(timeout_seconds: float | None, policy: RetryPolicy) -> float | None:
    """The bound each attempt starts from: the caller's, else the policy's own.

    ``None`` when neither names one: the attempt then runs under the client's
    long default, as a long generation under ``LLM_JOB`` should.
    """
    return timeout_seconds if timeout_seconds is not None else policy.attempt_timeout


def _attempt_timeout(timeout_seconds: float, started: float, policy: RetryPolicy) -> float:
    """This attempt's bound, cut to what the policy has left.

    ``call_with_retry`` checks the policy's deadline only before it backs
    off, never against the attempt it is about to start, so a stalled first
    attempt followed by a full-length second one would run past it. Shrinking
    the second attempt to the time remaining keeps the whole call, retry
    included, inside the deadline. A policy's own bound already fits twice
    (see ``RetryPolicy.attempt_timeout``); this matters for a caller's.
    """
    deadline = policy.deadline
    if deadline is None:
        return timeout_seconds
    remaining = deadline - (time.monotonic() - started)
    return max(min(timeout_seconds, remaining), _MIN_ATTEMPT_TIMEOUT_SECONDS)


# Gemini models that accept ThinkingLevel.MINIMAL. Measured against Vertex
# AI on 2026-10-21 by sending one request per model and level:
#   gemini-3.5-flash         MINIMAL, LOW, MEDIUM, HIGH
#   gemini-3.1-pro-preview   LOW, MEDIUM, HIGH (MINIMAL rejected)
#   gemini-3.8-flash         LOW, MEDIUM, HIGH (MINIMAL rejected)
#   gemini-4-argon           LOW, MEDIUM, HIGH (MINIMAL rejected)
# A model not listed gets LOW for a zero budget, which every model above
# accepts. Add a model here only after checking it takes MINIMAL.
_GEMINI_MINIMAL_THINKING_MODELS: frozenset[str] = frozenset({"gemini-3.5-flash"})


def _gemini_thinking_config(types: Any, model: str, budget: int | None) -> Any:
    """Build native thinking config for Gemini 3.x/4.x and legacy models."""
    if budget is None:
        return None
    normalized = model.lower()
    if not (normalized.startswith("gemini-3") or normalized.startswith("gemini-4")):
        return types.ThinkingConfig(thinking_budget=budget)
    if normalized == "gemini-4-argon":
        # Argon's latency/quality evals were run with LOW for explicit calls.
        level = types.ThinkingLevel.LOW
    elif budget == 0:
        # Gemini 3.x has no budget=0 switch; the lowest level a model accepts
        # stands in for it. Only some models accept MINIMAL, and the rest
        # answer 400 "Thinking level is unsupported", so it is sent only to a
        # model known to take it and every other model gets LOW.
        level = (
            types.ThinkingLevel.MINIMAL
            if normalized in _GEMINI_MINIMAL_THINKING_MODELS
            else types.ThinkingLevel.LOW
        )
    elif budget <= _GEMINI_THINKING_LOW_MAX_BUDGET:
        level = types.ThinkingLevel.LOW
    elif budget <= _GEMINI_THINKING_MEDIUM_MAX_BUDGET:
        level = types.ThinkingLevel.MEDIUM
    else:
        level = types.ThinkingLevel.HIGH
    return types.ThinkingConfig(thinking_level=level)


class StructuredOutputTruncatedError(ValueError):
    """Raised when a structured completion is cut off at ``max_output_tokens``.

    Distinct from a generic invalid-JSON error so callers can retry with a
    larger output budget instead of treating it as a malformed response.
    Thinking models (e.g. ``gemini-3.x`` pro) spend part of the output
    budget on reasoning tokens before emitting the answer, so a cap that's
    fine for a non-thinking model can leave too little room for the JSON
    tail — the response comes back ``finish_reason=MAX_TOKENS`` with the
    JSON cut mid-string. See ``note_generation_service`` for the retry.
    """


@dataclass(frozen=True)
class StructuredCompletion:
    """Result of a single structured-output call.

    ``data`` is the parsed JSON object. ``output_tokens`` is the
    completion token count when the SDK reports one (used by usage
    metering); ``None`` if unavailable. ``finish_reason`` is one of
    ``"stop"``, ``"length"``, or ``"safety"`` — callers may want to
    treat anything other than ``"stop"`` as a soft failure.
    """

    data: dict[str, Any]
    output_tokens: int | None = None
    finish_reason: str = "stop"


def decode_json_encoded_fields(
    data: dict[str, Any], schema: dict[str, Any]
) -> tuple[dict[str, Any], int]:
    """Decode object and array fields a forced tool call sent as JSON text.

    A Claude tool call now and then writes a nested object parameter as a
    string holding that object's JSON (``{"subjective": "{\\"chief_complaint\\":
    ...}"}``) rather than as the object itself. Nothing downstream reads a
    string where it expects a section, so every section would come back empty
    although the model wrote all of it. A string is decoded only where the
    schema asks for an object or an array and the text parses to one.

    Returns the repaired data and how many fields were decoded.
    """
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return data, 0
    out = dict(data)
    decoded = 0
    for key, sub_schema in properties.items():
        if not isinstance(sub_schema, dict):
            continue
        expected = sub_schema.get("type")
        value = out.get(key)
        if isinstance(value, str) and expected in ("object", "array"):
            try:
                parsed = json.loads(value)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict if expected == "object" else list):
                value = parsed
                out[key] = parsed
                decoded += 1
        if isinstance(value, dict) and expected == "object":
            out[key], inner = decode_json_encoded_fields(value, sub_schema)
            decoded += inner
    return out, decoded


def tool_input_completion(
    tool_input: dict[str, Any],
    response_schema: dict[str, Any],
    *,
    provider: str,
    output_tokens: int | None,
    finish_reason: str,
) -> StructuredCompletion:
    """The result of a forced tool call, with JSON-encoded fields decoded."""
    data, decoded = decode_json_encoded_fields(tool_input, response_schema)
    if decoded:
        # A count only: the fields' content is never logged.
        logger.warning(
            "%s tool call sent %d object field(s) as JSON text; decoded them",
            provider,
            decoded,
        )
    return StructuredCompletion(data=data, output_tokens=output_tokens, finish_reason=finish_reason)


class StructuredLLMGateway(ABC):
    """Abstract one-shot JSON-output gateway.

    Sync (unlike :class:`ChatLLMGateway` which is async-streaming) because
    note generation is a one-shot, sequential pipeline that runs from
    sync FastAPI service code; an async gateway here would force
    ``asyncio.run`` gymnastics or a sweeping sync→async refactor with
    no real benefit.
    """

    @abstractmethod
    def complete_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, Any],
        max_output_tokens: int,
        temperature: float = 0.3,
        thinking_budget: int | None = None,
        timeout_seconds: float | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> StructuredCompletion:
        """Issue one structured completion and return the parsed JSON.

        ``response_schema`` is a JSON-schema-style dict (``{"type":
        "object", "properties": {...}}``). The Gemini implementation
        translates it to ``types.Schema`` internally.

        ``thinking_budget`` caps the model's reasoning tokens when set.
        Pass ``0`` to disable thinking entirely -- correct for verbatim /
        mechanical extraction (e.g. note import), where reasoning adds
        latency and cost without improving a copy-the-text task. Leave
        ``None`` to use the model's default thinking budget -- correct for
        genuine generation (e.g. SOAP from a transcript), where the
        reasoning is doing the work.

        ``timeout_seconds`` bounds each attempt when set, in place of the
        retry policy's own bound (``LLM_REQUEST`` names one that fits its
        deadline twice) or, under a policy that names none, the client's
        generous default. An interactive caller that would rather retry a
        stalled call than wait out the default passes a short one; a
        timed-out attempt is retried like any other transient failure, and
        the retry is cut to whatever is left of the retry policy's deadline,
        so the call as a whole never outlasts it.

        ``retry_policy`` replaces the implementation's own retry preset,
        ``LLM_REQUEST``. A long generation behind a request passes
        ``LLM_LONG_REQUEST`` (the client's long bound, twice, inside a
        deadline); background work passes ``LLM_JOB``; a caller that runs
        its own attempts (a hedged run, where a retry is another leg)
        passes ``SINGLE_ATTEMPT``.

        Raises:
            ValueError: model returned invalid JSON or violated the schema.
            RuntimeError: transport / auth / SDK failure.
        """


class GeminiStructuredLLMGateway(StructuredLLMGateway):
    """Production gateway. One-shot generate_content via Vertex Gemini.

    Lifts the ``response_mime_type=application/json`` + ``response_schema``
    pattern from :mod:`ehr_navigation_service` so the SDK enforces the
    output shape rather than relying on prompt-only JSON discipline.
    """

    def __init__(self) -> None:
        self._client: Any = None

    def _get_client(self) -> Any:
        """Lazily build the Vertex client (shared factory)."""
        if self._client is None:
            self._client = vertex_genai_client(timeout_seconds=_STRUCTURED_LLM_TIMEOUT_SECONDS)
        return self._client

    def complete_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, Any],
        max_output_tokens: int,
        temperature: float = 0.3,
        thinking_budget: int | None = None,
        timeout_seconds: float | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> StructuredCompletion:
        # Never hold a pooled DB connection across the model round-trip:
        # release it here, at the one seam every call passes through.
        from ..db import release_db_connection_before_external_call

        release_db_connection_before_external_call("structured-llm")
        try:
            from google.genai import types
        except ImportError as exc:
            raise RuntimeError(
                "google-genai package is required for GeminiStructuredLLMGateway"
            ) from exc

        client = self._get_client()
        normalized_model = strip_provider_prefix(model)
        schema = _to_gemini_schema(types, response_schema)
        thinking_config = _gemini_thinking_config(types, normalized_model, thinking_budget)
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            response_mime_type="application/json",
            response_schema=schema,
            # This path asks for JSON through response_schema and supplies no
            # callable tools. Disable the SDK's default AFC machinery explicitly;
            # otherwise google-genai warns that Models.generate_content should be
            # replaced with Chat.send_message even though no function is callable.
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            # Default thinking when None; an explicit budget (incl. 0 to
            # disable) is forwarded for mechanical extraction callers.
            thinking_config=thinking_config,
        )
        policy = retry_policy or LLM_REQUEST
        bound = _attempt_bound(timeout_seconds, policy)
        started = time.monotonic()

        def attempt() -> Any:
            if bound is None:
                return client.models.generate_content(
                    model=normalized_model, contents=user_prompt, config=config
                )
            # A per-attempt bound is enforced here, client-side, only. The SDK
            # would otherwise also send it as the server's own deadline
            # (X-Server-Timeout), and Vertex then answers 504 DEADLINE_EXCEEDED
            # well short of it -- at 10 s of a 15 s deadline, and on 2 of 15
            # ordinary 6-8 s answers in testing. The server is given the
            # client's default instead, as it would be with no bound at all.
            bounded = config.model_copy(
                update={
                    "http_options": types.HttpOptions(
                        timeout=seconds_to_genai_timeout_ms(
                            _attempt_timeout(bound, started, policy)
                        ),
                        headers={"X-Server-Timeout": str(int(_STRUCTURED_LLM_TIMEOUT_SECONDS))},
                    )
                }
            )
            return client.models.generate_content(
                model=normalized_model, contents=user_prompt, config=bounded
            )

        with llm_span(LLMSpanRequest(operation="structured", model=normalized_model)) as span:
            try:
                response = call_with_retry(attempt, policy=policy, idempotency=Idempotency.SAFE)
            except Exception as exc:
                _log_failure("Gemini", policy, exc)
                raise RuntimeError(f"Structured LLM call failed: {exc}") from exc
            usage_metadata = getattr(response, "usage_metadata", None)
            prompt_tokens, output_tokens, total_tokens = usage_tokens(usage_metadata)
            cached_tokens, thoughts_tokens = usage_detail_tokens(usage_metadata)
            span.set_token_usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=output_tokens,
                total_tokens=total_tokens,
                cached_tokens=cached_tokens,
                thoughts_tokens=thoughts_tokens,
            )

        # Classify the finish reason *before* parsing: a length-truncated
        # response yields partial JSON, so we must distinguish "model hit the
        # token cap" from "model emitted malformed JSON" — otherwise the
        # JSONDecodeError below masks the real, retryable cause.
        finish_reason = "stop"
        candidates = getattr(response, "candidates", None) or []
        if candidates:
            raw_reason = getattr(candidates[0], "finish_reason", None)
            if raw_reason is not None:
                reason_str = str(raw_reason).upper().rsplit(".", 1)[-1]
                if reason_str in {"SAFETY", "PROHIBITED_CONTENT", "RECITATION"}:
                    finish_reason = "safety"
                elif reason_str == "MAX_TOKENS":
                    finish_reason = "length"

        raw_text = getattr(response, "text", "") or ""

        if finish_reason == "length":
            raise StructuredOutputTruncatedError(
                f"LLM output truncated at max_output_tokens={max_output_tokens} "
                f"(model={normalized_model}, {len(raw_text)} chars returned). "
                "Retry with a larger output budget."
            )

        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"LLM returned invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"LLM returned non-object JSON ({type(data).__name__})")

        return StructuredCompletion(
            data=data,
            output_tokens=output_tokens,
            finish_reason=finish_reason,
        )


class AnthropicStructuredLLMGateway(StructuredLLMGateway):
    """Structured-output gateway backed by Claude on Vertex AI.

    Sibling to :class:`GeminiStructuredLLMGateway` for the Anthropic publisher
    models served through Vertex (the same BAA-covered endpoint, not the public
    Anthropic API). Anthropic has no ``response_schema`` knob, so the schema is
    enforced with a single forced tool call: the model must call
    ``emit_structured_output`` whose ``input_schema`` *is* the caller's
    ``response_schema``, and the validated tool input is the parsed JSON object.
    The static ``system_prompt`` is sent as a cached block, so a repeated prefix
    (the common case for a fixed instruction) bills at cache-read rates.

    Selected for ``anthropic:``-prefixed model ids by
    :func:`resolve_structured_llm_gateway`.
    """

    _TOOL_NAME = "emit_structured_output"
    #: The ``llm_provider`` the call's usage record carries: Vertex serves it.
    _PROVIDER: str = LLMProvider.GOOGLE

    def __init__(self, client: Any = None, *, effort: str | None = None) -> None:
        # Injectable for tests; lazily built from the shared factory otherwise.
        self._client = client
        # The reasoning effort every call from this gateway asks for, when the
        # model takes one (see ``claude_models.effort_kwargs``).
        self._effort = effort

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = anthropic_vertex_client(timeout_seconds=_STRUCTURED_LLM_TIMEOUT_SECONDS)
        return self._client

    def complete_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, Any],
        max_output_tokens: int,
        temperature: float = 0.3,
        thinking_budget: int | None = None,
        timeout_seconds: float | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> StructuredCompletion:
        # Never hold a pooled DB connection across the model round-trip:
        # release it here, at the one seam every call passes through.
        from ..db import release_db_connection_before_external_call

        release_db_connection_before_external_call("structured-llm")

        # ``thinking_budget`` is part of the shared contract but unused here: the
        # Anthropic structured path issues a single non-thinking completion.
        del thinking_budget

        client = self._get_client()
        normalized_model = strip_provider_prefix(model)
        # A model that rejects a forced tool call is asked for the tool with
        # ``auto`` and told to call it; one that rejects ``temperature`` is sent
        # none (see ``claude_models``).
        tool_choice: dict[str, str] = (
            {"type": "tool", "name": self._TOOL_NAME}
            if capabilities_for(normalized_model).forces_tool_choice
            else {"type": "auto"}
        )
        tool = {
            "name": self._TOOL_NAME,
            "description": tool_description(normalized_model),
            "input_schema": response_schema,
        }
        policy = retry_policy or LLM_REQUEST
        bound = _attempt_bound(timeout_seconds, policy)
        started = time.monotonic()

        def timeout() -> dict[str, float]:
            # Per attempt: the second is cut to what the deadline has left.
            if bound is None:
                return {}
            return {"timeout": _attempt_timeout(bound, started, policy)}

        with llm_span(
            LLMSpanRequest(operation="structured", model=normalized_model, provider=self._PROVIDER)
        ) as span:
            try:
                response = call_with_retry(
                    lambda: client.messages.create(
                        model=normalized_model,
                        max_tokens=max_output_tokens,
                        system=[
                            {
                                "type": "text",
                                "text": system_prompt,
                                "cache_control": {"type": "ephemeral"},
                            }
                        ],
                        tools=[tool],
                        tool_choice=tool_choice,
                        messages=[
                            {
                                "role": "user",
                                "content": with_tool_instruction(
                                    normalized_model, user_prompt, self._TOOL_NAME
                                ),
                            }
                        ],
                        **sampling_kwargs(normalized_model, temperature),
                        **effort_kwargs(normalized_model, self._effort),
                        **timeout(),
                    ),
                    policy=policy,
                    idempotency=Idempotency.SAFE,
                )
            except Exception as exc:
                _log_failure("Anthropic", policy, exc)
                raise RuntimeError(f"Structured LLM call failed: {exc}") from exc

            usage = getattr(response, "usage", None)
            prompt_tokens = getattr(usage, "input_tokens", None)
            output_tokens = getattr(usage, "output_tokens", None)
            total = (
                (prompt_tokens or 0) + (output_tokens or 0)
                if prompt_tokens is not None or output_tokens is not None
                else None
            )
            # Anthropic reports cache reads and cache writes apart from
            # input_tokens; fold both into the prompt so it means the whole
            # prompt on every provider. Only the reads were served from cache.
            cached_tokens = getattr(usage, "cache_read_input_tokens", None)
            written_tokens = getattr(usage, "cache_creation_input_tokens", None)
            if prompt_tokens is not None and (cached_tokens or written_tokens):
                folded = (cached_tokens or 0) + (written_tokens or 0)
                prompt_tokens += folded
                total = (total or 0) + folded
            span.set_token_usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=output_tokens,
                total_tokens=total,
                cached_tokens=cached_tokens,
            )

        # Distinguish a token-capped completion (partial / no tool call) from a
        # genuine malformed response, mirroring the Gemini path's finish-reason
        # classification before parsing.
        stop_reason = getattr(response, "stop_reason", None)
        if stop_reason == "max_tokens":
            raise StructuredOutputTruncatedError(
                f"LLM output truncated at max_output_tokens={max_output_tokens} "
                f"(model={normalized_model}). Retry with a larger output budget."
            )
        finish_reason = "safety" if stop_reason == "refusal" else "stop"

        tool_input = next(
            (
                block.input
                for block in getattr(response, "content", None) or []
                if getattr(block, "type", None) == "tool_use"
                and getattr(block, "name", None) == self._TOOL_NAME
            ),
            None,
        )
        if tool_input is None:
            raise ValueError(
                f"Anthropic response had no '{self._TOOL_NAME}' tool call "
                f"(stop_reason={stop_reason})"
            )
        if not isinstance(tool_input, dict):
            raise ValueError(
                f"Structured tool input was not an object ({type(tool_input).__name__})"
            )

        return tool_input_completion(
            tool_input,
            response_schema,
            provider="Anthropic",
            output_tokens=output_tokens,
            finish_reason=finish_reason,
        )


class AnthropicDirectStructuredLLMGateway(AnthropicStructuredLLMGateway):
    """The same structured Claude call, sent to Anthropic's own API.

    For a deployment with its own Anthropic key (see
    :mod:`.anthropic_direct_client`). Identical request and parsing to
    :class:`AnthropicStructuredLLMGateway`; only the client differs, and a call
    is sent only from a feature the deployment allows and with a key set.
    Otherwise it raises
    :class:`~.anthropic_direct_client.AnthropicDirectNotConfiguredError` before
    anything is sent.

    Selected for ``anthropic-direct:``-prefixed model ids by
    :func:`resolve_structured_llm_gateway`.
    """

    #: Distinct from ``anthropic``, which Claude-on-Vertex chat calls carry:
    #: this spend is invoiced by Anthropic, not by the cloud provider.
    _PROVIDER = LLMProvider.ANTHROPIC_DIRECT

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = anthropic_direct_client(timeout_seconds=_STRUCTURED_LLM_TIMEOUT_SECONDS)
        return self._client

    def complete_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, Any],
        max_output_tokens: int,
        temperature: float = 0.3,
        thinking_budget: int | None = None,
        timeout_seconds: float | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> StructuredCompletion:
        # Before the client is built: a feature not allowed the route never
        # reaches the key.
        check_anthropic_direct_call()
        return super().complete_structured(
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_schema=response_schema,
            max_output_tokens=max_output_tokens,
            temperature=temperature,
            thinking_budget=thinking_budget,
            timeout_seconds=timeout_seconds,
            retry_policy=retry_policy,
        )


class MistralStructuredLLMGateway(StructuredLLMGateway):
    """Structured-output gateway backed by Mistral on Vertex AI.

    Mistral publisher models are served through Vertex's ``:rawPredict`` endpoint
    (OpenAI-shaped chat completions) rather than the google-genai or Anthropic
    clients, so this issues a signed HTTPS request directly. Structure is enforced
    the same way as the Anthropic path — a forced function call whose parameters
    are the caller's ``response_schema`` — and the system prompt is a plain message
    (Vertex Mistral has no prompt-cache control). Auth is the ambient Google
    application-default credentials (the service account in prod, ADC locally).

    Selected for ``mistralai:``-prefixed model ids by
    :func:`resolve_structured_llm_gateway`.
    """

    _TOOL_NAME = "emit_structured_output"
    _SCOPE = "https://www.googleapis.com/auth/cloud-platform"

    def __init__(
        self,
        *,
        region: str | None = None,
        request: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self._region = region or _MISTRAL_VERTEX_REGION
        # Injectable transport for tests: (url, payload) -> parsed JSON response.
        self._request = request

    def _do_request(
        self, url: str, payload: dict[str, Any], timeout_seconds: float = 60.0
    ) -> dict[str, Any]:
        if self._request is not None:
            return self._request(url, payload)
        # Lazy: only the Mistral path needs these.
        import google.auth
        import google.auth.transport.requests
        import httpx

        creds, _ = google.auth.default(scopes=[self._SCOPE])
        creds.refresh(google.auth.transport.requests.Request())
        resp = httpx.post(
            url,
            headers={"Authorization": f"Bearer {creds.token}"},
            json=payload,
            timeout=timeout_seconds,
        )
        resp.raise_for_status()
        return cast("dict[str, Any]", resp.json())

    def complete_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, Any],
        max_output_tokens: int,
        temperature: float = 0.3,
        thinking_budget: int | None = None,
        timeout_seconds: float | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> StructuredCompletion:
        # Never hold a pooled DB connection across the model round-trip:
        # release it here, at the one seam every call passes through.
        from ..db import release_db_connection_before_external_call

        release_db_connection_before_external_call("structured-llm")

        # ``thinking_budget`` is part of the shared contract but unused here.
        del thinking_budget

        normalized_model = strip_provider_prefix(model)
        project = os.environ.get("GOOGLE_CLOUD_PROJECT")
        url = (
            f"https://{self._region}-aiplatform.googleapis.com/v1/projects/{project}"
            f"/locations/{self._region}/publishers/mistralai/models/{normalized_model}:rawPredict"
        )
        payload: dict[str, Any] = {
            "model": normalized_model,
            "max_tokens": max_output_tokens,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": self._TOOL_NAME,
                        "description": "Return the result as structured output.",
                        "parameters": response_schema,
                    },
                }
            ],
            "tool_choice": "any",
        }
        policy = retry_policy or LLM_JOB

        with llm_span(LLMSpanRequest(operation="structured", model=normalized_model)) as span:
            try:
                data = call_with_retry(
                    lambda: (
                        self._do_request(url, payload)
                        if timeout_seconds is None
                        else self._do_request(url, payload, timeout_seconds)
                    ),
                    policy=policy,
                    idempotency=Idempotency.SAFE,
                )
            except Exception as exc:
                _log_failure("Mistral", policy, exc)
                raise RuntimeError(f"Structured LLM call failed: {exc}") from exc
            usage = data.get("usage") or {}
            prompt_tokens = usage.get("prompt_tokens")
            output_tokens = usage.get("completion_tokens")
            mistral_cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
            span.set_token_usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=output_tokens,
                total_tokens=usage.get("total_tokens"),
                cached_tokens=mistral_cached,
            )

        choices = data.get("choices") or []
        finish = choices[0].get("finish_reason") if choices else None
        if finish == "length":
            raise StructuredOutputTruncatedError(
                f"LLM output truncated at max_output_tokens={max_output_tokens} "
                f"(model={normalized_model}). Retry with a larger output budget."
            )

        try:
            arguments = choices[0]["message"]["tool_calls"][0]["function"]["arguments"]
        except (IndexError, KeyError, TypeError) as exc:
            raise ValueError(
                f"Mistral response had no '{self._TOOL_NAME}' tool call (finish={finish})"
            ) from exc

        parsed = arguments if isinstance(arguments, dict) else json.loads(arguments)
        if not isinstance(parsed, dict):
            raise ValueError(f"Structured tool input was not an object ({type(parsed).__name__})")

        finish_reason = "safety" if finish == "content_filter" else "stop"
        return StructuredCompletion(
            data=parsed,
            output_tokens=output_tokens,
            finish_reason=finish_reason,
        )


def _to_gemini_schema(types: Any, schema: dict[str, Any]) -> Any:
    """Translate a JSON-schema-style dict into a ``types.Schema``.

    Handles the subset Pablo's note registry actually produces: nested
    objects, arrays of strings, scalar string/number/boolean fields,
    and ``nullable``/``enum`` modifiers. Anything else is passed through
    as a typeless schema (Gemini will treat it permissively).
    """
    type_ = types.Type
    json_type = schema.get("type")
    kwargs: dict[str, Any] = {}

    if json_type == "object":
        kwargs["type"] = type_.OBJECT
        props = schema.get("properties") or {}
        kwargs["properties"] = {key: _to_gemini_schema(types, sub) for key, sub in props.items()}
        required = schema.get("required")
        if required:
            kwargs["required"] = list(required)
    elif json_type == "array":
        kwargs["type"] = type_.ARRAY
        items = schema.get("items") or {"type": "string"}
        kwargs["items"] = _to_gemini_schema(types, items)
    elif json_type == "string":
        kwargs["type"] = type_.STRING
    elif json_type == "number":
        kwargs["type"] = type_.NUMBER
    elif json_type == "integer":
        kwargs["type"] = type_.INTEGER
    elif json_type == "boolean":
        kwargs["type"] = type_.BOOLEAN

    if schema.get("nullable"):
        kwargs["nullable"] = True
    enum = schema.get("enum")
    if enum:
        kwargs["enum"] = list(enum)
    description = schema.get("description")
    if description:
        kwargs["description"] = description

    return types.Schema(**kwargs)


@dataclass
class FakeStructuredLLMGateway(StructuredLLMGateway):
    """Deterministic gateway for tests.

    Configure ``responses`` (a queue) or ``default_response`` (a fallback
    used when the queue is empty). Each ``complete_structured`` call pops
    one response off the queue. Recorded calls are exposed on ``calls``
    so tests can assert on prompts / schemas.
    """

    responses: list[StructuredCompletion | Exception] = field(default_factory=list)
    default_response: StructuredCompletion | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    def complete_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, Any],
        max_output_tokens: int,
        temperature: float = 0.3,
        thinking_budget: int | None = None,
        timeout_seconds: float | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> StructuredCompletion:
        self.calls.append(
            {
                "model": model,
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "response_schema": response_schema,
                "max_output_tokens": max_output_tokens,
                "temperature": temperature,
                "thinking_budget": thinking_budget,
                "timeout_seconds": timeout_seconds,
                "retry_policy": retry_policy,
            }
        )
        if self.responses:
            head = self.responses.pop(0)
            if isinstance(head, Exception):
                raise head
            return head
        if self.default_response is not None:
            return self.default_response
        raise RuntimeError(
            "FakeStructuredLLMGateway received a call with no queued response "
            "and no default_response configured"
        )


# Process-wide singleton. The gateway has no per-request state; the
# underlying ``google.genai`` client is lazily constructed inside.
# Wrapped in a list to keep the pattern consistent with
# :func:`chat_llm_gateway.get_chat_llm_gateway` (avoid module-level
# ``global``).
_default_gateway_holder: list[StructuredLLMGateway] = []


def get_default_structured_llm_gateway() -> StructuredLLMGateway:
    """Return the process-wide :class:`GeminiStructuredLLMGateway`.

    Lives next to the class (rather than in any single route module)
    because note generation is wired in from three different routes
    (sessions, notes, scheduling) plus the eval scorers. Tests override
    by injecting :class:`FakeStructuredLLMGateway` directly into
    :class:`RegistryNoteGenerationService`.
    """
    if not _default_gateway_holder:
        _default_gateway_holder.append(GeminiStructuredLLMGateway())
    return _default_gateway_holder[0]


#: One Claude-on-Vertex gateway per effort, so a feature asking for ``low`` and
#: one asking for nothing do not share a client's settings.
_anthropic_gateways: dict[str | None, StructuredLLMGateway] = {}
_anthropic_direct_gateways: dict[str | None, StructuredLLMGateway] = {}
_mistral_gateway_holder: list[StructuredLLMGateway] = []
_bedrock_gateway_holder: list[StructuredLLMGateway] = []


def _get_anthropic_structured_llm_gateway(effort: str | None = None) -> StructuredLLMGateway:
    """Return the process-wide :class:`AnthropicStructuredLLMGateway` for ``effort``."""
    if effort not in _anthropic_gateways:
        _anthropic_gateways[effort] = AnthropicStructuredLLMGateway(effort=effort)
    return _anthropic_gateways[effort]


def _get_anthropic_direct_structured_llm_gateway(effort: str | None = None) -> StructuredLLMGateway:
    """Return the process-wide :class:`AnthropicDirectStructuredLLMGateway` for ``effort``."""
    if effort not in _anthropic_direct_gateways:
        _anthropic_direct_gateways[effort] = AnthropicDirectStructuredLLMGateway(effort=effort)
    return _anthropic_direct_gateways[effort]


def _get_mistral_structured_llm_gateway() -> StructuredLLMGateway:
    """Return the process-wide :class:`MistralStructuredLLMGateway`."""
    if not _mistral_gateway_holder:
        _mistral_gateway_holder.append(MistralStructuredLLMGateway())
    return _mistral_gateway_holder[0]


def _get_bedrock_structured_llm_gateway() -> StructuredLLMGateway:
    """Return the process-wide Bedrock gateway (its own module, imported on use)."""
    if not _bedrock_gateway_holder:
        from .bedrock_structured_llm_gateway import BedrockStructuredLLMGateway

        _bedrock_gateway_holder.append(BedrockStructuredLLMGateway())
    return _bedrock_gateway_holder[0]


_registered_providers: dict[str, Callable[[], StructuredLLMGateway]] = {}


def register_structured_llm_provider(
    prefix: str, gateway: Callable[[], StructuredLLMGateway]
) -> None:
    """Serve ``<prefix>:<model>`` ids with the gateway ``gateway`` returns.

    How a provider this module does not ship joins: once registered at
    startup, its models can be named anywhere a model string is configured,
    including as a fallback for interactive calls, with no change to the
    routing policy. ``gateway`` is called on every resolve, so it should
    hand back one shared instance. A registered prefix takes precedence
    over the built-in ones.
    """
    if not prefix or ":" in prefix:
        raise ValueError(f"not a provider prefix: {prefix!r}")
    _registered_providers[prefix] = gateway


def resolve_structured_llm_gateway(
    model: str, *, feature: str | None = None
) -> StructuredLLMGateway:
    """Pick the structured gateway for a (possibly provider-prefixed) model id.

    A prefix registered with :func:`register_structured_llm_provider` →
    its gateway; ``anthropic:claude-...`` → Claude on Vertex,
    ``anthropic-direct:claude-...`` → Anthropic's API with the deployment's key,
    ``mistralai:mistral-...`` → Mistral on Vertex; a bare id or any other
    prefix (e.g. ``google:``) → the default Gemini gateway. Lets a single
    caller target any provider by model string alone, the same way
    :func:`strip_provider_prefix` already lets the prefix ride through
    config.

    ``feature`` is the AI feature the call serves, when the caller knows it:
    Claude on Vertex asks for that feature's ``ai_efforts`` entry.

    Before any of that, a practice listed in ``MODEL_STANDIN_PRACTICES`` gets
    the stand-in, whatever the model (:mod:`.model_standin`). Asked here
    rather than where a gateway is built because every structured call
    resolves its gateway at call time, with the caller's practice in scope.
    """
    standin = model_standin_base_url()
    if standin:
        from .http_structured_llm_gateway import HttpStructuredLLMGateway

        return HttpStructuredLLMGateway(standin)
    provider, sep, _rest = model.partition(":")
    if sep and provider in _registered_providers:
        return _registered_providers[provider]()
    if sep and provider == LLMProvider.ANTHROPIC:
        return _get_anthropic_structured_llm_gateway(get_settings().effort_for(feature))
    if sep and provider == LLMProvider.ANTHROPIC_DIRECT:
        return _get_anthropic_direct_structured_llm_gateway(get_settings().effort_for(feature))
    if sep and provider == LLMProvider.MISTRALAI:
        return _get_mistral_structured_llm_gateway()
    return get_default_structured_llm_gateway()


# Amazon Bedrock joins through the registry: ``bedrock:<model or inference
# profile id>``, e.g. ``bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0``.
register_structured_llm_provider(LLMProvider.BEDROCK, _get_bedrock_structured_llm_gateway)


__all__ = [
    "AnthropicDirectStructuredLLMGateway",
    "AnthropicStructuredLLMGateway",
    "FakeStructuredLLMGateway",
    "GeminiStructuredLLMGateway",
    "MistralStructuredLLMGateway",
    "StructuredCompletion",
    "StructuredLLMGateway",
    "decode_json_encoded_fields",
    "get_default_structured_llm_gateway",
    "register_structured_llm_provider",
    "resolve_structured_llm_gateway",
]
