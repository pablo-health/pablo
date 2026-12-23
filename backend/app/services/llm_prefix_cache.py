# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A prompt prefix several structured calls of one job share, sent so the provider can reuse it.

A note is drafted by several calls that run at the same time, and each opens
with the same transcript (:func:`app.notes.section_calls.transcript_first`).
Sent in full, the provider bills that transcript at the full input rate on
every call. Gemini on Vertex caches a prompt's opening on its own (implicit
caching) and bills a later request that opens with the same tokens at a small
part of the normal rate for the part it found cached. Two things keep a note's
calls from getting that today, and this module handles both:

1. The calls' requests must open with the same tokens. A system instruction
   comes before the prompt, and each call has its own, so inside
   :func:`shared_prefix` the Gemini gateway sends a call whose prompt opens
   with the shared prefix with no system instruction: the prefix first, then
   the call's own instructions, then the rest of its prompt
   (:func:`gemini_request`).
2. A request finds in the cache only what an earlier request, already
   finished, left there. The calls start together, so none would. The first
   call for a model in the job sends one short request first, the prefix and
   a one-word question (:meth:`SharedPrefix.prime_gemini`), and waits for it;
   the job's other calls for that model wait on the same prime, then go.

The prime costs one more request with the prefix at the full rate, and its
latency. Its usage is logged like any call's, as operation ``prefix_prime``.
A model in :data:`UNPRIMED_MODELS` is never primed: its calls keep the shared
layout and go at once.
A prime that fails or runs past :data:`PRIME_TIMEOUT_SECONDS` never fails a
call: the calls go as they would without it, and no job in the process primes
that model again for :data:`PRIME_FAILURE_BACKOFF_SECONDS`. A prefix under
:data:`MIN_PRIMED_CHARS` is not primed; its calls keep the shared layout.

Gemini models that do support explicit context caches are not given one here:
the note model (gemini-4-argon) refuses them, and implicit caching serves any
model. The Anthropic path keeps its own ``cache_control`` and is not touched.

The block binds a context variable; a call made on another thread sees it
when the thread runs in a copy of the context (``contextvars.copy_context``),
as the note drafter's and the hedge's executors do.
"""

from __future__ import annotations

import contextvars
import logging
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .llm_telemetry import LLMSpanRequest, llm_span, usage_detail_tokens, usage_tokens

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

logger = logging.getLogger(__name__)

MIN_PRIMED_CHARS = 16_000
"""A prefix shorter than this is not primed. Vertex caches nothing under a few
thousand tokens, and a short prefix saves too little to pay a prime for."""

PRIME_PROMPT = "Reply with the word OK."
"""What the prime asks after the prefix. Its answer is not read."""

PRIME_MAX_OUTPUT_TOKENS = 16
"""The prime's output budget: it is sent to fill the cache, not for its answer."""

PRIME_TIMEOUT_SECONDS = 10.0
"""The bound on the prime. The job's calls for the model wait on it, inside
their own hedge's clock, so it is short; a prime past it counts as failed."""

UNPRIMED_MODELS = frozenset({"gemini-4-argon"})
"""Models no prime is sent to. On gemini-4-argon, with a prefix past
:data:`MIN_PRIMED_CHARS`, the calls after a finished prime found nothing cached
in the trials measured, and on a ~57k-char prefix the prime ran past
:data:`PRIME_TIMEOUT_SECONDS`. A prime there pays the prefix at the full rate,
and makes the calls wait, for nothing. Shorter shared prefixes did get partial
hits, which is why the layout stays."""

PRIME_FAILURE_BACKOFF_SECONDS = 300.0
"""After a failed prime, no job in the process primes that model for this long,
so a provider having trouble is not sent one more request per draft."""

_failure_lock = threading.Lock()
_prime_failed_until: dict[str, float] = {}
"""By model, the monotonic time before which no prime is sent."""


def _backing_off(model: str) -> bool:
    with _failure_lock:
        return _prime_failed_until.get(model, 0.0) > time.monotonic()


def _prime_failed(model: str) -> None:
    with _failure_lock:
        _prime_failed_until[model] = time.monotonic() + PRIME_FAILURE_BACKOFF_SECONDS


PRIMED_EVENT = "llm_prefix_primed"
PRIME_FAILED_EVENT = "llm_prefix_prime_failed"


