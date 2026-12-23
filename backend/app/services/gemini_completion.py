# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The parsed reply of one Gemini structured call (:class:`.GeminiStructuredLLMGateway`)."""

from __future__ import annotations

import json
from typing import Any

from .structured_llm_gateway import StructuredCompletion, StructuredOutputTruncatedError


def gemini_completion(
    response: Any, max_output_tokens: int, model: str, output_tokens: int | None
) -> StructuredCompletion:
    """The parsed reply of one Gemini structured call."""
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
            f"(model={model}, {len(raw_text)} chars returned). "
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
