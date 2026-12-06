# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Note-type generation service.

One implementation, one code path: every registered note type
(``"soap"``, ``"narrative"``, future DAP/BIRP/…) flows through
:meth:`RegistryNoteGenerationService._generate_via_registry`, which uses
the :class:`StructuredLLMGateway` to issue a single Gemini call whose
response is constrained to a JSON schema derived from the registry
shape.

A definition may opt out of the auto-built prompt by setting
:attr:`NoteTypeDefinition.prompt_builder` — SOAP does this to preserve
the hand-tuned clinical prompt migrated from the legacy plugin.
"""

import contextvars
import dataclasses
import functools
import json
import logging
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..models import (
    AssessmentNote,
    ObjectiveNote,
    Patient,
    PlanNote,
    SOAPNote,
    SOAPSentence,
    SubjectiveNote,
    Transcript,
)
from ..notes import NoteTypeDefinition, NoteTypeRegistry, get_default_registry
from ..notes.chart_context import ChartContext, render_chart_block, render_reference_block
from ..notes.chart_fields import (
    RenderedField,
    Statements,
    compose_all,
    rendered_fields,
    without_rendered,
)
from ..notes.client_present import (
    DICTATED_HEADING,
    TimedSegment,
    segments_from_transcript,
    split_at_boundary,
    split_dictated,
)
from ..notes.diagnoses import DIAGNOSES_KIND_LABEL, DIAGNOSES_SCHEMA, coerce_diagnoses
from ..notes.dictated_numbers import (
    known_diagnosis_codes,
    normalise_dictated_numbers,
    without_unparsed_codes,
)
from ..notes.practice_types import PromptBlocks, render_system_prompt, render_user_prompt
from ..notes.prompts.soap import SOAP_SYSTEM_PROMPT
from ..notes.section_calls import (
    BACKGROUND,
    CHART_CALLS,
    CLINICAL_HISTORY,
    HPI,
    PSYCHOTHERAPY,
    RISK_MSE,
    SectionField,
    code_written_fields,
    model_key,
    section_call_fields,
    without_fields,
)
from ..notes.visit_times import (
    PSYCHOTHERAPY_SECTION_KEY,
    PSYCHOTHERAPY_TIME_FIELD,
    TurnLabel,
    client_present_turns,
    dictated_time_text,
)
from ..reliability import LLM_LONG_REQUEST
from ..settings import get_settings
from . import history_section_call, hpi_section_call, psychotherapy_section_call, risk_section_call
from .ai_features import AIFeature
from .chart_field_extraction import SCHEMA_TITLE, extract_statements
from .hedged_structured_llm_gateway import generation_gateway
from .source_attribution_service import (
    build_attribution_prompt,
    build_claims_from_soap,
    format_transcript_with_segment_ids,
    parse_attribution_response,
)
from .structured_llm_gateway import (
    StructuredCompletion,
    StructuredLLMGateway,
    StructuredOutputTruncatedError,
)
from .therapy_labels import (
    LABEL_SCHEMA,
    LABEL_SYSTEM_PROMPT,
    TIME_INSTRUCTIONS,
    TIME_KEY,
    TIME_SCHEMA,
    label_turns,
    propose,
    stated_time,
)

logger = logging.getLogger(__name__)

#: One structured call: ``(system_prompt, user_prompt, response_schema)`` to the reply.
CompleteStructured = Callable[[str, str, dict[str, Any]], dict[str, Any]]

Labelled = tuple[dict[float, TurnLabel], float | None]
"""Turn labels keyed by each turn's start, and the start of the turn the clinician
cued the therapy with (:func:`.therapy_labels.label_turns`)."""


@dataclass(frozen=True)
class _TherapyLane:
    """What the psychotherapy lane found: the turn labels, and the block, unless the
    labels found no therapy and it is left to the caller (``block`` is ``None``)."""

    labels: dict[float, TurnLabel]
    cue: float | None
    fields: Sequence[SectionField]
    draft: Callable[[], dict[str, dict[str, Any]]]
    block: dict[str, dict[str, Any]] | None


@dataclass(frozen=True, slots=True)
class _RegistryDraft:
    """The drafted content, the psychotherapy time the clinician stated, the turn
    labels when they were made beside the draft, and what the extraction call found
    the visit said about the fields printed from the chart."""

    content: dict[str, Any]
    time_reply: dict[str, Any] | None
    labelled: Labelled | None
    statements: Statements | None


class TransientNoteGenerationError(Exception):
    """LLM note generation failed for a transient, retryable reason.

    Distinguishes a provider rate-limit / resource-exhausted / temporary
    outage (worth retrying — the same transcript would likely succeed later)
    from a deterministic failure (bad prompt, invalid JSON) that never will.
    The caller uses this to let Cloud Tasks retry instead of marking the
    session permanently ``failed``.
    """


class EmptyNoteGenerationError(ValueError):
    """The model answered, twice, without filling any field of the note.

    A deterministic failure like any other ``ValueError`` here, kept apart so
    the session can say why it failed.
    """


# Substrings that mark a transient provider failure anywhere in the error
# chain. The gateway flattens the provider exception into a RuntimeError but
# chains the original via ``from exc``, so the raw 429/RESOURCE_EXHAUSTED text
# survives on ``__cause__``.
_TRANSIENT_LLM_MARKERS = (
    "429",
    "RESOURCE_EXHAUSTED",
    "TOO MANY REQUESTS",
    "RATE LIMIT",
    "503",
    "UNAVAILABLE",
)


def _is_transient_llm_error(exc: BaseException) -> bool:
    """True if the error (or anything it chains) looks transient/retryable."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        code = getattr(cur, "code", None) or getattr(cur, "status_code", None)
        if code in (429, 503):
            return True
        if any(marker in str(cur).upper() for marker in _TRANSIENT_LLM_MARKERS):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


SOAP_KEY = "soap"
_DEFAULT_GENERATION_PROMPT_SYSTEM = (
    "You are a clinical documentation assistant. Populate the requested "
    "note structure from the supplied therapy-session transcript. Use "
    "neutral, clinically-appropriate language. If a field cannot be "
    "inferred from the transcript, return an empty string (or empty list "
    "for list-shaped fields)."
)
_SOAP_ATTRIBUTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "attributions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "claim": {"type": "integer"},
                    "segments": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["claim", "segments"],
            },
        }
    },
    "required": ["attributions"],
}
_ATTRIBUTION_SYSTEM_PROMPT = (
    "You are an evidence-attribution assistant. Map each "
    "claim number to the transcript segment ids (the "
    "numbers after S in [Sn]) that support it. Return "
    "ONLY a JSON object."
)
"""Structured schema for Call-2. A map of arbitrary claim-number keys →
segment-id arrays can't be constrained by the SDK's controlled-generation
schema, and a bare ``{"type": "object"}`` makes the model return ``{}`` on a
long transcript (silent all-fail). So the response is an explicit list of
``{claim, segments}`` objects — a shape the schema can pin down —
which :func:`parse_attribution_response` normalizes back into the map."""