@dataclass
class SharedPrefix:
    """The prefix one job's calls share, and the models it has been primed on."""

    text: str
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _model_locks: dict[str, threading.Lock] = field(default_factory=dict, repr=False)
    _tried: set[str] = field(default_factory=set, repr=False)
    _released: bool = field(default=False, repr=False)

    def prime_gemini(self, model: str, send: Callable[[str], Any]) -> None:
        """Send the prefix to ``model`` once for the job, and wait for it to finish.

        Concurrent callers for one model wait for the first one's prime, so a
        job primes each model at most once; a call for another model does not
        wait on it. Nothing is sent for a short prefix, to a model in
        :data:`UNPRIMED_MODELS`, while primes for
        ``model`` are paused after a failure, or once the job has ended.
        ``send`` is the gateway's request: it sends the contents it is given
        to ``model`` with the prime's config (:data:`PRIME_MAX_OUTPUT_TOKENS`,
        the model's lowest thinking, bound by :data:`PRIME_TIMEOUT_SECONDS`)
        and returns the response. The model call stays in the gateway.
        """
        if len(self.text) < MIN_PRIMED_CHARS or model in UNPRIMED_MODELS:
            return
        with self._lock:
            model_lock = self._model_locks.setdefault(model, threading.Lock())
        with model_lock:
            with self._lock:
                if self._released or model in self._tried:
                    return
                self._tried.add(model)
            if not _backing_off(model):
                self._send_prime(model, send)

    def release(self) -> None:
        """The job has ended: a call still running after it sends no prime."""
        with self._lock:
            self._released = True

    def _send_prime(self, model: str, send: Callable[[str], Any]) -> None:
        started = time.monotonic()
        try:
            with llm_span(LLMSpanRequest(operation="prefix_prime", model=model)) as span:
                response = send(f"{self.text}{PRIME_PROMPT}")
                usage = getattr(response, "usage_metadata", None)
                prompt_tokens, output_tokens, total_tokens = usage_tokens(usage)
                cached_tokens, thoughts_tokens = usage_detail_tokens(usage)
                span.set_token_usage(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=output_tokens,
                    total_tokens=total_tokens,
                    cached_tokens=cached_tokens,
                    thoughts_tokens=thoughts_tokens,
                )
        except Exception as exc:
            logger.warning(
                "%s model=%s error_class=%s",
                PRIME_FAILED_EVENT,
                model,
                type(exc).__name__,
                extra={
                    "event": PRIME_FAILED_EVENT,
                    "llm_model": model,
                    "error_class": type(exc).__name__,
                },
            )
            _prime_failed(model)
            return
        latency_ms = round((time.monotonic() - started) * 1000)
        # The latency the job's calls for this model waited before starting.
        logger.info(
            "%s model=%s prompt_tokens=%s latency_ms=%s",
            PRIMED_EVENT,
            model,
            prompt_tokens,
            latency_ms,
            extra={
                "event": PRIMED_EVENT,
                "llm_model": model,
                "prompt_tokens": prompt_tokens,
                "latency_ms": latency_ms,
            },
        )


_ACTIVE: contextvars.ContextVar[SharedPrefix | None] = contextvars.ContextVar(
    "llm_shared_prefix", default=None
)


@contextmanager
def shared_prefix(text: str) -> Iterator[SharedPrefix]:
    """Calls made inside the block whose prompt opens with ``text`` share it."""
    prefix = SharedPrefix(text)
    token = _ACTIVE.set(prefix)
    try:
        yield prefix
    finally:
        _ACTIVE.reset(token)
        prefix.release()


def active_prefix(user_prompt: str) -> SharedPrefix | None:
    """The block's shared prefix when ``user_prompt`` opens with it, else ``None``."""
    prefix = _ACTIVE.get()
    if prefix is None or not user_prompt.startswith(prefix.text):
        return None
    return prefix


def gemini_request(
    prefix: SharedPrefix | None, config: Any, system_prompt: str, user_prompt: str
) -> tuple[Any, str]:
    """The Gemini config and contents of one call.

    A call whose prompt opens with the shared prefix is sent with no system
    instruction, so every call of the job opens with the same tokens: the
    prefix, then the call's own instructions, then the rest of its prompt.
    """
    if prefix is None:
        return config, user_prompt
    shared = config.model_copy(update={"system_instruction": None})
    return shared, f"{prefix.text}{system_prompt}\n\n{user_prompt[len(prefix.text) :]}"
