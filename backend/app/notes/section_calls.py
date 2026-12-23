# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which sections of a note are drafted by a call of their own, apart from the main draft.

A section is routed by its key. The prescriber notes' risk assessment, mental
status exam and measures (``risk``, ``mse``, ``measures``, the same keys in the
follow-up and the evaluation) are drafted together by one small call
(:mod:`app.services.risk_section_call`), so the rules about whose words are
quoted live in that call alone. The history of present illness is drafted by
another (:mod:`app.services.hpi_section_call`): the follow-up's ``subjective``
section (chief complaint, the symptom domains, course, stressors, functioning,
adherence and side effects) and the evaluation's ``chief_complaint``, ``hpi``
and ``psychiatric_ros``. Related initial-evaluation history is divided between
clinical history (substance use, psychiatric history and trauma) and background
(social, medical and family history and outside providers); medications remain
in the chart-aware main draft; both
use :mod:`app.services.history_section_call`. The psychotherapy block
(``psychotherapy``, in both) is drafted by another call
(:mod:`app.services.psychotherapy_section_call`), all but its time, which code
writes from what the clinician dictated or the labelled turns. Every field of
a routed section goes with it, a field a practice added to a based type included;
the main draft's schema and prompt no longer carry them.

Only a type written as a spec is routed (the prescriber templates, a type based
on one, a practice's own): the formats written in code keep one call.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from .registry import NoteFieldDef, NoteTypeDefinition

RISK_MSE = "risk_mse"
"""The call drafting risk, mental status and measures."""

HPI = "hpi"
"""The call drafting the history of present illness, domain by domain."""

PSYCHOTHERAPY = "psychotherapy"
"""The call drafting the psychotherapy block, when the visit had therapy."""

CLINICAL_HISTORY = "clinical_history"
"""The call drafting substance use, psychiatric history and trauma history."""

BACKGROUND = "background"
"""The call drafting social, medical and family context and care relationships."""

SECTION_CALLS: Mapping[str, str] = {
    "risk": RISK_MSE,
    "mse": RISK_MSE,
    "measures": RISK_MSE,
    "subjective": HPI,
    "chief_complaint": HPI,
    "hpi": HPI,
    "psychiatric_ros": HPI,
    "psychotherapy": PSYCHOTHERAPY,
    "substance_use": CLINICAL_HISTORY,
    "psychiatric_history": CLINICAL_HISTORY,
    "trauma_history": CLINICAL_HISTORY,
    "social_history": BACKGROUND,
    "medical_history": BACKGROUND,
    "family_history": BACKGROUND,
    "other_providers": BACKGROUND,
}
"""Section key to the call that drafts it."""

CHART_CALLS = frozenset({CLINICAL_HISTORY, BACKGROUND})
"""Calls drafting history a type may print from the chart: a field whose
instructions say it comes from the chart is matched to the chart history by
key, so these calls are handed the chart the main draft is."""

QUOTING_SECTIONS = frozenset({"risk"})
"""Sections whose text fields carry the client's own words, each citing the lines it is from."""

QUOTING_FIELDS: Mapping[str, frozenset[str]] = {
    HPI: frozenset({"chief_complaint"}),
    PSYCHOTHERAPY: frozenset({"response"}),
}
"""Fields, by call and then by key in any section it drafts, whose text carries the
client's own words the same way."""

CODE_WRITTEN: frozenset[tuple[str, str]] = frozenset({("psychotherapy", "psychotherapy_time")})
"""Fields of a routed section that no model call writes: the psychotherapy time is
code's, from what the clinician dictated or the labelled turns."""

_ROUTED_KINDS = frozenset({"text", "list"})
"""Field kinds a section call drafts; any other kind stays with the main draft."""

MODEL_KEY_PREFIX = "note_generation"
"""A call's model key is this, a dot and the call's name: ``note_generation.risk_mse``
names its model in ``AI_MODELS``, and the note model drafts it when unnamed."""


def model_key(call: str) -> str:
    return f"{MODEL_KEY_PREFIX}.{call}"


TRANSCRIPT_HEADING = "Transcript (each line numbered [Sn]):"

SEGMENT_IDS_RULE = (
    "The [Sn] numbers only identify lines: give one only where segment_ids asks for it, "
    "and never write one in a field's text."
)
"""Said once after the transcript, in the bytes every section call shares: the
calls send no system instruction there, so the rule cannot live in one."""


def transcript_first(indexed_transcript: str) -> str:
    """The visit's transcript as every section call's prompt opens with it.

    The same bytes start each call's prompt and the call's own instructions
    follow, so the calls of one draft share a prefix the provider can cache
    once and bill at its cached rate after (:mod:`app.services.llm_prefix_cache`).
    """
    return f"{TRANSCRIPT_HEADING}\n{indexed_transcript}\n\n{SEGMENT_IDS_RULE}\n\n"


def section_prompt(
    instructions: str,
    person: str,
    fields: Sequence[SectionField],
    indexed_transcript: str,
    current_note: str | None,
) -> str:
    """A section call's prompt: the transcript, then the call's instructions and fields.

    ``instructions`` places the chart's word for the person as ``{term}``. A
    field whose quotations are given apart is marked so; a redraft's current
    note follows the fields.
    """
    lines = [instructions.format(term=person), "", "Fields:"]
    for f in fields:
        shape = "; text and quotes" if f.quotes else ""
        lines.append(f"- {f.path} ({f.field.label}{shape}): {f.field.ai_hint or f.field.label}")
    if current_note:
        lines.extend(["", current_note])
    return transcript_first(indexed_transcript) + "\n".join(lines)


@dataclass(frozen=True)
class SectionField:
    section: str
    field: NoteFieldDef
    quotes: bool
    """Whether the reply gives this field's quotations of the client apart from its text."""

    @property
    def path(self) -> str:
        return f"{self.section}.{self.field.key}"


def section_call_fields(definition: NoteTypeDefinition, call: str) -> list[SectionField]:
    """The fields ``call`` drafts for ``definition``, in note order.

    None for a type written in code, which has no spec.
    """
    if definition.source_spec is None:
        return []
    return [
        SectionField(
            section.key,
            f,
            quotes=(
                section.key in QUOTING_SECTIONS or f.key in QUOTING_FIELDS.get(call, frozenset())
            )
            and f.kind == "text",
        )
        for section in definition.sections
        if SECTION_CALLS.get(section.key) == call
        for f in section.fields
        if f.source is None and f.kind in _ROUTED_KINDS and (section.key, f.key) not in CODE_WRITTEN
    ]


def code_written_fields(definition: NoteTypeDefinition) -> list[SectionField]:
    """The fields of ``definition``'s routed sections that code writes, which the main
    draft does not carry either; none for a type written in code."""
    if definition.source_spec is None:
        return []
    return [
        SectionField(section.key, f, quotes=False)
        for section in definition.sections
        if section.key in SECTION_CALLS
        for f in section.fields
        if (section.key, f.key) in CODE_WRITTEN
    ]


def without_fields(
    definition: NoteTypeDefinition, fields: Collection[SectionField]
) -> NoteTypeDefinition:
    """The definition less ``fields``, and less a section with nothing left in it."""
    dropped = {(f.section, f.field.key) for f in fields}
    sections = []
    for section in definition.sections:
        kept = tuple(f for f in section.fields if (section.key, f.key) not in dropped)
        if kept:
            sections.append(replace(section, fields=kept))
    return replace(definition, sections=tuple(sections))