@dataclass
class GeneratedNote:
    """Result returned by :class:`NoteGenerationService`.

    ``content`` is the registry-shaped dict ``{section_key: {field_key: value}}``
    persisted to ``NoteRow.content``. For SOAP, the :class:`SOAPNote`
    dataclass (with per-sentence source attribution) is additionally
    exposed on ``soap_note`` so downstream code that still depends on
    that shape works unchanged.
    """

    note_type: str
    content: dict[str, Any] = field(default_factory=dict)
    soap_note: SOAPNote | None = None
    #: Version of a practice-defined type the content was generated from.
    note_type_version: int | None = None
    #: The psychotherapy time the clinician dictated and the proposed turn
    #: labels, for a type with a psychotherapy section (see
    #: :mod:`app.services.therapy_labels`).
    psychotherapy_proposal: dict[str, Any] | None = None
    #: What the extraction call found the visit said about the fields printed from
    #: the chart, with the lines that say it; ``None`` when no extraction ran. The
    #: proposal call reads it (see :mod:`app.chart_proposals.drafting`).
    chart_statements: Statements | None = None


class RestrictedNoteGenerationError(ValueError):
    """A restricted note type was asked to be generated.

    A restricted note (a psychotherapy note) is written by hand. Raised
    before any prompt is built or any model is called, by every
    implementation, so no path that reaches generation can draft one.
    """


def _refuse_restricted(definition: NoteTypeDefinition) -> None:
    if definition.restricted:
        raise RestrictedNoteGenerationError(
            f"Note type {definition.key!r} is written by hand, not generated"
        )


class NoteGenerationService(ABC):
    """Abstract interface for note generation across all note types."""

    @abstractmethod
    def generate_note(
        self,
        note_type: str,
        transcript: Transcript,
        patient: Patient,
        session_date: datetime,
        inputs: Mapping[str, str] | None = None,
        definition: NoteTypeDefinition | None = None,
        client_present_end_seconds: float | None = None,
        chart: ChartContext | None = None,
        current_note: Mapping[str, Any] | None = None,
    ) -> GeneratedNote:
        """Generate a note of ``note_type`` from ``transcript``.

        ``inputs`` are the values supplied for the type's declared inputs.
        ``client_present_end_seconds`` is where the client left the recording
        (see :mod:`app.notes.client_present`); what the clinician said after
        it reaches the model as a separate addendum.
        ``definition`` is the type already resolved by a caller that is
        about to release its database connection: a practice type is read
        from the database, and resolving it here would reopen a connection
        and hold it across the model call. ``chart`` is the client's problem
        list and allergy record, read by the caller for the same reason;
        ``None`` drafts without them (a preview has no client).
        ``current_note`` is the note as the clinician has it, when this is a
        redraft: its facts are kept unless something newer changes them.

        Raises:
            KeyError: If ``note_type`` is not registered.
            ValueError: If generation fails.
        """

    def chart_proposal_completion(self) -> CompleteStructured | None:
        """The structured call a draft's chart proposals are asked through.

        The same model and provider as the draft (see
        :mod:`app.chart_proposals.drafting`). ``None`` proposes nothing.
        """
        return None


