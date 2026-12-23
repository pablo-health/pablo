# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The section calls of one draft share their opening transcript, cached once.

Every section call's prompt opens with the same bytes, the transcript, and its
own instructions follow. Through the Gemini gateway, with a fake Vertex client
in place of the real one, a draft makes one cache of that opening, every
section call references it, and the cache is deleted when the draft is done;
a cache that cannot be made, or that a call refuses, never fails the draft.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from app.models import Patient, Transcript
from app.notes.chart_context import ChartContext
from app.notes.practice_types import PracticeNoteTypeSpec, to_definition
from app.notes.section_calls import TRANSCRIPT_HEADING, transcript_first
from app.notes.spec_templates import TEMPLATES_DIR
from app.reliability import SINGLE_ATTEMPT
from app.services import llm_prefix_cache
from app.services.history_section_call import (
    BACKGROUND_SCHEMA_TITLE,
    CLINICAL_HISTORY_SCHEMA_TITLE,
)
from app.services.history_section_call import SYSTEM_PROMPT as HISTORY_SYSTEM
from app.services.hpi_section_call import SCHEMA_TITLE as HPI_TITLE
from app.services.hpi_section_call import SYSTEM_PROMPT as HPI_SYSTEM
from app.services.llm_prefix_cache import MIN_CACHED_CHARS, shared_prefix
from app.services.note_generation_service import RegistryNoteGenerationService
from app.services.risk_section_call import SCHEMA_TITLE as RISK_TITLE
from app.services.risk_section_call import SYSTEM_PROMPT as RISK_SYSTEM
from app.services.source_attribution_service import format_transcript_with_segment_ids
from app.services.structured_llm_gateway import (
    GeminiStructuredLLMGateway,
    StructuredCompletion,
    StructuredLLMGateway,
)
from google.genai import errors

NOW = datetime(2026, 10, 9, 15, tzinfo=UTC)
PATIENT = Patient(id="p", first_name="", last_name="", created_at=NOW, updated_at=NOW)
SECTION_SYSTEMS = {
    RISK_TITLE: RISK_SYSTEM,
    HPI_TITLE: HPI_SYSTEM,
    CLINICAL_HISTORY_SCHEMA_TITLE: HISTORY_SYSTEM,
    BACKGROUND_SCHEMA_TITLE: HISTORY_SYSTEM,
}
"""The evaluation's section calls (no therapy is asked for here), by schema title."""
SECTION_TITLES = frozenset(SECTION_SYSTEMS)


def _transcript(turns: int) -> Transcript:
    lines = []
    for i in range(turns):
        minute, second = divmod(i * 7, 60)
        lines.append(f"[{minute:02d}:{second:02d}] Therapist: How has the week been, part {i}?")
        lines.append(f"[{minute:02d}:{second + 3:02d}] Client: About the same as before, part {i}.")
    return Transcript(format="txt", content="\n".join(lines))


SHORT = _transcript(4)
LONG = _transcript(200)


def _opening(transcript: Transcript) -> str:
    return transcript_first(format_transcript_with_segment_ids(transcript.content))


def _definition() -> Any:
    path = TEMPLATES_DIR / "psychiatric_evaluation.json"
    spec = PracticeNoteTypeSpec.model_validate(json.loads(path.read_text())["spec"])
    return to_definition("custom.eval", 1, spec)


def _draft(gateway: StructuredLLMGateway, transcript: Transcript) -> None:
    definition = _definition()
    RegistryNoteGenerationService(llm_gateway=gateway, model="gemini-test").generate_note(
        definition.key,
        transcript,
        PATIENT,
        NOW,
        inputs={"place_of_service": "In office"},
        definition=definition,
        chart=ChartContext(),
        # No client in the recording: an empty draft is a fair answer, and
        # the psychotherapy block is not asked for.
        client_present_end_seconds=0,
    )


# ---------------------------------------------------------------------------
# The prompts
# ---------------------------------------------------------------------------


