# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The section calls of one draft share their opening transcript, primed once.

Every section call's prompt opens with the same bytes, the transcript, and its
own instructions follow. Through the Gemini gateway, with a fake Vertex client
in place of the real one, every section call is sent opening with that
transcript and no system instruction, after one short prime of it per model
that the calls wait for; a prime that fails never fails the draft.
"""

from __future__ import annotations

import contextvars
import json
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from app.models import Patient, Transcript
from app.notes.chart_context import ChartContext
from app.notes.practice_types import PracticeNoteTypeSpec, to_definition
from app.notes.section_calls import SEGMENT_IDS_RULE, TRANSCRIPT_HEADING, transcript_first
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
from app.services.llm_prefix_cache import MIN_PRIMED_CHARS, PRIME_PROMPT, shared_prefix
from app.services.note_generation_service import RegistryNoteGenerationService
from app.services.risk_section_call import SCHEMA_TITLE as RISK_TITLE
from app.services.risk_section_call import SYSTEM_PROMPT as RISK_SYSTEM
from app.services.source_attribution_service import format_transcript_with_segment_ids
from app.services.structured_llm_gateway import (
    GeminiStructuredLLMGateway,
    StructuredCompletion,
    StructuredLLMGateway,
)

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
    # The calls send no system instruction there, so the rule every call
    # needs is in the bytes they share.
    assert opening.endswith(f"\n\n{SEGMENT_IDS_RULE}\n\n")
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
# The prime, through the Gemini gateway
# ---------------------------------------------------------------------------


@dataclass
class _FakeVertex:
    """The corner of the google-genai client the gateway touches."""

    prime_error: Exception | None = None
    generated: list[dict[str, Any]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)
    on_prime: Any = None

    def __post_init__(self) -> None:
        self.models = SimpleNamespace(generate_content=self._generate)

    def _generate(self, *, model: str, contents: Any, config: Any) -> Any:
        prime = str(contents).endswith(PRIME_PROMPT)
        with self.lock:
            self.generated.append(
                {"model": model, "contents": contents, "config": config, "prime": prime}
            )
        if prime and self.on_prime is not None:
            self.on_prime()
        if prime and self.prime_error is not None:
            raise self.prime_error
        return SimpleNamespace(text="{}", usage_metadata=None, candidates=[])

    def primes(self) -> list[dict[str, Any]]:
        return [g for g in self.generated if g["prime"]]

    def section_calls(self) -> list[dict[str, Any]]:
        """The section calls, known by their instructions (the Gemini schema has no title)."""
        return [g for g in self.generated if _section_system(g) is not None]


def _section_system(generated: dict[str, Any]) -> str | None:
    """The section call's instructions, sent as such or following the shared transcript."""
    config, contents = generated["config"], str(generated["contents"])
    for system in set(SECTION_SYSTEMS.values()):
        if config.system_instruction == system or f"\n\n{system}\n\n" in contents:
            return system
    return None


@pytest.fixture(autouse=True)
def _no_paused_primes() -> Any:
    """A failed prime pauses primes process-wide; no test inherits another's pause."""
    llm_prefix_cache._prime_failed_until.clear()
    yield
    llm_prefix_cache._prime_failed_until.clear()


def _gemini(fake: _FakeVertex) -> GeminiStructuredLLMGateway:
    gateway = GeminiStructuredLLMGateway()
    gateway._client = fake
    return gateway


def _section_call(gateway: StructuredLLMGateway, opening: str, model: str = "gemini-test") -> None:
    gateway.complete_structured(
        model=model,
        system_prompt="Rules.",
        user_prompt=f"{opening}Section.",
        response_schema={"type": "object", "properties": {}},
        max_output_tokens=10,
        retry_policy=SINGLE_ATTEMPT,
    )


def test_a_draft_primes_once_then_every_section_call_opens_with_the_same_bytes() -> None:
    fake = _FakeVertex()
    _draft(_gemini(fake), LONG)
    opening = _opening(LONG)
    (prime,) = fake.primes()
    assert prime["contents"] == f"{opening}{PRIME_PROMPT}"
    assert prime["config"].system_instruction is None
    assert prime["config"].max_output_tokens == llm_prefix_cache.PRIME_MAX_OUTPUT_TOKENS
    # The prime is sent before any section call, and waited for.
    assert fake.generated.index(prime) < min(fake.generated.index(g) for g in fake.section_calls())
    sections = fake.section_calls()
    assert len(sections) == len(SECTION_TITLES)
    for g in sections:
        # No system instruction ahead of the transcript: the request opens with it.
        assert g["config"].system_instruction is None
        contents = g["contents"]
        assert contents.startswith(opening)
        rest = contents[len(opening) :]
        # The call's own instructions open what follows the transcript.
        assert rest.startswith(f"{_section_system(g)}\n\n")
        assert "Fields:" in rest
        assert TRANSCRIPT_HEADING not in rest
    # A call not opening with the transcript (the main draft) is sent as it was.
    others = [g for g in fake.generated if g not in sections and not g["prime"]]
    assert others
    assert all(g["config"].system_instruction for g in others)


