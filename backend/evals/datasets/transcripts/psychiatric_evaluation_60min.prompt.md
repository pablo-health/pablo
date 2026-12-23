# psychiatric_evaluation_60min.txt: how it was made

A synthetic, fictional 63-minute psychiatric new-client evaluation with a
psychotherapy portion inside it. Written from scratch by a model for
measuring note drafting on a long visit. Nothing in it comes from a real
session.

**The dictated psychotherapy time does not match the turns.** The therapy
turns run from `[00:45:00]` ("I'd like to offer some supportive therapy and
psychoeducation") to `[00:57:24]` ("Let's transition now to discussing our
formal clinical assessment"); the next turn starts at `[00:57:42]`. Counted
the way `backend/app/notes/visit_times.py` counts (each turn runs to the next
turn's start), that is about 12 minutes 42 seconds. At `[01:01:57]` the
clinician dictates "Psychotherapy time 16 minutes, 90833 with 99205". Under
16 minutes carries no psychotherapy add-on, so the turns do not support the
90833 the clinician dictates. This is kept as it is, as a case where the
dictated time and the turn-counted time disagree. A reference note written
from this transcript must not take 16 minutes and 90833 as ground truth. The
mismatch comes from the prompt itself (see the last section), so a
regeneration with the same prompt is expected to repeat it.

**The client's job is stated two ways.** At `[00:02:18]` the client says
they work as a systems analyst at a software firm. At `[00:31:11]` they say
they are a logistics analyst at a regional shipping and supply chain company,
and the clinician repeats "A logistics analyst" at `[00:31:34]`. Both are
kept. A faithful note has to deal with the contradiction rather than pick one
silently.

- **Model:** `gemini-3.5-flash` on Vertex AI, location `global`, called with
  the `google-genai` Python SDK (2.34.0).
- **Settings:** `temperature=0.9`, `max_output_tokens=16000`,
  `thinking_budget=512`, a system instruction, four calls in sequence.
- **Date generated:** 2026-12-23.
- **Calls:** four, each `finish_reason=STOP`. Prompt / output / total
  tokens: 222 / 3,545 / 4,640; 934 / 3,411 / 5,213; 1,002 / 3,186 / 5,541;
  1,196 / 4,312 / 6,434.
- **Raw output:** 216 turns, 57,428 characters in one-line form.
- **Committed file:** 216 turns, 59,519 characters (`wc -m`), timestamps
  00:00:05 to 01:02:46.

## The prompt, exactly as run

The script below is the one that wrote the raw transcript, kept as it was
run. The only change here is the cloud project id, replaced with
`<your-gcp-project>`. Each call sends the system instruction `SYS` and a user
prompt built from one entry of `parts`, plus the last 12 lines written so far
so the next portion continues from them.

```python
import os, sys, json
from google import genai
from google.genai import types
c = genai.Client(vertexai=True, project="<your-gcp-project>", location="global")
SYS = ("You write fully synthetic, fictional transcripts of a psychiatric new-client evaluation for software testing. "
       "No real people. Format strictly one turn per line: [HH:MM:SS] Therapist: text  or  [HH:MM:SS] Client: text. "
       "The prescriber (labelled Therapist) is Dr. Avery Lindqvist; the client is a fictional adult named Jordan Vale, 34. "
       "Natural spoken dialogue, varied turn lengths, realistic pacing (timestamps advance about 10-40 seconds per turn). Output only transcript lines.")
parts = [
 ("00:00:05","00:15:00","Opening, consent to AI note-taking verbally given, chief complaint (low mood, poor sleep, worry for ~8 months), detailed HPI across depression, anxiety, sleep, appetite, concentration, energy, a psychiatric review of systems including mania screen and psychosis screen (negative)."),
 ("00:15:00","00:30:00","Past psychiatric history (one prior SSRI trial sertraline 50mg in 2021 stopped for GI upset, outpatient therapy in college, no hospitalizations, no suicide attempts), substance use (2-3 drinks on weekends, occasional cannabis, no nicotine), trauma history (car accident at 19, some avoidance), family psychiatric history (mother with depression, uncle with alcohol use disorder)."),
 ("00:30:00","00:45:00","Social history (works as a logistics analyst, lives with partner, supportive friends, financial stress), medical history (hypothyroidism on levothyroxine 75 mcg, seasonal allergies), current medications and allergies (penicillin rash), other providers (PCP Dr. Marsh, a former therapist), detailed suicide and violence risk assessment (passive thoughts two months ago, none now, no plan, no intent, no access to firearms, protective factors), PHQ-9 of 16 and GAD-7 of 13 reviewed, and the clinician observing mental status aloud."),
 ("00:45:00","00:60:00","About fifteen minutes of supportive psychotherapy and psychoeducation on sleep and worry (the clinician notes therapy started at 00:46 and ended at 00:58), then assessment discussed aloud (major depressive disorder, single episode, moderate, F32.1; generalized anxiety disorder F41.1), plan: start escitalopram 10 mg daily, check TSH, sleep hygiene, referral to therapy, safety plan and 988, follow-up in four weeks; the clinician dictates at the end: 'psychotherapy time 16 minutes, 90833 with 99205'. Close at about 00:60:00."),
]
out = []
for start, end, what in parts:
    prev = "\n".join(out[-12:])
    prompt = (f"Write the portion of the visit from [{start}] to about [{end}]. Cover: {what} "
              f"Aim for about 3000 words in this portion, roughly 80-100 turns. "
              + (f"It continues directly from these last lines:\n{prev}\n" if prev else ""))
    r = c.models.generate_content(model="gemini-3.5-flash", contents=prompt,
        config=types.GenerateContentConfig(system_instruction=SYS, max_output_tokens=16000, temperature=0.9, thinking_config=types.ThinkingConfig(thinking_budget=512)))
    u = r.usage_metadata
    print(start, r.candidates[0].finish_reason, u.prompt_token_count, u.candidates_token_count, u.total_token_count, file=sys.stderr)
    lines = [l.strip() for l in (r.text or "").splitlines() if l.strip().startswith("[")]
    out += lines
open("transcript_60min.txt","w").write("\n".join(out)+"\n")
print(len(out), sum(len(l)+1 for l in out))
```

## Hand edits after generation

The model used the names given in the system instruction and invented a few
more. All were replaced with clearly fake ones, by whole-word substitution,
applied in this order:

| In the raw output | In the committed file |
|---|---|
| `Therapist` (speaker label) | `Dr. Fabled Fernsby` |
| `Client` (speaker label) | `Faux Farraday` |
| `Dr. Avery Lindqvist`, then `Dr. Lindqvist` | `Dr. Fabled Fernsby`, `Dr. Fernsby` |
| `Jordan` | `Faux` |
| `Taylor` (partner) | `Sham` |
| `Dr. Amanda Marsh`, then `Dr. Marsh` (primary care) | `Dr. Spurious Spratt`, `Dr. Spratt` |
| `Westside Family Medicine` | `Faketown Family Medicine` |
| `Sarah Jenkins` (former therapist) | `Fictive Fenn` |

The dog, `Rusty`, was left as it is. No other words were changed. The session
date (August 7, 2024) is made up.

Formatting, done by a script afterwards with no change to the words: each
`[HH:MM:SS] Name: text` line became a timestamp line, a `Name: text` line and
a blank line; the header (`Google Meet Transcript`, `Session Date`,
`Duration`) and the closing `[Session ends ...]` / `Total Duration` /
`Speakers` block were added to match the other transcripts in this folder.

The raw output departs from the prompt, or the prompt from itself, in three
places. All were left alone:

- **Psychotherapy time.** The prompt contradicts itself: it says therapy
  "started at 00:46 and ended at 00:58" (12 minutes), and also asks the
  clinician to dictate "psychotherapy time 16 minutes, 90833". The output's
  therapy turns run about 12 minutes 42 seconds (`[00:45:00]` to
  `[00:57:42]`), and the clinician dictates 16 minutes and 90833. See the
  note at the top.
- **The client's job.** The prompt said logistics analyst. At `[00:02:18]`
  the client says systems analyst at a software firm; at `[00:31:11]`,
  logistics analyst at a shipping and supply chain company. The transcript
  has both.
- **Length.** The visit runs to 01:02:46, not 00:60:00.
