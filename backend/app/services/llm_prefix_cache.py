# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A prompt prefix several structured calls of one job share, handed to the model once.

A note is drafted by several calls that run at the same time, and each opens
with the same transcript (:func:`app.notes.section_calls.transcript_first`).
Sent in full, the provider bills that transcript at the full input rate on
every call. Inside :func:`shared_prefix`, a structured gateway that supports
an explicit cache (Gemini on Vertex, :meth:`SharedPrefix.gemini_cache`)
creates one cache of the prefix per model, the first time a call asks for it,
and every later call of the job references that cache instead of resending
the prefix; cached input bills at a small part of the normal rate. The caches
are deleted when the block ends, and expire on their own soon after in case a
delete is lost.

The calls run concurrently, so a provider's implicit prefix caching, which
needs one call to finish before the next can read what it left, would rarely
hit. Hence the explicit cache. Unlike the long-lived system-prompt cache of
:mod:`.text_llm_gateway`, this one holds a visit and lives only as long as the
job that made it.

Caching never fails a call. A cache that cannot be created is not tried
again for that model, by any job in the process, for
:data:`CREATE_FAILURE_BACKOFF_SECONDS`, and the calls are sent in full, as
they would be with no cache. A prefix too short for the provider to cache is
not tried.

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

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

logger = logging.getLogger(__name__)

MIN_CACHED_CHARS = 16_000
"""A prefix shorter than this is sent in full. Vertex refuses to cache under a
few thousand tokens, and a short prefix saves too little to pay a create for."""

CACHE_TTL_SECONDS = 600
"""How long a cache outlives a lost delete. A note's calls finish well inside it."""

CACHE_CALL_TIMEOUT_SECONDS = 15.0
"""The bound on one cache create or delete. The job waits on both, so it is
short; a create that times out is a failed one, and the calls are sent in full."""

CREATE_FAILURE_BACKOFF_SECONDS = 600.0
"""After a failed create, no job in the process tries one for that model for
this long. A model without explicit caching, or a quota, fails every create
the same way; without the pause each draft would wait on one more."""

_failure_lock = threading.Lock()
_create_failed_until: dict[str, float] = {}
"""By model, the monotonic time before which no create is tried."""


def _backing_off(model: str) -> bool:
    with _failure_lock:
        return _create_failed_until.get(model, 0.0) > time.monotonic()


def _create_failed(model: str) -> None:
    with _failure_lock:
        _create_failed_until[model] = time.monotonic() + CREATE_FAILURE_BACKOFF_SECONDS


CREATED_EVENT = "llm_prefix_cache_created"
CREATE_FAILED_EVENT = "llm_prefix_cache_create_failed"
DELETE_FAILED_EVENT = "llm_prefix_cache_delete_failed"
CACHED_CALL_FAILED_EVENT = "llm_prefix_cache_call_failed"


@dataclass
class SharedPrefix:
    """The prefix one job's calls share, and the caches made of it, by model."""

    text: str
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _model_locks: dict[str, threading.Lock] = field(default_factory=dict, repr=False)
    _names: dict[str, str | None] = field(default_factory=dict, repr=False)
    """Cache name by model; ``None`` once a create failed or a cached call refused it."""
    _created: list[tuple[Any, str]] = field(default_factory=list, repr=False)
    _released: bool = field(default=False, repr=False)

    def gemini_cache(self, client: Any, model: str) -> str | None:
        """The name of a Vertex cache of this prefix for ``model``, made on first use.

        ``None`` when it could not be made, while creates for ``model`` are
        paused after a failure, or once the job has released its caches; the
        caller sends the prompt in full. Concurrent callers for one model
        wait for the first one's create, so a job makes at most one cache
        per model; a call for another model does not wait on it.
        """
        with self._lock:
            model_lock = self._model_locks.setdefault(model, threading.Lock())
        with model_lock:
            with self._lock:
                if self._released:
                    return None
                if model in self._names:
                    return self._names[model]
            name = None if _backing_off(model) else self._create_gemini(client, model)
            with self._lock:
                if name is not None and self._released:
                    # The job ended during the create: nothing would delete it.
                    self._delete(client, name)
                    return None
                if name is not None:
                    self._created.append((client, name))
                self._names[model] = name
            return name

    def forget(self, model: str) -> None:
        """Stop using ``model``'s cache for the rest of the job (a call refused it)."""
        with self._lock:
            self._names[model] = None

    def release(self) -> None:
        """Delete every cache this job made, and make no more.

        A failed delete is logged; the TTL ends it.
        """
        with self._lock:
            self._released = True
            created, self._created = self._created, []
        for client, name in created:
            self._delete(client, name)

    @staticmethod
    def _delete(client: Any, name: str) -> None:
        try:
            from google.genai import types

            client.caches.delete(
                name=name, config=types.DeleteCachedContentConfig(http_options=_bounded(types))
            )
        except Exception as exc:
            logger.warning(
                "%s error_class=%s",
                DELETE_FAILED_EVENT,
                type(exc).__name__,
                extra={"event": DELETE_FAILED_EVENT, "error_class": type(exc).__name__},
            )

    def _create_gemini(self, client: Any, model: str) -> str | None:
        try:
            from google.genai import types

            cache = client.caches.create(
                model=model,
                config=types.CreateCachedContentConfig(
                    contents=[types.Content(role="user", parts=[types.Part(text=self.text)])],
                    ttl=f"{CACHE_TTL_SECONDS}s",
                    display_name="shared-prompt-prefix",
                    http_options=_bounded(types),
                ),
            )
            name = str(cache.name)
        except Exception as exc:
            logger.warning(
                "%s model=%s error_class=%s",
                CREATE_FAILED_EVENT,
                model,
                type(exc).__name__,
                extra={
                    "event": CREATE_FAILED_EVENT,
                    "llm_model": model,
                    "error_class": type(exc).__name__,
                },
            )
            _create_failed(model)
            return None
        usage = getattr(cache, "usage_metadata", None)
        tokens = getattr(usage, "total_token_count", None)
        # The create bills the prefix once at the normal input rate; no
        # llm_call record carries it, so it is logged here.
        logger.info(
            "%s model=%s cached_tokens=%s",
            CREATED_EVENT,
            model,
            tokens,
            extra={"event": CREATED_EVENT, "llm_model": model, "cached_tokens": tokens},
        )
        return name


