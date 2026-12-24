# medcheck_depression_sertraline_18min.txt: how it was made

A synthetic, fictional medication-management follow-up of about 19 minutes: major depressive disorder on sertraline, four weeks after a dose increase. Symptoms, side effects, adherence, a safety check and the decision to hold the dose. No psychotherapy and no dictated codes. Written from scratch by a model to check whether a drafted
psychiatric follow-up leaves its psychotherapy section empty when the visit
had no psychotherapy. Nothing in it comes from a real session.

- **Model:** `gemini-3.5-flash` on Vertex AI, location `global`, called with
  the `google-genai` Python SDK (2.34.0).
- **Settings:** `temperature=0.9`, `max_output_tokens=16000`,
  `thinking_budget=512`, a system instruction, one call per portion in sequence.
- **Date generated:** 2026-12-24 (UTC), 2026-12-23 evening Eastern.
- **Calls:** each `finish_reason=STOP`. Prompt / output / total tokens:
  402 / 1,955 / 5,567; 1,312 / 2,135 / 6,550.
- **Raw output:** 53 turns, timestamps 00:00:05 to 00:19:05.

The four transcripts `medcheck_depression_sertraline_18min`,
`medcheck_adhd_dose_change_18min`, `medcheck_bipolar_lithium_17min` and
`followup_with_psychotherapy_32min` came from one run of one script,
one case after another. `backend/evals/run_psychotherapy_presence.py` drafts
a note from them.

## Hand edits after generation

None. The session date in the header is made up.

Formatting, done by a script afterwards with no change to the words: each
`[HH:MM:SS] Name: text` line became a timestamp line, a `Name: text` line and
a blank line; the header (`Google Meet Transcript`, `Session Date`,
`Duration`) and the closing `[Session ends ...]` / `Total Duration` /
`Speakers` block were added to match the other transcripts in this folder.

## The prompt, exactly as run

The one script that wrote all four is in
[`followup_with_psychotherapy_32min.prompt.md`](followup_with_psychotherapy_32min.prompt.md);
this transcript is its `medcheck_depression_sertraline_18min` case, with the client name, age and portions given there.