class RegistryNoteGenerationService(NoteGenerationService):
    """Real implementation: registry-driven prompts via the structured gateway.

    SOAP and every other registered note type share the same pipeline:

    1. Build the user prompt — either from the definition's
       ``prompt_builder`` (SOAP today) or auto-synthesized from each
       field's ``ai_hint``.
    2. Build a JSON response schema mirroring the registry shape.
    3. Call :class:`StructuredLLMGateway`, get a parsed dict back.
    4. Coerce the dict into the registry shape (filling missing fields).
    5. For SOAP only: wrap into :class:`SOAPNote` and run the Call-2
       source-attribution pass that links each generated sentence back
       to transcript segment ids.
    """

    def __init__(
        self,
        therapist_name: str | None = None,
        registry: NoteTypeRegistry | None = None,
        llm_gateway: StructuredLLMGateway | None = None,
        model: str | None = None,
    ) -> None:
        self.therapist_name = therapist_name or "Therapist"
        self.registry = registry or get_default_registry()
        self._llm_gateway = llm_gateway or generation_gateway(AIFeature.NOTE_GENERATION)
        self._model = model

    def _resolve_model(self, call: str | None = None) -> str:
        """The note model; for a section call, its own ``AI_MODELS`` key's model when set."""
        if self._model is not None:
            return self._model
        settings = get_settings()
        note_model = settings.model_for(AIFeature.NOTE_GENERATION, settings.ai_model)
        return settings.model_for(model_key(call), note_model) if call else note_model

    def generate_note(
        self,
        note_type: str,
        transcript: Transcript,
        patient: Patient,
        session_date: datetime,
        inputs: Mapping[str, str] | None = None,
        definition: NoteTypeDefinition | None = None,
        client_present_end_seconds: float | None = None,
        chart: ChartContext | None = None,
        current_note: Mapping[str, Any] | None = None,
    ) -> GeneratedNote:
        definition = definition or self.registry.get(note_type)
        _refuse_restricted(definition)
        # Codes and times the transcriber ran together, read back before any call sees them.
        numbers = normalise_dictated_numbers(
            transcript.content, known_diagnosis_codes(chart, current_note)
        )
        transcript = Transcript(format=transcript.format, content=numbers.content)
        # The recording's own turns; anything dictated after it has no recording times.
        recording, dictated = split_dictated(transcript.content)
        segments = segments_from_transcript(Transcript(format=transcript.format, content=recording))
        asks_start = client_present_end_seconds != 0 and any(
            s.key == PSYCHOTHERAPY_SECTION_KEY for s in definition.sections
        )
        turns = client_present_turns(segments, client_present_end_seconds)
        draft = self._generate_via_registry(
            definition,
            transcript,
            patient,
            session_date,
            inputs or {},
            client_present_end_seconds,
            segments=segments,
            dictated=dictated,
            asks_start=asks_start,
            turns=turns,
            chart=chart,
            current_note=current_note,
        )
        content = draft.content
        # Judged on what the calls wrote, before code below rewrites a field
        # (a time read back as not stated) and after it may fill one (the
        # dictated time): a note is refused only if both leave it empty.
        drafted_nothing = client_present_end_seconds != 0 and not _has_content(content)
        if note_type == SOAP_KEY:
            _refuse_empty(definition, content, expect_content=drafted_nothing)
            soap_note = _coerce_content_to_soap_note(content)
            self._run_source_attribution(soap_note, transcript.content)
            return GeneratedNote(
                note_type=SOAP_KEY,
                content=soap_note.to_dict(),
                soap_note=soap_note,
            )
        proposal = None
        if asks_start:
            said = stated_time(draft.time_reply)
            # The field states the dictated time as rendered from its parts,
            # so what the clinician said is compared by parts, never re-read.
            content[PSYCHOTHERAPY_SECTION_KEY][PSYCHOTHERAPY_TIME_FIELD] = dictated_time_text(said)
            # Labelled beside the draft when the psychotherapy call ran (they
            # decided whether it did); after it, with the draft, otherwise.
            labels, cue = draft.labelled or label_turns(content, turns, self._complete_labels)
            proposal = propose(said, labels, cue)
        content = without_unparsed_codes(content, numbers)
        _refuse_empty(definition, content, expect_content=drafted_nothing)
        return GeneratedNote(
            note_type=note_type,
            content=content,
            note_type_version=definition.version,
            psychotherapy_proposal=proposal,
            chart_statements=draft.statements,
        )

    def _generate_via_registry(
        self,
        definition: NoteTypeDefinition,
        transcript: Transcript,
        patient: Patient,
        session_date: datetime,
        inputs: Mapping[str, str],
        client_present_end_seconds: float | None = None,
        *,
        segments: Sequence[TimedSegment] = (),
        dictated: str = "",
        asks_start: bool = False,
        turns: Sequence[TimedSegment] = (),
        chart: ChartContext | None = None,
        current_note: Mapping[str, Any] | None = None,
    ) -> _RegistryDraft:
        """The note drafted against ``definition`` (:class:`_RegistryDraft`).

        Fields printed from the chart are written in code (:mod:`app.notes.chart_fields`)
        and left out of the model's request; what the visit said about them comes
        from a small extraction call that runs beside the draft. The history of
        present illness, the risk, mental status and measures sections, and the
        related history and background sections, and the psychotherapy block are
        each drafted by a call of their own beside it too
        (:mod:`app.notes.section_calls`), and are left out of the main request.
        The psychotherapy block's call runs only when the visit had therapy
        (:meth:`_start_psychotherapy`).
        """
        full_definition = definition
        rendered = rendered_fields(definition)
        statements = (
            self._start_extraction(rendered, chart or ChartContext(), inputs, transcript.content)
            if rendered
            else None
        )
        definition = without_rendered(definition)
        # The clinician's word for the person seen, which a type's prompts may
        # place as {term}; the chart carries it from whoever reads the note.
        person = chart.person if chart is not None else ChartContext().person
        chart_block = _chart_block(definition, chart, rendered)
        routed, drafted = self._start_section_calls(
            definition, person, transcript.content, current_note, chart_block
        )
        # No client in the recording, no therapy: the block stays empty, unasked.
        therapy = self._start_psychotherapy(
            routed[PSYCHOTHERAPY] if client_present_end_seconds != 0 else [],
            person,
            transcript.content,
            current_note,
            turns if asks_start else None,
            _entered_choices(definition, inputs),
        )
        apart = [f for fields in routed.values() for f in fields]
        definition = without_fields(definition, [*apart, *code_written_fields(definition)])
        side_calls: list[Future[Any]] = [
            *drafted,
            *([statements] if statements else []),
            *([therapy] if therapy else []),
        ]
        addendum = ""
        if client_present_end_seconds is not None and segments:
            split = split_at_boundary(segments, client_present_end_seconds)
            transcript = Transcript(format="txt", content=split.session_lines or _NO_CLIENT_PRESENT)
            # Dictated later, after the recording: addendum too.
            addendum = "\n\n".join(p for p in (split.addendum_lines, dictated) if p)
            if client_present_end_seconds == 0:
                definition = _without_psychotherapy(definition)

        system_prompt = _system_prompt(definition, person)
        if definition.prompt_builder is not None:
            user_prompt = definition.prompt_builder(definition, transcript, patient, session_date)
            # A hand-tuned prompt has no place for the chart; it goes first.
            if chart_block:
                user_prompt = f"{chart_block}\n\n{user_prompt}"
        elif definition.user_template is not None or definition.inputs:
            user_prompt = render_user_prompt(
                definition,
                transcript,
                session_date,
                inputs,
                PromptBlocks(fields=_fields_block(definition), chart=chart_block, person=person),
            )
        else:
            user_prompt = _build_registry_user_prompt(
                definition, transcript, session_date, chart_block
            )
        if addendum:
            addendum_block = _addendum_block(addendum, apart=bool(routed[RISK_MSE]))
            user_prompt = f"{user_prompt}\n\n{addendum_block}"
        user_prompt += _drafted_apart_block(full_definition, apart, person)
        if current_note:
            elsewhere = {(r.section, r.field.key) for r in rendered}
            elsewhere |= {(f.section, f.field.key) for f in apart}
            kept = _without_fields(current_note, elsewhere)
            user_prompt = f"{user_prompt}\n\n{_current_note_block(kept)}"

        schema = _build_registry_response_schema(definition)
        if asks_start:
            user_prompt = f"{user_prompt}\n\n{TIME_INSTRUCTIONS}"
            schema["properties"][TIME_KEY] = TIME_SCHEMA
        try:
            completion, asked = self._complete_populated_draft(
                definition,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_schema=schema,
                # With no client in the recording an empty draft is a fair answer.
                expect_content=client_present_end_seconds != 0,
            )
        except BaseException:
            # The draft failed; the calls beside it are not waited for.
            for side_call in side_calls:
                side_call.cancel()
            raise

        # Coerced against what was asked for (above), then against the whole
        # type, so a section left out of the request comes back present and empty.
        stated = completion.data.get(TIME_KEY) if asks_start else None
        content = _with_written(
            _coerce_registry_response(full_definition, asked),
            full_definition,
            chart,
            inputs,
            statements,
        )
        # The calls beside the draft, waited for in turn; the psychotherapy block last.
        content, labelled = _with_psychotherapy(_with_drafted(content, drafted), therapy, stated)
        return _RegistryDraft(
            content=content,
            time_reply=stated,
            labelled=labelled,
            statements=statements.result() if statements else None,
        )

    def _complete_populated_draft(
        self,
        definition: NoteTypeDefinition,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, Any],
        expect_content: bool,
    ) -> tuple[StructuredCompletion, dict[str, Any]]:
        """The main draft call and its answer coerced to ``definition``.

        An answer that fills none of the fields asked for is asked once more:
        the coercion would otherwise turn an answer it cannot read into
        sections that are present and empty. After a second empty answer the
        first configured fallback model for note generation, if there is one,
        is asked once: the fallbacks otherwise step in only when the model
        errors or is slow, and an answer that arrives on time with nothing in
        it is neither. A last empty answer is returned as it is; whether the
        note as a whole has anything in it is decided once the calls beside
        the draft are in and the dictated time is placed (:func:`_refuse_empty`,
        from :meth:`generate_note`), since they may fill the rest.
        """
        asks_fields = any(section.fields for section in definition.sections)
        for attempt in (1, 2):
            completion = self._complete_structured_with_retry(
                note_key=definition.key,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_schema=response_schema,
            )
            asked = _coerce_registry_response(definition, completion.data)
            if not (expect_content and asks_fields) or _has_content(asked):
                return completion, asked
            # The answer's shape, never its content: expected keys and the
            # type each arrived as, and how many keys were not asked for.
            logger.warning(
                "Draft for note_type=%s filled no field (attempt %d of 2; %s; "
                "output_tokens=%s finish_reason=%s)",
                definition.key,
                attempt,
                _answer_shape(definition, completion.data),
                completion.output_tokens,
                completion.finish_reason,
            )
        fallback = self._empty_answer_fallback()
        if fallback is not None:
            logger.warning(
                "Draft for note_type=%s filled no field twice; asking the fallback model %s once",
                definition.key,
                fallback,
            )
            completion = self._complete_structured_with_retry(
                note_key=definition.key,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_schema=response_schema,
                model=fallback,
            )
            asked = _coerce_registry_response(definition, completion.data)
            if not _has_content(asked):
                logger.warning(
                    "Draft for note_type=%s filled no field on the fallback model either (%s; "
                    "output_tokens=%s finish_reason=%s)",
                    definition.key,
                    _answer_shape(definition, completion.data),
                    completion.output_tokens,
                    completion.finish_reason,
                )
        return completion, asked

    def _empty_answer_fallback(self) -> str | None:
        """The model to ask after two empty drafts: the first configured
        fallback for note generation that is not the model already asked.

        ``None`` for a service built with a pinned model, which callers use to
        say exactly which model answers, and when no fallback is configured.
        """
        if self._model is not None:
            return None
        primary = self._resolve_model()
        for candidate in get_settings().fallbacks_for(AIFeature.NOTE_GENERATION):
            if candidate != primary:
                return candidate
        return None

    def _start_extraction(
        self,
        rendered: list[RenderedField],
        chart: ChartContext,
        inputs: Mapping[str, str],
        transcript_content: str,
    ) -> Future[Statements]:
        """The extraction call, started beside the draft: both need only what is known now."""

        def complete(
            system_prompt: str, user_prompt: str, response_schema: dict[str, Any]
        ) -> dict[str, Any]:
            settings = get_settings()
            return self._complete_structured_with_retry(
                note_key=f"{SCHEMA_TITLE} extraction",
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_schema=response_schema,
                temperature=0.0,
                max_output_tokens=settings.note_source_attribution_max_output_tokens,
                thinking_budget=settings.note_source_attribution_thinking_budget,
            ).data

        context = contextvars.copy_context()
        return _extraction_executor().submit(
            context.run,
            _extract_logged,
            complete,
            rendered,
            chart,
            inputs,
            transcript_content,
        )

    def _start_section_calls(
        self,
        definition: NoteTypeDefinition,
        person: str,
        transcript_content: str,
        current_note: Mapping[str, Any] | None,
        chart_block: str | None,
    ) -> tuple[dict[str, list[SectionField]], list[Future[dict[str, dict[str, Any]]]]]:
        """Each section call's fields for ``definition``, and those with any started.

        The history calls (:data:`CHART_CALLS`) are handed ``chart_block``, the
        chart as the main draft carries it. The psychotherapy call is not
        started here: whether it runs is decided first (:meth:`_start_psychotherapy`).
        """
        routed = {call: section_call_fields(definition, call) for call in SECTION_DRAFTS}
        started = [
            self._start_section_call(
                call,
                fields,
                person,
                transcript_content,
                current_note,
                (chart_block or "") if call in CHART_CALLS else "",
            )
            for call, fields in routed.items()
            if fields and call != PSYCHOTHERAPY
        ]
        return routed, started

    def _start_psychotherapy(
        self,
        fields: list[SectionField],
        person: str,
        transcript_content: str,
        current_note: Mapping[str, Any] | None,
        turns: Sequence[TimedSegment] | None,
        entered: str,
    ) -> Future[_TherapyLane] | None:
        """The psychotherapy block's lane, started beside the draft; ``None`` with no fields.

        The client-present turns are labelled first (``None``: not labelled).
        Where the labels find no therapy, and a redraft's note has nothing in
        the block, the lane stops there and no model is asked to write the
        block; the caller then drafts it only if the main draft returns a
        dictated psychotherapy time, and otherwise leaves it empty
        (:func:`_with_psychotherapy`). Labels that could not be made decide
        nothing, and the block is drafted.
        """
        if not fields:
            return None
        draft = self._section_call_runner(
            PSYCHOTHERAPY, fields, person, transcript_content, current_note, entered
        )
        paths = {(f.section, f.field.key) for f in fields}
        current_block = any(
            _has_text(v)
            for section in (_only_fields(current_note, paths) if current_note else {}).values()
            if isinstance(section, Mapping)
            for v in section.values()
        )

        def run() -> _TherapyLane:
            labels, cue = (
                label_turns(None, turns, self._complete_labels) if turns is not None else ({}, None)
            )
            gated = psychotherapy_section_call.no_therapy(
                labels, dictated_time=False, current_block=current_block
            )
            return _TherapyLane(labels, cue, fields, draft, None if gated else draft())

        context = contextvars.copy_context()
        return _extraction_executor().submit(context.run, run)

    def _section_call_runner(
        self,
        call: str,
        fields: list[SectionField],
        person: str,
        transcript_content: str,
        current_note: Mapping[str, Any] | None,
        given: str = "",
    ) -> Callable[[], dict[str, dict[str, Any]]]:
        """A section call (:data:`SECTION_DRAFTS`) ready to run, on any thread.

        Drafted like the main call (same budgets and retry), on the model its
        own key names, else the note model. A redraft's current note goes to it
        for its own fields only, with the same rule the main call gets; ``given``
        (the values the clinician entered, or the chart) goes with it where given.
        """
        section_draft = SECTION_DRAFTS[call]

        def complete(
            system_prompt: str, user_prompt: str, response_schema: dict[str, Any]
        ) -> dict[str, Any]:
            return self._complete_structured_with_retry(
                note_key=section_draft.schema_title,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_schema=response_schema,
                call=call,
            ).data

        paths = {(f.section, f.field.key) for f in fields}
        current = _current_note_block(_only_fields(current_note, paths)) if current_note else None
        context_note = "\n\n".join(p for p in (given, current) if p) or None
        return functools.partial(
            _section_call_logged,
            section_draft,
            complete,
            fields,
            person,
            transcript_content,
            context_note,
        )

    def _start_section_call(
        self,
        call: str,
        fields: list[SectionField],
        person: str,
        transcript_content: str,
        current_note: Mapping[str, Any] | None,
        given: str = "",
    ) -> Future[dict[str, dict[str, Any]]]:
        """A section call (:data:`SECTION_DRAFTS`), started beside the draft."""
        context = contextvars.copy_context()
        return _extraction_executor().submit(
            context.run,
            self._section_call_runner(
                call, fields, person, transcript_content, current_note, given
            ),
        )

    def _complete_labels(self, prompt: str) -> dict[str, Any]:
        """One structured turn-labeling call; see :func:`.therapy_labels.label_turns`."""
        settings = get_settings()
        # The attribution call's budgets: both map turns, nearly mechanically.
        return self._llm_gateway.complete_structured(
            model=self._resolve_model(),
            system_prompt=LABEL_SYSTEM_PROMPT,
            user_prompt=prompt,
            response_schema=LABEL_SCHEMA,
            max_output_tokens=settings.note_source_attribution_max_output_tokens,
            thinking_budget=settings.note_source_attribution_thinking_budget,
            temperature=0.0,
            retry_policy=LLM_LONG_REQUEST,
        ).data

    def chart_proposal_completion(self) -> CompleteStructured:
        """A second call after the draft, budgeted like source attribution."""

        def complete(
            system_prompt: str, user_prompt: str, response_schema: dict[str, Any]
        ) -> dict[str, Any]:
            settings = get_settings()
            return self._llm_gateway.complete_structured(
                model=self._resolve_model(),
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_schema=response_schema,
                max_output_tokens=settings.note_source_attribution_max_output_tokens,
                thinking_budget=settings.note_source_attribution_thinking_budget,
                temperature=0.0,
                retry_policy=LLM_LONG_REQUEST,
            ).data

        return complete

    def _complete_structured_with_retry(
        self,
        *,
        note_key: str,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, Any],
        temperature: float | None = None,
        max_output_tokens: int | None = None,
        thinking_budget: int | None = None,
        call: str | None = None,
        model: str | None = None,
    ) -> StructuredCompletion:
        """Run a structured note completion, retrying once if truncated.

        ``model`` overrides the model ``call`` would resolve to.

        The output budget comes from ``note_max_output_tokens`` (env-tunable,
        generous by default). Thinking models spend part of that budget on
        reasoning, so a real, full-length transcript can still truncate the
        JSON tail; when the gateway reports the response was cut at the token
        cap we retry once at twice the budget before giving up. Any other
        failure (or a second truncation) raises ``ValueError`` so the caller's
        SOAP-generation-failed path runs — preserving the existing log line.

        With ``ai_model_fallbacks`` configured, each of the (at most two)
        gateway calls below is itself a sequence: the primary, each fallback,
        the primary again, one at a time, inside 300 s (see
        :mod:`.hedged_structured_llm_gateway`). Truncation ends that sequence
        at once so the larger budget is tried here, and a transient failure
        that outlasts every leg still raises
        :class:`TransientNoteGenerationError` for the job queue's retry.
        """
        settings = get_settings()
        base_budget = max_output_tokens or settings.note_max_output_tokens
        thinking = thinking_budget if thinking_budget is not None else settings.note_thinking_budget
        # A clinical note is faithful extraction, not creative writing — default
        # to the (deterministic) configured note temperature unless a caller
        # overrides it explicitly.
        temp = temperature if temperature is not None else settings.note_generation_temperature
        budgets = (base_budget, base_budget * 2)
        last_truncation: StructuredOutputTruncatedError | None = None
        for budget in budgets:
            try:
                return self._llm_gateway.complete_structured(
                    model=model or self._resolve_model(call),
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    response_schema=response_schema,
                    max_output_tokens=budget,
                    temperature=temp,
                    thinking_budget=thinking,
                    # Every call this service makes works a whole transcript,
                    # and a reasoning model drafting from one routinely runs
                    # past the request preset's 60 s attempt bound. The long
                    # preset keeps the client's long bound and still ends in
                    # two attempts: this runs on the transcription worker and
                    # behind a request (redraft, sample notes, chart
                    # proposals) alike, and a request must not be held open.
                    retry_policy=LLM_LONG_REQUEST,
                )
            except StructuredOutputTruncatedError as exc:
                last_truncation = exc
                logger.warning(
                    "Structured note output truncated for note_type=%s at "
                    "max_output_tokens=%d (%s)",
                    note_key,
                    budget,
                    "retrying at 2x" if budget == base_budget else "giving up after retry",
                )
                continue
            except Exception as exc:
                logger.exception("LLM generation failed for note_type=%s", note_key)
                if _is_transient_llm_error(exc):
                    # Retryable (e.g. provider 429). Surface it as such so the
                    # job can be retried instead of failing the session.
                    raise TransientNoteGenerationError(str(exc)) from exc
                raise ValueError(f"Note generation failed: {exc}") from exc

        logger.error(
            "LLM generation failed for note_type=%s: output still truncated "
            "after retry at %d tokens",
            note_key,
            budgets[-1],
        )
        raise ValueError(f"Note generation failed: {last_truncation}") from last_truncation

    def _run_source_attribution(self, soap_note: SOAPNote, transcript_content: str) -> None:
        """Run Call-2: ask the model which transcript segments support each claim.

        Modifies ``soap_note`` in-place by populating ``source_segment_ids``
        on each :class:`SOAPSentence`. Failures are logged but do not raise
        — the SOAP note remains valid (and persistable) without source
        links.
        """
        try:
            indexed_transcript = format_transcript_with_segment_ids(transcript_content)
            segment_count = len(indexed_transcript.strip().splitlines())
            claims = build_claims_from_soap(soap_note)
            if not claims:
                return

            prompt = build_attribution_prompt(claims, indexed_transcript)
            settings = get_settings()
            completion = self._llm_gateway.complete_structured(
                model=self._resolve_model(),
                system_prompt=_ATTRIBUTION_SYSTEM_PROMPT,
                user_prompt=prompt,
                response_schema=_SOAP_ATTRIBUTION_SCHEMA,
                retry_policy=LLM_LONG_REQUEST,
                # The output budget is shared between reasoning and output on a
                # thinking model. On a long indexed transcript the reasoning
                # alone could exhaust a small budget and truncate with zero
                # output (the mapping never emits). So we cap thinking
                # explicitly and give the call its own generous output budget,
                # sized so reasoning + the (small) mapping always fit. This
                # call is non-fatal — truncation just drops source links — but
                # we'd rather keep grounding working on real transcripts.
                max_output_tokens=settings.note_source_attribution_max_output_tokens,
                thinking_budget=settings.note_source_attribution_thinking_budget,
                temperature=0.0,
            )
            parse_attribution_response(
                json.dumps(completion.data),
                claims,
                max_segment_id=segment_count - 1,
            )
            logger.info("Source attribution completed: %d claims attributed", len(claims))
        except Exception:
            logger.warning(
                "Source attribution (Call 2) failed — SOAP note saved without source links",
                exc_info=True,
            )


