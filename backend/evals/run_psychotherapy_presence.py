# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.
"""Does a drafted psychiatric follow-up have a psychotherapy portion?

Drafts the ``psychiatric_follow_up`` template from each synthetic transcript
named on the command line, through the real ``RegistryNoteGenerationService``
on one model with no fallback, and prints ``has_psychotherapy`` and every
field of the psychotherapy section per run. A pure medication check should
leave the section empty; a visit with a psychotherapy portion should not.

Usage (real spend; synthetic transcripts only)::

    GOOGLE_CLOUD_PROJECT=<project> poetry run python -m \\
        backend.evals.run_psychotherapy_presence --model google:gemini-4-argon \\
        --runs 2 medcheck_depression_sertraline_18min followup_with_psychotherapy_32min
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

TRANSCRIPTS = Path(__file__).parent / "datasets" / "transcripts"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("names", nargs="+", help="transcript file names, without .txt")
    parser.add_argument("--model", required=True)
    parser.add_argument("--runs", type=int, default=2)
    args = parser.parse_args(argv)
    os.environ["AI_MODELS"] = json.dumps({"note_generation": args.model})
    os.environ["AI_FALLBACKS"] = "{}"  # every call on the note model, no fallback

    from backend.app.models.patient import Patient  # noqa: PLC0415
    from backend.app.models.transcript import Transcript  # noqa: PLC0415
    from backend.app.notes.mdm_review import has_psychotherapy  # noqa: PLC0415
    from backend.app.notes.spec_templates import spec_template  # noqa: PLC0415
    from backend.app.notes.visit_times import PSYCHOTHERAPY_SECTION_KEY  # noqa: PLC0415
    from backend.app.services.note_generation_service import (  # noqa: PLC0415
        RegistryNoteGenerationService,
    )
    from backend.app.services.structured_llm_gateway import (  # noqa: PLC0415
        resolve_structured_llm_gateway,
    )

    template = spec_template("psychiatric_follow_up")
    assert template is not None
    definition = template.definition()
    now = datetime(2026, 12, 23, 15, tzinfo=UTC)
    patient = Patient(id="eval", first_name="", last_name="", created_at=now, updated_at=now)
    service = RegistryNoteGenerationService(
        llm_gateway=resolve_structured_llm_gateway(args.model), model=args.model
    )
    for name in args.names:
        text = (TRANSCRIPTS / f"{name}.txt").read_text(encoding="utf-8")
        for run in range(1, args.runs + 1):
            note = service.generate_note(
                definition.key,
                Transcript(format="google_meet", content=text),
                patient,
                now,
                definition=definition,
            )
            row = {
                "transcript": name,
                "run": run,
                "has_psychotherapy": has_psychotherapy(note.content),
                "psychotherapy": note.content.get(PSYCHOTHERAPY_SECTION_KEY),
                "proposal": note.psychotherapy_proposal,
                "visit_details": (note.content.get("encounter") or {}).get("visit_details"),
            }
            print(json.dumps(row), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