def test_a_failed_prime_leaves_every_call_sent_with_the_shared_opening(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = _FakeVertex(prime_error=RuntimeError("quota"))
    _draft(_gemini(fake), LONG)
    opening = _opening(LONG)
    # Tried once for the draft, not once per call.
    assert len(fake.primes()) == 1
    sections = fake.section_calls()
    assert len(sections) == len(SECTION_TITLES)
    assert all(g["contents"].startswith(opening) for g in sections)
    event = llm_prefix_cache.PRIME_FAILED_EVENT
    failed = [r for r in caplog.records if r.getMessage().startswith(event)]
    assert len(failed) == 1
    assert "quota" not in failed[0].getMessage()


def test_a_short_visit_keeps_the_shared_opening_and_sends_no_prime() -> None:
    fake = _FakeVertex()
    _draft(_gemini(fake), SHORT)
    opening = _opening(SHORT)
    assert len(opening) < MIN_PRIMED_CHARS
    assert fake.primes() == []
    sections = fake.section_calls()
    assert len(sections) == len(SECTION_TITLES)
    for g in sections:
        assert g["config"].system_instruction is None
        assert g["contents"].startswith(opening)


def test_outside_a_draft_a_call_is_sent_as_it_was() -> None:
    fake = _FakeVertex()
    opening = "x" * MIN_PRIMED_CHARS
    _section_call(_gemini(fake), opening)
    (call,) = fake.generated
    assert call["config"].system_instruction == "Rules."
    assert call["contents"] == f"{opening}Section."


def test_concurrent_calls_for_one_model_share_one_prime_and_start_after_it() -> None:
    fake = _FakeVertex()
    gateway = _gemini(fake)
    opening = "x" * MIN_PRIMED_CHARS
    calls = 6
    gate = threading.Barrier(calls)

    def call() -> None:
        gate.wait()
        _section_call(gateway, opening)

    with shared_prefix(opening):
        threads = [
            threading.Thread(target=contextvars.copy_context().run, args=(call,))
            for _ in range(calls)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert len(fake.primes()) == 1
    assert fake.generated[0]["prime"]
    assert len(fake.generated) == calls + 1


def test_no_section_call_is_sent_until_the_prime_has_returned() -> None:
    sent_while_priming: list[int] = []
    fake = _FakeVertex()

    def slow_prime() -> None:
        time.sleep(0.3)
        sent_while_priming.append(len(fake.generated) - 1)

    fake.on_prime = slow_prime
    gateway = _gemini(fake)
    opening = "x" * MIN_PRIMED_CHARS
    calls = 6
    gate = threading.Barrier(calls)

    def call() -> None:
        gate.wait()
        _section_call(gateway, opening)

    with shared_prefix(opening):
        threads = [
            threading.Thread(target=contextvars.copy_context().run, args=(call,))
            for _ in range(calls)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    # A call sent while the prime runs finds nothing cached.
    assert sent_while_priming == [0]
    assert len(fake.generated) == calls + 1


def test_after_a_failed_prime_later_drafts_send_none_for_that_model_for_a_while(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeVertex(prime_error=RuntimeError("busy"))
    gateway = _gemini(fake)
    opening = "x" * MIN_PRIMED_CHARS
    for _ in range(3):
        with shared_prefix(opening):
            _section_call(gateway, opening)
    # One prime for three drafts; every call went.
    assert len(fake.primes()) == 1
    assert len(fake.generated) == 4
    # Another model is not paused by this one's failure.
    with shared_prefix(opening):
        _section_call(gateway, opening, model="gemini-other")
    assert [g["model"] for g in fake.primes()] == ["gemini-test", "gemini-other"]
    # Once the pause is over, a prime is sent again.
    now = llm_prefix_cache.time.monotonic()
    monkeypatch.setattr(
        llm_prefix_cache.time,
        "monotonic",
        lambda: now + llm_prefix_cache.PRIME_FAILURE_BACKOFF_SECONDS + 1,
    )
    with shared_prefix(opening):
        _section_call(gateway, opening)
    assert len(fake.primes()) == 3


def test_a_call_still_running_after_the_draft_ends_sends_no_prime() -> None:
    fake = _FakeVertex()
    gateway = _gemini(fake)
    opening = "x" * MIN_PRIMED_CHARS
    with shared_prefix(opening) as prefix:
        _section_call(gateway, opening)
    # A section call the failed main draft could not cancel asks for another model.
    prefix.prime_gemini(
        "gemini-other",
        lambda contents: fake.models.generate_content(
            model="gemini-other", contents=contents, config=None
        ),
    )
    assert [g["model"] for g in fake.primes()] == ["gemini-test"]


def test_the_prime_usage_is_logged_as_its_own_operation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    fake = _FakeVertex()
    opening = "x" * MIN_PRIMED_CHARS
    with shared_prefix(opening):
        _section_call(_gemini(fake), opening)
    primed = [r for r in caplog.records if r.getMessage().startswith(llm_prefix_cache.PRIMED_EVENT)]
    assert len(primed) == 1
    assert primed[0].llm_model == "gemini-test"
    assert isinstance(primed[0].latency_ms, int)


def test_a_model_the_cache_cannot_serve_is_not_primed_and_another_still_is() -> None:
    fake = _FakeVertex()
    gateway = _gemini(fake)
    opening = "x" * MIN_PRIMED_CHARS
    with shared_prefix(opening):
        _section_call(gateway, opening, model="gemini-4-argon")
        _section_call(gateway, opening)
    assert [g["model"] for g in fake.primes()] == ["gemini-test"]
    argon = [g for g in fake.generated if g["model"] == "gemini-4-argon"]
    assert len(argon) == 1
    assert argon[0]["contents"].startswith(opening)
    assert argon[0]["config"].system_instruction is None