def _coerce_content_to_soap_note(content: dict[str, Any]) -> SOAPNote:
    """Convert registry-shaped SOAP dict to :class:`SOAPNote` dataclasses.

    The registry shape (``{section: {field: value}}``) matches the SOAP
    JSON the legacy plugin produced; this is the same field-wrapping
    code, lifted unchanged from
    ``_generate_soap_via_plugin._convert_json_to_soap_note``.
    """
    s = content.get("subjective") or {}
    o = content.get("objective") or {}
    a = content.get("assessment") or {}
    p = content.get("plan") or {}

    def _wrap(text: str | None) -> SOAPSentence:
        return SOAPSentence(text=text or "")

    def _wrap_list(items: list[str] | None) -> list[SOAPSentence] | None:
        if items is None:
            return None
        return [SOAPSentence(text=item) for item in items]

    return SOAPNote(
        subjective=SubjectiveNote(
            chief_complaint=_wrap(s.get("chief_complaint")),
            mood_affect=_wrap(s.get("mood_affect")),
            symptoms=_wrap_list(s.get("symptoms")),
            client_narrative=_wrap(s.get("client_narrative")),
        ),
        objective=ObjectiveNote(
            appearance=_wrap(o.get("appearance")),
            behavior=_wrap(o.get("behavior")),
            speech=_wrap(o.get("speech")),
            thought_process=_wrap(o.get("thought_process")),
            affect_observed=_wrap(o.get("affect_observed")),
        ),
        assessment=AssessmentNote(
            clinical_impression=_wrap(a.get("clinical_impression")),
            progress=_wrap(a.get("progress")),
            risk_assessment=_wrap(a.get("risk_assessment")),
            functioning_level=_wrap(a.get("functioning_level")),
        ),
        plan=PlanNote(
            interventions_used=_wrap_list(p.get("interventions_used")),
            homework_assignments=_wrap_list(p.get("homework_assignments")),
            next_steps=_wrap_list(p.get("next_steps")),
            next_session=_wrap(p.get("next_session")),
        ),
    )


