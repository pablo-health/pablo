# followup_psychotherapy_60min.txt: how it was made

A synthetic, fictional 60-minute individual psychotherapy follow-up: session
11 of cognitive behavioral therapy for panic disorder with agoraphobia, with
homework review, cognitive restructuring and an in-session interoceptive
exposure. Written from scratch by a model for measuring note drafting on a
long visit. Nothing in it comes from a real session.

- **Model:** `gemini-3.5-flash` on Vertex AI, location `global`, called with
  the `google-genai` Python SDK (2.34.0).
- **Settings:** `temperature=0.9`, `max_output_tokens=16000`,
  `thinking_budget=512`, a system instruction, four calls in sequence.
- **Date generated:** 2026-12-23.
- **Calls:** four, each `finish_reason=STOP`. Prompt / output / total
  tokens: 397 / 3,390 / 5,016; 1,303 / 3,808 / 6,126; 1,199 / 3,837 / 6,548;
  1,324 / 3,462 / 6,195.
- **Raw output:** 193 turns, 56,587 characters in one-line form.
- **Committed file:** 193 turns, 56,995 characters (`wc -m`), timestamps
  00:00:04 to 00:59:50.

An earlier run of the same script asked for "about 2600 words" per portion
and came out at 54,304 characters, under the 55,000 wanted, so it was thrown
away and the script was run once more with "about 2800 words". The committed
file is from that second run.

## The prompt, exactly as run

The script below is the one that wrote the raw transcript. The only change
here is the cloud project id, replaced with `<your-gcp-project>`. Each call
sends the system instruction `SYS` and a user prompt built from one entry of
`parts`, plus the last 12 lines written so far so the next portion continues
from them.

```python
import re, sys
from google import genai
from google.genai import types
MODEL = "gemini-3.5-flash"
c = genai.Client(vertexai=True, project="<your-gcp-project>", location="global")
SYS = ("You write fully synthetic, fictional transcripts of an individual psychotherapy follow-up session for software testing. "
       "No real people and no real places: every person and place is invented. Format strictly one turn per line: "
       "[HH:MM:SS] Dr. Fictional Finch: text  or  [HH:MM:SS] Pretend Pellworth: text. "
       "Dr. Fictional Finch is the therapist, a licensed psychologist. Pretend Pellworth is a fictional adult client, 41, "
       "whom the therapist calls 'Pretend'. Any other person mentioned gets an obviously fake name in the same style "
       "(for example Bogus Bellamy, Dr. Placeholder Pike); any place mentioned is fictional (for example Faketown, Mockford Library). "
       "Do not use gendered pronouns for the client. Natural spoken dialogue with fillers and interruptions, varied turn lengths, "
       "realistic pacing (timestamps advance about 10-45 seconds per turn and never go backwards). Output only transcript lines.")
parts = [
 ("00:00:04", "00:15:00", "This is session 11 of cognitive behavioral therapy for panic disorder with agoraphobia. Greeting, brief check-in on the week, "
  "review of the panic log (three panic attacks this week, down from six at intake; one was at a family wedding rehearsal at the Mockford Community Hall and the client left early), "
  "the Panic Disorder Severity Scale score today (11, down from 17 at intake), sleep (better, about 6.5 hours), caffeine cut to one cup, "
  "and medication taken as prescribed (sertraline 100 mg from a separate prescriber, Dr. Placeholder Pike, no side effects besides mild nausea in the first weeks). "
  "Setting the agenda for today together."),
 ("00:15:00", "00:30:00", "Homework review: the interoceptive exposures (spinning in a chair, breathing through a thin straw) done four of seven days, with ratings of fear going from 70 to 40 out of 100; "
  "the in vivo exposure of shopping alone at the Faketown grocery store on a busy Saturday, done twice; safety behaviours the client noticed (carrying a water bottle, standing near exits, phoning a spouse, Bogus Bellamy). "
  "Then a careful walk through the wedding rehearsal panic attack: triggers, body sensations, catastrophic thoughts ('I will faint and ruin everything'), what the client did, and what happened."),
 ("00:30:00", "00:45:00", "Cognitive restructuring of the wedding rehearsal thoughts using a thought record aloud (evidence for and against, probability estimate going from 80 percent to 15 percent, decatastrophizing). "
  "Then an in-session interoceptive exposure: the therapist guides 60 seconds of breathing through a straw, twice, rating fear and sensations each time and discussing what the client learned. "
  "Brief discussion of strain with the spouse over the client avoiding driving on the highway, and of work as a librarian at the fictional Mockford Library."),
 ("00:45:00", "01:00:00", "A routine safety check (no thoughts of suicide or self-harm, no substance misuse beyond two glasses of wine a week), "
  "updating the exposure hierarchy and choosing next week's steps (driving one exit on the highway with Bogus Bellamy in the car, then alone; attending the actual wedding and staying through the toasts without sitting by the door; dropping the water bottle), "
  "relapse-prevention themes since treatment is nearing its last few sessions, the client summarizing what they take away from today, homework written down together, "
  "and scheduling the next session in one week. The session closes at about [00:59:50]."),
]
out = []
for start, end, what in parts:
    prev = "\n".join(out[-12:])
    prompt = (f"Write the portion of the session from [{start}] to about [{end}]. Cover: {what} "
              f"Aim for about 2800 words in this portion, roughly 70-90 turns. "
              + (f"It continues directly from these last lines; the first new line must have a later timestamp than the last one shown:\n{prev}\n" if prev else ""))
    r = c.models.generate_content(model=MODEL, contents=prompt,
        config=types.GenerateContentConfig(system_instruction=SYS, max_output_tokens=16000, temperature=0.9,
                                           thinking_config=types.ThinkingConfig(thinking_budget=512)))
    u = r.usage_metadata
    print(start, r.candidates[0].finish_reason, u.prompt_token_count, u.candidates_token_count, u.total_token_count, file=sys.stderr, flush=True)
    lines = [l.strip() for l in (r.text or "").splitlines() if re.match(r"\[\d\d:\d\d:\d\d\] ", l.strip())]
    out += lines
open("/tmp/qok2/raw2.txt", "w").write("\n".join(out) + "\n")
print(len(out), sum(len(l) + 1 for l in out))
```

## Hand edits after generation

One. The model invented a spouse named `Sandy`, an ordinary-looking name, so
every `Sandy` (whole word) became `Ersatz`. The other names (`Dr. Fictional
Finch`, `Pretend Pellworth`, `Bogus Bellamy`, `Dr. Placeholder Pike`) and
places (`Faketown`, `Mockford Library`, `Mockford Community Hall`) came from
the prompt and were left as they are. The model made Bogus Bellamy a friend
rather than the spouse; that was left alone. The session date (September 12,
2024) is made up.

Formatting, done by a script afterwards with no change to the words: each
`[HH:MM:SS] Name: text` line became a timestamp line, a `Name: text` line and
a blank line; the header (`Google Meet Transcript`, `Session Date`,
`Duration`) and the closing `[Session ends ...]` / `Total Duration` /
`Speakers` block were added to match the other transcripts in this folder.
