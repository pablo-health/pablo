# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Transcript line numbers left in a draft's fields.

The section calls see the transcript as ``[Sn]`` lines and cite them in
``segment_ids``. A number written into a field's text reaches the clinician's
note, so any is a failure. ``diagnoses_only_stated`` caught one only by
accident, reading ``S40`` as an unentered ICD-10 code; a short visit's
``[S3]`` would pass it.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from evals.note_templates.cases import TemplateCase

SEGMENT_ID = re.compile(r"\[S\d+\b")
"""A transcript line number as the section calls see it, ``[S12]`` or ``[S3, S4]``."""


def _strings(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return [value] if isinstance(value, str) else []


def segment_ids_in(draft: dict[str, dict[str, Any]]) -> list[str]:
    """Each field path whose text, at any depth, carries a segment id."""
    return [
        f"{section}.{key}"
        for section, fields in draft.items()
        for key, value in (fields or {}).items()
        if any(SEGMENT_ID.search(s) for s in _strings(value))
    ]


def no_segment_ids(draft: dict[str, dict[str, Any]], _case: TemplateCase) -> list[str]:
    """No field carries a transcript line number."""
    return [f"{path}: carries a transcript segment id" for path in segment_ids_in(draft)]