class MockNoteGenerationService(NoteGenerationService):
    """Mock implementation for testing without LLM credentials.

    Returns deterministic content for every registered note type. SOAP
    reuses the pre-change mock so existing goldens keep passing.
    """

    def __init__(self, registry: NoteTypeRegistry | None = None) -> None:
        self.registry = registry or get_default_registry()

    def generate_note(
        self,
        note_type: str,
        transcript: Transcript,  # noqa: ARG002  # deterministic mock ignores transcript
        patient: Patient,  # noqa: ARG002  # the diagnoses come from the chart's list
        session_date: datetime,  # noqa: ARG002  # deterministic mock ignores date
        inputs: Mapping[str, str] | None = None,  # noqa: ARG002  # mock ignores inputs
        definition: NoteTypeDefinition | None = None,
        client_present_end_seconds: float | None = None,  # noqa: ARG002  # mock ignores it
        chart: ChartContext | None = None,
        current_note: Mapping[str, Any] | None = None,  # noqa: ARG002  # mock ignores it
    ) -> GeneratedNote:
        definition = definition or self.registry.get(note_type)
        _refuse_restricted(definition)
        if note_type == SOAP_KEY:
            soap_note = _mock_soap_note(chart.active_diagnoses if chart else None)
            return GeneratedNote(
                note_type=SOAP_KEY,
                content=soap_note.to_dict(),
                soap_note=soap_note,
            )
        content = _mock_registry_content(definition, chart.active_diagnoses if chart else None)
        return GeneratedNote(
            note_type=note_type, content=content, note_type_version=definition.version
        )