def _bounded(types: Any) -> Any:
    from .vertex_client import seconds_to_genai_timeout_ms

    return types.HttpOptions(timeout=seconds_to_genai_timeout_ms(CACHE_CALL_TIMEOUT_SECONDS))


_ACTIVE: contextvars.ContextVar[SharedPrefix | None] = contextvars.ContextVar(
    "llm_shared_prefix", default=None
)


@contextmanager
def shared_prefix(text: str) -> Iterator[SharedPrefix | None]:
    """Calls made inside the block whose prompt opens with ``text`` share one cache of it.

    Yields ``None``, and changes nothing, for a prefix under :data:`MIN_CACHED_CHARS`.
    """
    if len(text) < MIN_CACHED_CHARS:
        yield None
        return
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
    prefix: SharedPrefix | None,
    config: Any,
    prompts: tuple[str, str],
    cached: str | None,
) -> tuple[Any, str]:
    """The Gemini config and contents of one call, referencing ``cached`` when named.

    ``prompts`` is the call's system and user prompt. Vertex takes no system
    instruction beside a cache, so the call's own instructions open what
    follows the cached prefix.
    """
    system_prompt, user_prompt = prompts
    if cached is None or prefix is None:
        return config, user_prompt
    cached_config = config.model_copy(update={"system_instruction": None, "cached_content": cached})
    return cached_config, f"{system_prompt}\n\n{user_prompt[len(prefix.text) :]}"


def run_cached[T](
    prefix: SharedPrefix | None, model: str, cached: str | None, run: Callable[[str | None], T]
) -> T:
    """``run(cached)``; a call that refuses its cache runs again in full.

    Caching never fails a call: the job stops using that cache and this
    call is sent as it would be with none.
    """
    try:
        return run(cached)
    except Exception as exc:
        if cached is None or prefix is None or not _refused_cache(exc):
            raise
        logger.warning(
            "%s model=%s error_class=%s",
            CACHED_CALL_FAILED_EVENT,
            model,
            type(exc).__name__,
            extra={
                "event": CACHED_CALL_FAILED_EVENT,
                "llm_model": model,
                "error_class": type(exc).__name__,
            },
        )
        prefix.forget(model)
        return run(None)


_CACHE_REFUSED_CODES = frozenset({400, 403, 404})
"""Vertex codes a call referencing a cache answers when the cache is gone or unusable."""


def _refused_cache(exc: BaseException) -> bool:
    """Whether a cached call failed with a client error the cache may explain.

    A retryable failure (a 429, a 5xx, a timeout) is not: sent in full it
    would fail the same way, and the caller's retry policy has had its say.
    """
    try:
        from google.genai import errors
    except ImportError:
        return False
    # The retry layer re-raises a non-retryable error as it came, so the
    # refusal is the exception itself.
    return isinstance(exc, errors.ClientError) and exc.code in _CACHE_REFUSED_CODES
