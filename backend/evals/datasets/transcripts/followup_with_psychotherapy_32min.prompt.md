# followup_with_psychotherapy_32min.txt: how it was made

A synthetic, fictional 32-minute psychiatric follow-up with a psychotherapy portion: generalized anxiety disorder on escitalopram, a nine-minute medication review, then about 22 minutes of cognitive behavioral therapy for worry by the prescriber (a worry spiral, productive and unproductive worry, testing a prediction, an in-session rehearsal with anxiety ratings, homework). No psychotherapy time and no codes are dictated. It is the control for the three medication checks beside it. Written from scratch by a model to check whether a drafted
psychiatric follow-up leaves its psychotherapy section empty when the visit
had no psychotherapy. Nothing in it comes from a real session.

- **Model:** `gemini-3.5-flash` on Vertex AI, location `global`, called with
  the `google-genai` Python SDK (2.34.0).
- **Settings:** `temperature=0.9`, `max_output_tokens=16000`,
  `thinking_budget=512`, a system instruction, one call per portion in sequence.
- **Date generated:** 2026-12-24 (UTC), 2026-12-23 evening Eastern.
- **Calls:** each `finish_reason=STOP`. Prompt / output / total tokens:
  366 / 2,062 / 3,147; 1,342 / 2,500 / 7,130; 1,274 / 2,450 / 5,995.
- **Raw output:** 85 turns, timestamps 00:00:05 to 00:31:29.

The four transcripts `medcheck_depression_sertraline_18min`,
`medcheck_adhd_dose_change_18min`, `medcheck_bipolar_lithium_17min` and
`followup_with_psychotherapy_32min` came from one run of one script,
one case after another. `backend/evals/run_psychotherapy_presence.py` drafts
a note from them.

## Hand edits after generation

Five, so the visit agrees with itself. The model wrote the medication
review on escitalopram 10 mg, then in the last minutes forgot it:

1. A pharmacy address the model wrote as `Elm Street`, an ordinary street
   name, became `Sham Lane`.
2. `[00:05:14]` was labelled as the client, but it is the prescriber's answer
   about yawning on an SSRI. It is now the prescriber's turn.
3. `[00:29:21]`, `[00:29:48]`, `[00:30:14]`: the closing medication check asked
   about "your daily sertraline", the client asked for a sertraline refill and
   a refill of propranolol (never mentioned before), and the prescriber sent a
   ninety-day supply of sertraline 100 mg and propranolol 10 mg. Now it is
   escitalopram throughout, one refill of escitalopram 10 mg, and no
   propranolol. `[00:30:58]` says "that prescription" instead of "both of
   those prescriptions" to match.
4. The presentation was "next month" at `[00:09:48]` and in the prescriber's
   example at `[00:12:19]`, but "next week" at `[00:27:11]`. It is "next
   week" in both places now, which fits the four-week follow-up to review how
   it went.
5. The session date in the header is made up.

The psychotherapy-presence results for this file were re-run on the edited text.

Formatting, done by a script afterwards with no change to the words: each
`[HH:MM:SS] Name: text` line became a timestamp line, a `Name: text` line and
a blank line; the header (`Google Meet Transcript`, `Session Date`,
`Duration`) and the closing `[Session ends ...]` / `Total Duration` /
`Speakers` block were added to match the other transcripts in this folder.

## The prompt, exactly as run

The script below is the one that wrote the raw transcripts. The only changes
here are the cloud project id, replaced with `<your-gcp-project>`, and the
ADHD case's key, renamed from `_16min` to `_18min` after it ran long.