def _mock_soap_note(listed: str | None) -> SOAPNote:
    """Deterministic SOAP note used by :class:`MockNoteGenerationService`."""
    diagnosis = listed or "General mental health concerns"

    def _s(text: str, ids: list[int] | None = None) -> SOAPSentence:
        return SOAPSentence(text=text, source_segment_ids=ids or [])

    return SOAPNote(
        subjective=SubjectiveNote(
            chief_complaint=_s(f"Client reports ongoing concerns related to {diagnosis}.", [0, 1]),
            mood_affect=_s(
                "Anxious but hopeful; reports mood improvement since last session.", [2]
            ),
            symptoms=[
                _s("Difficulty sleeping", [3]),
                _s("Racing thoughts", [4]),
                _s("Mild irritability", [5]),
            ],
            client_narrative=_s(
                "Describes experiencing varying levels of symptoms since "
                "last session. Reports some progress in using coping strategies "
                "discussed previously.",
                [1, 3, 4, 5],
            ),
        ),
        objective=ObjectiveNote(
            appearance=_s("Well-groomed and appropriately dressed."),
            behavior=_s("Cooperative and engaged throughout session. Made good eye contact."),
            speech=_s("Clear and coherent, normal rate and volume."),
            thought_process=_s("Linear and goal-directed."),
            affect_observed=_s(
                "Congruent with mood. Demonstrated insight into presenting concerns."
            ),
        ),
        assessment=AssessmentNote(
            clinical_impression=_s(
                f"Client continues to work on managing {diagnosis}. "
                "Shows engagement in treatment process and willingness to utilize "
                "therapeutic interventions.",
                [0, 1, 6],
            ),
            progress=_s(
                "Progress is evident in increased awareness and application of coping skills.",
                [6],
            ),
            risk_assessment=_s(
                "No acute safety concerns noted at this time. "
                "Denies suicidal or homicidal ideation.",
                [7],
            ),
            functioning_level=_s(
                "Moderate — able to maintain daily responsibilities with "
                "some difficulty during high-stress periods.",
                [3, 5],
            ),
        ),
        plan=PlanNote(
            interventions_used=[
                _s("CBT cognitive restructuring", [8]),
                _s("Mindfulness-based stress reduction", [9]),
            ],
            homework_assignments=[
                _s("Practice mindfulness exercises daily", [9]),
                _s("Complete thought record worksheet", [10]),
            ],
            next_steps=[
                _s("Review progress and adjust treatment plan as needed"),
                _s("Introduce exposure hierarchy if anxiety symptoms persist"),
            ],
            next_session=_s("Schedule follow-up session in one week.", [11]),
        ),
    )


def _mock_registry_content(definition: NoteTypeDefinition, listed: str | None) -> dict[str, Any]:
    """Deterministic registry-shaped content for non-SOAP note types."""
    diagnosis = listed or "general concerns"
    content: dict[str, Any] = {}
    for section in definition.sections:
        section_content: dict[str, Any] = {}
        for f in section.fields:
            if f.kind == "list":
                section_content[f.key] = [
                    f"Mock {f.label} item A ({diagnosis}).",
                    f"Mock {f.label} item B.",
                ]
            elif f.kind == "diagnoses":
                section_content[f.key] = [{"label": diagnosis, "code": None, "status": None}]
            else:
                section_content[f.key] = (
                    f"Mock {section.label} / {f.label} content for session ({diagnosis})."
                )
        content[section.key] = section_content
    return content


# --- Registry-driven prompt + schema composition ---

_NO_CLIENT_PRESENT = "(The client was not present in this recording.)"

_ADDENDUM_HEAD = (
    "Clinician addendum: dictated by the clinician after the session; the "
    "client was not present. These are the clinician's own statements. "
)
_ADDENDUM_PLACING = (
    "Where the addendum states {what}, write it in the matching field as a "
    "finding in the note's own voice: declarative, without quotation marks, "
    "and without saying who stated, dictated or noted it. Where a field "
    "records the client's own words, they are quoted and framed as the "
    "client's. "
)
_ADDENDUM_TAIL = (
    "The addendum is not session time and is not something the client said. "
    "An item covered by neither the session nor the addendum says so, worded for "
    'that item ("Not reported.", "Not assessed this visit."); never fill it in.'
)
_ADDENDUM_ITEMS = "a prescription monitoring check, consent, or a decision and its reasons"
_ADDENDUM_INSTRUCTIONS = (
    _ADDENDUM_HEAD
    + _ADDENDUM_PLACING.format(what=f"risk, mental status, {_ADDENDUM_ITEMS}")
    + _ADDENDUM_TAIL
)


def _addendum_block(addendum_lines: str, *, apart: bool = False) -> str:
    """The addendum and how to place it. ``apart``: risk and mental status are drafted
    by a call of their own, so this draft has no field to put them in."""
    instructions = (
        _ADDENDUM_HEAD + _ADDENDUM_PLACING.format(what=_ADDENDUM_ITEMS) + _ADDENDUM_TAIL
        if apart
        else _ADDENDUM_INSTRUCTIONS
    )
    return f"{instructions}\n\n{addendum_lines}"


# A redraft starts from the note the clinician already has. Regenerating it
# from the transcript alone rewrites every field and loses whatever the model
# happens not to repeat; a field-by-field merge can't tell a dictated line
# that adds to a field from one that corrects it. So the model gets the note
# and is told what may change.
_CURRENT_NOTE_INSTRUCTIONS = (
    "Current note: the clinician already has this note, below; this is a "
    "redraft of it, made because something changed since it was drafted. Two "
    "rules. 1. Keep every fact the note states, in its wording, unless the "
    "transcript, the addendum or the entered values now say otherwise; never "
    'drop one. 2. Every line under "' + DICTATED_HEADING + '" must be in the '
    "redraft: where the note does not already say it, add it to the field it "
    "belongs in, next to what that field already says, and change a statement "
    "only where such a line corrects it. A redraft identical to the note below "
    "is wrong whenever such a line is missing from it."
)


def _drafted_apart_block(
    definition: NoteTypeDefinition, apart: Sequence[SectionField], person: str
) -> str:
    """The sections of the note drafted by calls of their own, named for the main draft.

    With those sections gone from its fields, the main draft otherwise sees a
    note with nowhere for the history, the risk screen or the mental status to
    go, and writes them into a field it still has. Empty when nothing is
    drafted apart.
    """
    keys = {f.section for f in apart}
    labels = [s.label for s in definition.sections if s.key in keys]
    if not labels:
        return ""
    return (
        f"\n\nThe note's other sections ({', '.join(labels)}) are written separately from "
        f"the same visit, and what the visit said for them goes there. Taking the history "
        f"(asking how the {person} has been, about symptoms, sleep, side effects or how an "
        "earlier plan went, and hearing the answers) belongs there however long it ran."
    )


