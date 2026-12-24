# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The note-drafting queue (``generate-soap``); part of ``Settings``."""

from pydantic import Field
from pydantic_settings import BaseSettings


class NoteDraftingQueueSettings(BaseSettings):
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