@dataclass
class _RecordingGateway(StructuredLLMGateway):
    calls: list[dict[str, Any]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def complete_structured(self, **kwargs: Any) -> StructuredCompletion:
        with self.lock:
            self.calls.append(kwargs)
        return StructuredCompletion(data={})


def test_every_section_call_opens_with_the_same_transcript_and_its_own_text_follows() -> None:
    gateway = _RecordingGateway()
    _draft(gateway, SHORT)
    opening = _opening(SHORT)
    sections = [c for c in gateway.calls if c["response_schema"].get("title") in SECTION_TITLES]
    assert {c["response_schema"]["title"] for c in sections} == SECTION_TITLES
    rests = set()
    for call in sections:
        prompt = call["user_prompt"]
        assert prompt.startswith(opening)
        rest = prompt[len(opening) :]
        assert "Fields:" in rest
        assert TRANSCRIPT_HEADING not in rest
        rests.add(rest)
    # Each call's own text differs; only the opening is shared.
    assert len(rests) == len(sections)


# ---------------------------------------------------------------------------
# The cache, through the Gemini gateway
# ---------------------------------------------------------------------------


CACHE_NAME = "projects/p/locations/l/cachedContents/1"


@dataclass
class _FakeVertex:
    """The two corners of the google-genai client the gateway touches."""

    create_error: Exception | None = None
    refuse_cached: bool = False
    creates: list[dict[str, Any]] = field(default_factory=list)
    deletes: list[str] = field(default_factory=list)
    generated: list[dict[str, Any]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self.caches = SimpleNamespace(create=self._create, delete=self._delete)
        self.models = SimpleNamespace(generate_content=self._generate)

    def _create(self, *, model: str, config: Any) -> Any:
        with self.lock:
            self.creates.append({"model": model, "config": config})
        if self.create_error is not None:
            raise self.create_error
        return SimpleNamespace(name=CACHE_NAME, usage_metadata=None)

    def _delete(self, *, name: str, config: Any = None) -> None:
        with self.lock:
            self.deletes.append(name)

    def _generate(self, *, model: str, contents: Any, config: Any) -> Any:
        with self.lock:
            self.generated.append({"model": model, "contents": contents, "config": config})
        if self.refuse_cached and config.cached_content:
            raise errors.ClientError(404, {"error": {"code": 404, "message": "not found"}})
        return SimpleNamespace(text="{}", usage_metadata=None, candidates=[])

    def section_calls(self) -> list[dict[str, Any]]:
        """The section calls, known by their instructions (the Gemini schema has no title)."""
        return [g for g in self.generated if _section_system(g) is not None]


def _section_system(generated: dict[str, Any]) -> str | None:
    """The section call's instructions, sent as such or opening what follows the cache."""
    config = generated["config"]
    for system in set(SECTION_SYSTEMS.values()):
        if config.system_instruction == system:
            return system
        if config.cached_content and str(generated["contents"]).startswith(f"{system}\n\n"):
            return system
    return None


@pytest.fixture(autouse=True)
def _no_paused_creates() -> Any:
    """A failed create pauses creates process-wide; no test inherits another's pause."""
    llm_prefix_cache._create_failed_until.clear()
    yield
    llm_prefix_cache._create_failed_until.clear()


def _gemini(fake: _FakeVertex) -> GeminiStructuredLLMGateway:
    gateway = GeminiStructuredLLMGateway()
    gateway._client = fake
    return gateway


def test_a_draft_makes_one_cache_its_section_calls_reference_and_deletes_it() -> None:
    fake = _FakeVertex()
    _draft(_gemini(fake), LONG)
    opening = _opening(LONG)
    assert len(fake.creates) == 1
    (cached_part,) = fake.creates[0]["config"].contents[0].parts
    assert cached_part.text == opening
    sections = fake.section_calls()
    assert len(sections) == len(SECTION_TITLES)
    for g in sections:
        assert g["config"].cached_content == CACHE_NAME
        assert g["config"].system_instruction is None
        # The call's own instructions open what follows the cached transcript.
        assert TRANSCRIPT_HEADING not in g["contents"]
        assert "Fields:" in g["contents"]
    # A call not opening with the transcript (the main draft) is sent as it was.
    others = [g for g in fake.generated if g not in sections]
    assert others
    assert all(g["config"].cached_content is None for g in others)
    assert all(g["config"].system_instruction for g in others)
    assert fake.deletes == [CACHE_NAME]


def test_a_cache_that_cannot_be_made_leaves_every_call_sent_in_full(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = _FakeVertex(create_error=RuntimeError("quota"))
    _draft(_gemini(fake), LONG)
    opening = _opening(LONG)
    # Tried once for the draft, not once per call.
    assert len(fake.creates) == 1
    sections = fake.section_calls()
    assert len(sections) == len(SECTION_TITLES)
    for g in sections:
        assert g["config"].cached_content is None
        assert g["contents"].startswith(opening)
    assert fake.deletes == []
    event = llm_prefix_cache.CREATE_FAILED_EVENT
    failed = [r for r in caplog.records if r.getMessage().startswith(event)]
    assert len(failed) == 1
    assert "quota" not in failed[0].getMessage()


def test_a_call_that_refuses_its_cache_is_sent_again_in_full_and_the_rest_skip_it() -> None:
    fake = _FakeVertex(refuse_cached=True)
    gateway = _gemini(fake)
    opening = "x" * MIN_CACHED_CHARS
    with shared_prefix(opening):
        for n in range(3):
            gateway.complete_structured(
                model="gemini-test",
                system_prompt="Rules.",
                user_prompt=f"{opening}Section {n}.",
                response_schema={"type": "object", "properties": {}},
                max_output_tokens=10,
                retry_policy=SINGLE_ATTEMPT,
            )
    cached = [g for g in fake.generated if g["config"].cached_content]
    full = [g for g in fake.generated if not g["config"].cached_content]
    # Only the first call tried the cache; it and the other two went in full.
    assert len(cached) == 1
    assert [g["contents"] for g in full] == [f"{opening}Section {n}." for n in range(3)]
    assert all(g["config"].system_instruction == "Rules." for g in full)
    assert fake.deletes == [CACHE_NAME]


def test_a_retryable_failure_of_a_cached_call_is_not_sent_again_uncached() -> None:
    fake = _FakeVertex()
    gateway = _gemini(fake)

    def busy(*, model: str, contents: Any, config: Any) -> Any:
        fake.generated.append({"config": config})
        raise errors.ClientError(429, {"error": {"code": 429, "message": "busy"}})

    fake.models = SimpleNamespace(generate_content=busy)
    opening = "x" * MIN_CACHED_CHARS
    with shared_prefix(opening), pytest.raises(RuntimeError):
        gateway.complete_structured(
            model="gemini-test",
            system_prompt="Rules.",
            user_prompt=f"{opening}Section.",
            response_schema={"type": "object", "properties": {}},
            max_output_tokens=10,
            retry_policy=SINGLE_ATTEMPT,
        )
    assert [g["config"].cached_content for g in fake.generated] == [CACHE_NAME]


def test_a_short_visit_is_sent_in_full_with_no_cache_tried() -> None:
    fake = _FakeVertex()
    _draft(_gemini(fake), SHORT)
    assert len(_opening(SHORT)) < MIN_CACHED_CHARS
    assert fake.creates == []
    assert all(g["config"].cached_content is None for g in fake.generated)


def test_outside_a_draft_no_cache_is_tried() -> None:
    fake = _FakeVertex()
    opening = "x" * MIN_CACHED_CHARS
    _gemini(fake).complete_structured(
        model="gemini-test",
        system_prompt="Rules.",
        user_prompt=f"{opening}Section.",
        response_schema={"type": "object", "properties": {}},
        max_output_tokens=10,
    )
    assert fake.creates == []


def _section_call(gateway: StructuredLLMGateway, opening: str, model: str = "gemini-test") -> None:
    gateway.complete_structured(
        model=model,
        system_prompt="Rules.",
        user_prompt=f"{opening}Section.",
        response_schema={"type": "object", "properties": {}},
        max_output_tokens=10,
        retry_policy=SINGLE_ATTEMPT,
    )


def test_after_a_failed_create_later_drafts_try_none_for_that_model_for_a_while(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeVertex(create_error=RuntimeError("no explicit caching"))
    gateway = _gemini(fake)
    opening = "x" * MIN_CACHED_CHARS
    for _ in range(3):
        with shared_prefix(opening):
            _section_call(gateway, opening)
    # One create for three drafts; every call went in full.
    assert len(fake.creates) == 1
    assert all(g["config"].cached_content is None for g in fake.generated)
    # Another model is not paused by this one's failure.
    with shared_prefix(opening):
        _section_call(gateway, opening, model="gemini-other")
    assert [c["model"] for c in fake.creates] == ["gemini-test", "gemini-other"]
    # Once the pause is over, a create is tried again.
    now = llm_prefix_cache.time.monotonic()
    monkeypatch.setattr(
        llm_prefix_cache.time,
        "monotonic",
        lambda: now + llm_prefix_cache.CREATE_FAILURE_BACKOFF_SECONDS + 1,
    )
    with shared_prefix(opening):
        _section_call(gateway, opening)
    assert len(fake.creates) == 3


def test_a_call_still_running_after_the_draft_ends_makes_no_cache() -> None:
    fake = _FakeVertex()
    gateway = _gemini(fake)
    opening = "x" * MIN_CACHED_CHARS
    with shared_prefix(opening) as prefix:
        _section_call(gateway, opening)
    assert prefix is not None
    assert fake.deletes == [CACHE_NAME]
    # A section call the failed main draft could not cancel asks for another model.
    assert prefix.gemini_cache(fake, "gemini-other") is None
    assert [c["model"] for c in fake.creates] == ["gemini-test"]


def test_a_cache_whose_create_outlives_the_draft_is_deleted_at_once() -> None:
    fake = _FakeVertex()
    prefix = llm_prefix_cache.SharedPrefix("x" * MIN_CACHED_CHARS)
    create = fake.caches.create

    def release_during_create(**kwargs: Any) -> Any:
        prefix.release()
        return create(**kwargs)

    fake.caches = SimpleNamespace(create=release_during_create, delete=fake.caches.delete)
    assert prefix.gemini_cache(fake, "gemini-test") is None
    assert fake.deletes == [CACHE_NAME]