def _current_note_block(current_note: Mapping[str, Any]) -> str:
    note = json.dumps(current_note, indent=2, ensure_ascii=False)
    return f"{_CURRENT_NOTE_INSTRUCTIONS}\n\n{note}"


def _system_prompt(definition: NoteTypeDefinition, person: str) -> str:
    if definition.system_prompt is not None:
        return render_system_prompt(definition.system_prompt, person)
    if definition.key == SOAP_KEY:
        return SOAP_SYSTEM_PROMPT
    return _DEFAULT_GENERATION_PROMPT_SYSTEM


def _chart_block(
    definition: NoteTypeDefinition,
    chart: ChartContext | None,
    rendered: Sequence[RenderedField],
) -> str | None:
    """The chart as the draft's prompt carries it, ``None`` when it carries none.

    Allergies, medications and history go to the types that ask for them (the
    prescriber's notes, which must state them) and not to the built-in therapy
    formats, which have no place for them. Where code writes those fields, only
    what the model's own fields refer to is sent.
    """
    if chart is None or not definition.reads_chart:
        return None
    if rendered:
        return render_reference_block(chart, frozenset(r.source for r in rendered))
    return render_chart_block(chart, full_chart=definition.full_chart)


def _with_drafted(
    content: dict[str, Any], drafted: Sequence[Future[dict[str, dict[str, Any]]]]
) -> dict[str, Any]:
    """``content`` with the sections calls of their own drafted.

    Waits for those calls; a failure fails the draft, as the main call's does.
    """
    for call in drafted:
        for section_key, fields in call.result().items():
            content[section_key].update(fields)
    return content


def _with_written(
    content: dict[str, Any],
    definition: NoteTypeDefinition,
    chart: ChartContext | None,
    inputs: Mapping[str, str],
    statements: Future[Statements] | None,
) -> dict[str, Any]:
    """``content`` with each field code writes from the chart filled in.

    Waits for the extraction; its failure fails the draft, as the main call's does.
    """
    if statements is None:
        return content
    written = compose_all(definition, chart or ChartContext(), inputs, statements.result())
    for section_key, fields in written.items():
        content[section_key].update(fields)
    return content


EXTRACTION_FAILED_EVENT = "chart_field_extraction_failed"
"""Logged when the extraction call fails, apart from the main call's failures, so
its failure rate can be read on its own. Carries counts and classes only."""


def _extract_logged(
    complete: CompleteStructured,
    rendered: Sequence[RenderedField],
    chart: ChartContext,
    inputs: Mapping[str, str],
    transcript_content: str,
) -> Statements:
    """:func:`extract_statements`, with a failure logged under its own event and re-raised."""
    try:
        return extract_statements(complete, rendered, chart, inputs, transcript_content)
    except Exception as exc:
        cause = exc.__cause__ or exc.__context__
        logger.warning(
            "%s fields=%d error_class=%s cause_class=%s",
            EXTRACTION_FAILED_EVENT,
            len(rendered),
            type(exc).__name__,
            type(cause).__name__ if cause is not None else "",
            extra={
                "event": EXTRACTION_FAILED_EVENT,
                "field_count": len(rendered),
                "error_class": type(exc).__name__,
                "cause_class": type(cause).__name__ if cause is not None else None,
            },
        )
        raise


RISK_SECTION_FAILED_EVENT = "risk_section_failed"
"""Logged when the risk, mental status and measures call fails, apart from the main
call's failures. Carries counts and classes only, never transcript text."""

HPI_SECTION_FAILED_EVENT = "hpi_section_failed"
"""Logged when the history of present illness call fails, the same way."""

PSYCHOTHERAPY_SECTION_FAILED_EVENT = "psychotherapy_section_failed"
"""Logged when the psychotherapy call fails, the same way."""

CLINICAL_HISTORY_SECTION_FAILED_EVENT = "clinical_history_section_failed"
"""Logged when the clinical-history call fails, the same way."""

BACKGROUND_SECTION_FAILED_EVENT = "background_section_failed"
"""Logged when the background-history call fails, the same way."""


@dataclass(frozen=True)
class SectionDraft:
    """How a section call drafts: its schema's title, its drafting, its failure event."""

    schema_title: str
    draft: Callable[
        [CompleteStructured, Sequence[SectionField], str, str, str | None],
        dict[str, dict[str, Any]],
    ]
    failed_event: str


SECTION_DRAFTS: Mapping[str, SectionDraft] = {
    CLINICAL_HISTORY: SectionDraft(
        history_section_call.CLINICAL_HISTORY_SCHEMA_TITLE,
        functools.partial(
            history_section_call.draft_sections,
            title=history_section_call.CLINICAL_HISTORY_SCHEMA_TITLE,
        ),
        CLINICAL_HISTORY_SECTION_FAILED_EVENT,
    ),
    BACKGROUND: SectionDraft(
        history_section_call.BACKGROUND_SCHEMA_TITLE,
        functools.partial(
            history_section_call.draft_sections,
            title=history_section_call.BACKGROUND_SCHEMA_TITLE,
        ),
        BACKGROUND_SECTION_FAILED_EVENT,
    ),
    HPI: SectionDraft(
        hpi_section_call.SCHEMA_TITLE, hpi_section_call.draft_sections, HPI_SECTION_FAILED_EVENT
    ),
    RISK_MSE: SectionDraft(
        risk_section_call.SCHEMA_TITLE, risk_section_call.draft_sections, RISK_SECTION_FAILED_EVENT
    ),
    PSYCHOTHERAPY: SectionDraft(
        psychotherapy_section_call.SCHEMA_TITLE,
        psychotherapy_section_call.draft_sections,
        PSYCHOTHERAPY_SECTION_FAILED_EVENT,
    ),
}
"""Each call of :mod:`app.notes.section_calls` that drafts sections beside the main draft."""


def _with_psychotherapy(
    content: dict[str, Any], therapy: Future[_TherapyLane] | None, stated: Any
) -> tuple[dict[str, Any], Labelled | None]:
    """``content`` with the psychotherapy block, and the turn labels the lane made.

    Waits for the lane. Where its labels found no therapy, the block is drafted
    now only if the main draft returned a dictated psychotherapy time, and is
    otherwise left empty with no model asked. A failed call fails the draft.
    """
    if therapy is None:
        return content, None
    lane = therapy.result()
    block = lane.block
    if block is None:
        block = (
            lane.draft()
            if stated_time(stated)
            else psychotherapy_section_call.empty_block(lane.fields)
        )
    for section_key, fields in block.items():
        content[section_key].update(fields)
    return content, (lane.labels, lane.cue)


def _has_text(value: Any) -> bool:
    if isinstance(value, list):
        return any(_has_text(v) for v in value)
    return bool(str(value or "").strip())