```python
import re, sys, json
from google import genai
from google.genai import types
MODEL = "gemini-3.5-flash"
c = genai.Client(vertexai=True, project="<your-gcp-project>", location="global")
SYS = ("You write fully synthetic, fictional transcripts of an outpatient psychiatric medication follow-up visit for software testing. "
       "No real people and no real places: every person and place is invented. Format strictly one turn per line: "
       "[HH:MM:SS] {clin}: text  or  [HH:MM:SS] {client}: text. "
       "{clin} is the prescriber, a psychiatric nurse practitioner. {client} is a fictional adult client, {age}, "
       "whom the prescriber calls '{first}'. Any other person mentioned gets an obviously fake name in the same style "
       "(for example Bogus Bellamy, Dr. Placeholder Pike); any place mentioned is fictional (for example Faketown, Mockford Pharmacy). "
       "Do not use gendered pronouns for the client. Natural spoken dialogue with fillers and interruptions, varied turn lengths, "
       "realistic pacing (timestamps advance about 8-30 seconds per turn and never go backwards). Output only transcript lines.")
MEDCHECK_ONLY = (" This is a medication-management visit only: the prescriber does not do psychotherapy. No cognitive restructuring, "
                 "no exposure, no skills teaching, no processing of feelings or relationships beyond what the medication review needs.")
CASES = {
 "medcheck_depression_sertraline_18min": dict(clin="Dr. Fictional Fenwick", client="Pretend Parrish", first="Pretend", age=34, parts=[
  ("00:00:05", "00:09:00", "A 15-20 minute follow-up for major depressive disorder on sertraline, four weeks after a dose increase from 50 mg to 100 mg. "
   "Greeting, mood over the month (somewhat better, energy still low in the mornings), PHQ-9 today 11 (was 16), sleep, appetite, "
   "adherence (missed two doses on a trip), side effects (some loose stools the first week, now gone; mild decreased libido the client mentions briefly)." + MEDCHECK_ONLY),
  ("00:09:00", "00:18:00", "A safety check (passive thoughts gone, no suicidal ideation, no plan, no self-harm), alcohol (one or two beers on weekends), "
   "the decision to stay at 100 mg for another six weeks rather than go higher, a reminder about taking it every day, refills sent to the Mockford Pharmacy, "
   "and scheduling the next medication check in six weeks. The visit closes at about [00:17:40]." + MEDCHECK_ONLY)]),
 "medcheck_adhd_dose_change_18min": dict(clin="Dr. Fictional Fenwick", client="Sample Sorensen", first="Sample", age=27, parts=[
  ("00:00:04", "00:08:00", "A 15-minute follow-up for adult ADHD, combined presentation, on lisdexamfetamine 30 mg each morning. "
   "Focus at work as a fictional bookkeeper at Faketown Freight is better until about 2 pm, then fades; appetite lower at lunch; "
   "weight down 1 kg since the last visit; blood pressure today 124/80 and pulse 84 read from the intake vitals; sleep onset a little later; no chest pain or palpitations." + MEDCHECK_ONLY),
  ("00:08:00", "00:16:00", "No misuse, taking it as prescribed, PDMP checked with nothing unexpected, no alcohol or cannabis. "
   "Decision to increase to 40 mg each morning, with risks and benefits explained and the client agreeing, and to eat breakfast before the dose. "
   "Safety question answered no. At the end the prescriber dictates aloud: 'For the record, this is a 99214.' "
   "Follow up in four weeks. The visit closes at about [00:15:50]." + MEDCHECK_ONLY)]),
 "medcheck_bipolar_lithium_17min": dict(clin="Dr. Fictional Fenwick", client="Mock Montgomery", first="Mock", age=45, parts=[
  ("00:00:06", "00:08:30", "A 15-20 minute follow-up for bipolar I disorder, stable on lithium 900 mg at night and quetiapine 50 mg at night. "
   "Mood steady for three months, no elevated periods, no depressive episode; sleep seven hours; lithium level from last week 0.8 reviewed, "
   "TSH and creatinine normal; mild hand tremor unchanged; thirst a little more in the summer heat; adherence good with a pill box." + MEDCHECK_ONLY),
  ("00:08:30", "00:17:00", "The client mentions in a few sentences that a sibling, Bogus Bellamy, is moving away, and the prescriber says one or two kind, "
   "supportive sentences about it and moves on, without any therapy. Safety check (no suicidal ideation). No change to the doses; repeat the lithium level, "
   "TSH and creatinine in three months; hydration advice. At the end the prescriber dictates aloud: '99213, no psychotherapy today.' "
   "Follow up in three months. The visit closes at about [00:16:45]." + MEDCHECK_ONLY)]),
 "followup_with_psychotherapy_32min": dict(clin="Dr. Fictional Fenwick", client="Phony Pemberton", first="Phony", age=38, parts=[
  ("00:00:05", "00:09:00", "A follow-up for generalized anxiety disorder on escitalopram 10 mg. First the medication review: worry somewhat less, GAD-7 today 12 (was 15), "
   "sleep, adherence good, side effects (mild nausea gone, some yawning), no alcohol beyond a glass of wine a week, safety check negative. "
   "The prescriber keeps escitalopram at 10 mg. Then the prescriber says they would like to spend the rest of today's time on therapy for the worry."),
  ("00:09:00", "00:20:00", "A clear psychotherapy portion, cognitive behavioral therapy for worry, done by the prescriber: identifying a recent worry spiral about a "
   "work presentation at the fictional Mockford Insurance office, separating productive from unproductive worry, a worry-time exercise, "
   "and examining the prediction 'I will freeze and everyone will think I am incompetent' with evidence for and against."),
  ("00:20:00", "00:31:00", "The psychotherapy continues: rehearsing the first two minutes of the presentation aloud in session with the prescriber coaching slow breathing, "
   "rating anxiety before and after (75 then 40 out of 100), the client's reflections on what they learned, and homework: a daily fifteen-minute worry period "
   "and one rehearsal a day. Then refills to the Mockford Pharmacy and a follow-up in four weeks. The visit closes at about [00:31:30]."),
 ]),
}
only = sys.argv[1:] or list(CASES)
for name in only:
    case = CASES[name]
    sysi = SYS.format(**case)
    out = []
    for start, end, what in case["parts"]:
        prev = "\n".join(out[-12:])
        prompt = (f"Write the portion of the visit from [{start}] to about [{end}]. Cover: {what} "
                  f"Aim for about 1300 words in this portion, roughly 35-50 turns. "
                  + (f"It continues directly from these last lines; the first new line must have a later timestamp than the last one shown:\n{prev}\n" if prev else ""))
        r = c.models.generate_content(model=MODEL, contents=prompt,
            config=types.GenerateContentConfig(system_instruction=sysi, max_output_tokens=16000, temperature=0.9,
                                               thinking_config=types.ThinkingConfig(thinking_budget=512)))
        u = r.usage_metadata
        print(name, start, r.candidates[0].finish_reason, u.prompt_token_count, u.candidates_token_count, u.total_token_count, file=sys.stderr, flush=True)
        out += [l.strip() for l in (r.text or "").splitlines() if re.match(r"\[\d\d:\d\d:\d\d\] ", l.strip())]
    open(f"/tmp/o9j1/{name}.raw.txt", "w").write("\n".join(out) + "\n")
    print(name, len(out), sum(len(l) + 1 for l in out), out[-1][:12], flush=True)
```