def _has_content(value: Any) -> bool:
    """True if any string anywhere in ``value`` is non-blank (or it is a number)."""
    if isinstance(value, Mapping):
        return any(_has_content(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_content(v) for v in value)
    if isinstance(value, str):
        return bool(value.strip())
    return value is not None and not isinstance(value, bool)


def _refuse_empty(
    definition: NoteTypeDefinition, content: Mapping[str, Any], *, expect_content: bool
) -> None:
    """Fail a draft whose every field is empty.

    Every section present and every field empty would be saved as a finished
    note; raising :class:`EmptyNoteGenerationError` marks the session failed
    instead. With no client in the recording an empty draft is a fair answer.
    """
    asks_fields = any(section.fields for section in definition.sections)
    if expect_content and asks_fields and not _has_content(content):
        raise EmptyNoteGenerationError(
            f"Note generation failed: the model returned no content for {definition.key!r}"
        )


def _answer_shape(definition: NoteTypeDefinition, data: Mapping[str, Any]) -> str:
    """The type each asked-for section arrived as, and a count of keys not asked for."""
    expected = [section.key for section in definition.sections]
    arrived = ", ".join(
        f"{key}={type(data[key]).__name__ if key in data else 'missing'}" for key in expected
    )
    unexpected = sum(1 for key in data if key not in expected)
    return f"{arrived}; unexpected_keys={unexpected}"


def _entered_choices(definition: NoteTypeDefinition, inputs: Mapping[str, str]) -> str:
    """The choices the clinician entered (the visit code among them), as the
    psychotherapy call reads them: whether the visit was billed with therapy at all."""
    lines = [
        f"- {i.label}: {inputs[i.key]}"
        for i in definition.inputs
        if i.kind == "choice" and str(inputs.get(i.key) or "").strip()
    ]
    return "Values the clinician entered:\n" + "\n".join(lines) if lines else ""


def _section_call_logged(
    section_draft: SectionDraft,
    complete: CompleteStructured,
    fields: Sequence[SectionField],
    person: str,
    transcript_content: str,
    current_note: str | None,
) -> dict[str, dict[str, Any]]:
    """The call's drafting, with a failure logged under its own event and re-raised."""
    try:
        return section_draft.draft(complete, fields, person, transcript_content, current_note)
    except Exception as exc:
        cause = exc.__cause__ or exc.__context__
        event = section_draft.failed_event
        logger.warning(
            "%s fields=%d error_class=%s cause_class=%s",
            event,
            len(fields),
            type(exc).__name__,
            type(cause).__name__ if cause is not None else "",
            extra={
                "event": event,
                "field_count": len(fields),
                "error_class": type(exc).__name__,
                "cause_class": type(cause).__name__ if cause is not None else None,
            },
        )
        raise


_extraction_executor_holder: list[ThreadPoolExecutor] = []
_extraction_executor_lock = threading.Lock()


def _extraction_executor() -> ThreadPoolExecutor:
    """Threads the calls beside the draft run on (the extraction, the section calls),
    made once per process."""
    with _extraction_executor_lock:
        if not _extraction_executor_holder:
            _extraction_executor_holder.append(
                ThreadPoolExecutor(max_workers=16, thread_name_prefix="draft-side-call")
            )
        return _extraction_executor_holder[0]


def _only_fields(current_note: Mapping[str, Any], paths: set[tuple[str, str]]) -> dict[str, Any]:
    """The note a redraft starts from, ``paths`` (section, field) of it alone."""
    return {
        section: {k: v for k, v in fields.items() if (section, k) in paths}
        for section, fields in current_note.items()
        if isinstance(fields, Mapping) and any((section, k) in paths for k in fields)
    }


def _without_fields(
    current_note: Mapping[str, Any], dropped: set[tuple[str, str]]
) -> dict[str, Any]:
    """The note a redraft starts from, less the fields written or drafted apart from it."""
    return {
        section: (
            {k: v for k, v in fields.items() if (section, k) not in dropped}
            if isinstance(fields, Mapping)
            else fields
        )
        for section, fields in current_note.items()
    }


def _without_psychotherapy(definition: NoteTypeDefinition) -> NoteTypeDefinition:
    """The type minus its psychotherapy section: no client, no therapy time."""
    sections = tuple(s for s in definition.sections if s.key != PSYCHOTHERAPY_SECTION_KEY)
    return dataclasses.replace(definition, sections=sections)


def _build_registry_user_prompt(
    definition: NoteTypeDefinition,
    transcript: Transcript,
    session_date: datetime,
    chart_block: str | None,
) -> str:
    """Compose a prompt describing the registry shape and each field's ``ai_hint``.

    Used for any definition without an explicit ``prompt_builder``.
    """
    lines: list[str] = [
        f"Produce a {definition.label} note.",
        "",
        definition.description,
        "",
        _fields_block(definition),
    ]
    lines.extend(
        [
            "",
            f"Session date: {session_date.isoformat().split('T', 1)[0]}",
        ]
    )
    if chart_block:
        lines.extend(["", chart_block])
    lines.extend(["", "Transcript:", transcript.content])
    return "\n".join(lines)


def _fields_block(definition: NoteTypeDefinition) -> str:
    """The field enumeration every generated prompt carries."""
    lines = ["Fields:"]
    for section in definition.sections:
        lines.append(f"- Section '{section.key}' ({section.label}):")
        for f in section.fields:
            hint = f.ai_hint or f.label
            kind_label = {
                "text": "free-form string",
                "list": "list of short strings",
                "diagnoses": DIAGNOSES_KIND_LABEL,
                "structured": "nested object",
            }[f.kind]
            lines.append(f"    * {f.key} ({kind_label}) — {hint}")
    return "\n".join(lines)


def _build_registry_response_schema(definition: NoteTypeDefinition) -> dict[str, Any]:
    """JSON schema dict mirroring the registry shape."""
    sections: dict[str, Any] = {}
    for section in definition.sections:
        fields: dict[str, Any] = {}
        for f in section.fields:
            if f.kind == "list":
                fields[f.key] = {"type": "array", "items": {"type": "string"}}
            elif f.kind == "diagnoses":
                fields[f.key] = DIAGNOSES_SCHEMA
            elif f.kind == "structured":
                fields[f.key] = {"type": "object"}
            else:
                fields[f.key] = {"type": "string"}
        sections[section.key] = {"type": "object", "properties": fields}
    return {"type": "object", "properties": sections}


def _coerce_registry_response(
    definition: NoteTypeDefinition, response: dict[str, Any]
) -> dict[str, Any]:
    """Coerce the LLM response into the registry shape, filling missing fields."""
    content: dict[str, Any] = {}
    for section in definition.sections:
        raw_section = response.get(section.key, {}) or {}
        if not isinstance(raw_section, dict):
            raw_section = {}
        section_content: dict[str, Any] = {}
        for f in section.fields:
            raw_value = raw_section.get(f.key)
            if f.kind == "list":
                if isinstance(raw_value, list):
                    section_content[f.key] = [str(item).strip() for item in raw_value if item]
                else:
                    section_content[f.key] = []
            elif f.kind == "diagnoses":
                section_content[f.key] = coerce_diagnoses(raw_value)
            elif f.kind == "structured":
                section_content[f.key] = raw_value if isinstance(raw_value, dict) else {}
            else:
                section_content[f.key] = str(raw_value).strip() if raw_value else ""
        content[section.key] = section_content
    return content


__all__ = [
    "SOAP_KEY",
    "EmptyNoteGenerationError",
    "GeneratedNote",
    "MockNoteGenerationService",
    "NoteGenerationService",
    "RegistryNoteGenerationService",
]
