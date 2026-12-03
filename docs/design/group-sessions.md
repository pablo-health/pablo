# Group sessions: design notes

Written 2026-12-02. The design canvas has 13 artboards in 8 flow rows; all names and numbers on it are invented. Code read at `main` `26c94e26`.

## The first version

The design below was approved on 2026-12-02, with these decisions for the first version:

- **No recording.** One microphone in a room cannot reliably tell eight people apart, so notes drafted from it would be weak and risky. The leader gives a shared summary (topics, exercises) and a line or two per member after the session, typed or dictated. Recording comes later: video groups first, in-person rooms last. The recording parts of this document (the session's recording, the speaker question, `group_session_speakers`, recording consent) describe that later step and are not built now.
- **Turning the leader's lines into note text is a step a deployment can configure.** Without one, the leader's lines are the note. Either way the privacy rules below hold: each member's note is built only from that member's lines, the shared summary and the leader's own input, and the name check guards every save and sign.
- **No desktop app change.**
- **Today shows one row per group session**, beside the calendar block.

## The design in one paragraph

A **group** is set up once (name, kind, leaders, weekly time, place, size, fee, members). Each week it shows as **one block** on the calendar and one row on Today. The leader opens it, (later) starts one recording for the room, and marks attendance with one tap per member. Afterwards Pablo drafts **one shared summary that names no one** and **one short note per member who came**, each written only about that member. The leader reads them on a single screen and signs them together. Then one screen shows who is charged what, including the practice's missed-session rule, before any card is touched. Each member's chart and portal show only that member's part.

## Click count: run a weekly group and sign the notes

| # | Click | Screen |
|---|---|---|
| 1 | **Start session** on the group's row | Dashboard, Today (or the calendar block) |
| 2 | **Start session** (starts the one recording) | Session |
| 3 | **Everyone is here** (marks every unmarked member present) | Session |
| +1 each | Tap Late / Absent / Excused for the exceptions | Session |
| 4 | **End session** | Session |
| 5 | **Review notes** | Session, once drafts exist |
| 6 | **Sign and lock 6 notes** | Review and sign |

**6 clicks for a full-attendance week, plus one per exception.** Charging adds 2: Review charges, then Charge. A member who said "I can't make it" in the portal arrives already marked Excused, so that exception costs the leader nothing.

For comparison, today the only route is one appointment per member, each started, reviewed, signed and charged alone: roughly 6 clicks times 8 members. It also cannot actually be booked, because the appointments table refuses two live appointments for one clinician at the same time (`ex_appointments_user_time_active`, `backend/app/db/models.py:2517`).

## Decisions, and why

1. **"Groups" is its own item in the side menu, after Clients.** A practice that runs on groups needs the roster one click away, and the group is not a client or an appointment. For a practice with no groups the item can stay hidden until the first one exists (open question 1).
2. **One page to set up a group, seven fields, five with defaults.** Only the name and the time have to be chosen. Members are added from the client list with one tap each. When the group is full, the same button reads "Add to waitlist"; raising the size or removing a member moves the first waiting person up. No separate waitlist screen.
3. **Kind (therapy / education / skills) decides the note shape, and says so in one line under the buttons.** Therapy and skills: a shared summary plus a short note per member. Education: the shared summary plus an attendance line, with a personal note only when the leader wants one. That keeps a 30-person class from producing 30 notes to read.
4. **The roster shows the last 8 sessions as shapes plus a short label** ("8 in a row", "Missed the last 2"). In addiction care the member who goes quiet is the one to call, and this shows it without a report. Shapes differ as well as colors (filled, ringed, hollow, dash).
5. **One calendar block per group session**, same status colors as any appointment, with a group icon and "8 of 8 members" on the block. The peek card keeps the calendar's existing pattern and adds Start session and Open group.
6. **Attendance is four pills per member, always visible, one tap.** No dropdowns, no dialog. "Everyone is here" fills in whoever is unmarked and never overwrites a mark already made. If the leader ends the session with someone unmarked, the screen asks for those marks, because who came decides whose notes are drafted.
7. **One primary button per screen, and it changes with the state:** Start session, then End session, then Review notes.
8. **Review and sign is one screen, read top to bottom.** The shared summary is read once. Each member's own part is three short labelled lines (Took part, Response, Plan) shown in full, so signing six notes at once is a real review, not a rubber stamp. The count on the button is the number that will be signed. A note is held back by unticking it.
9. **Anything Pablo is unsure of stays out of the batch until the leader answers.** The example on the canvas: "Pablo wasn't sure who said this", answered with one tap. This is how a room recording goes wrong (who said what), so the question is asked rather than guessed.
10. **Absent and excused members get an absence entry, not a note.** It is one fixed sentence built from the attendance mark. It is filed when the notes are signed.
11. **Privacy is built into where text can go, and shown rather than explained.** The shared summary carries a checked "No member is named" chip. Each note row says whose chart it goes to. If the leader types another member's name into a note, the name is highlighted with two choices: replace it with "a group member", or say it is a different person with that name. The chart and the portal simply have no roster on them.
12. **Money gets one review screen.** Each row says exactly what will happen: which card and how much, or a package credit and how many remain. The practice's missed-session rule is quoted in the practice's terms, the fee is ticked by default and one tap waives it. The button carries the count and the total. A declined card is stated plainly with the next step beside it; the result line reports what was collected, not what was attempted.
13. **The member's chart gets one small Groups card** (which group, since when, attendance) and the group notes sit in the normal Notes list beside individual notes.
14. **The portal adds no new section.** The group lives under Appointments: the next sessions, "I can't make it", and the member's own attendance. Leaders are named; other members and the group's size are not.

Copy follows `pablo/docs/reference/copy-style.md`: clients not patients, no gendered pronouns (notes use the name or "they"), "Sign and lock" as the app already says, no sentence that recites what will not happen, and no "ready" or "done" claim that is not a count of real rows.

## Where the canvas departs from the live app, on purpose

- **Buttons and pills are at least 44px tall** (the canvas format requires it); the app's buttons are 36px. Worth adopting for the attendance pills at least, since that screen is used on a tablet in a room.
- **The "Pablo" wordmark and active menu item use `#8E6220`** (primary-800) instead of primary-600/700, which fail 4.5:1 contrast on white. All other colors, radii and fonts are the app's (`frontend/app/globals.css`, Warm Paper; calendar colors from `calendar/editorial/editorial.css`).
- **The calendar artboard is 1440 wide** so a week column can hold "8 of 8 members" on one line. At 1280 the count needs a shorter form ("8 of 8").
- **"Open note" on every row of Review opens the same example artboard** (Dana's note). In the product each opens its own.
- **Edit group, Add to waitlist (group home), Try again and Send a pay link are drawn, not wired.**

## What the backend needs

### Data model sketch (per-tenant tables)

```
groups
  id, name, kind (therapy|education|skills), capacity, fee_cents,
  place (in_person|video), room, video_provider, video_link,
  recurrence (frequency, weekday, start_time, duration_minutes, starts_on, ends_on|session_count),
  note_shape (summary_and_member_note | summary_and_attendance),
  status (active|ended), created_by, created_at

group_leaders
  group_id, user_id, role (lead|co_lead)

group_memberships
  id, group_id, patient_id, status (active|waitlisted|left),
  waitlist_position, joined_at, left_at, fee_override_cents

group_sessions                      -- one occurrence; has NO patient_id
  id, group_id, start_at, end_at, status (scheduled|in_progress|ended|cancelled),
  audio_path, transcript, transcription_job_metadata,
  summary (topics, exercises, plan), summary_status (draft|signed),
  signed_by, signed_at

group_session_speakers              -- who each voice in the recording is
  group_session_id, speaker_label, patient_id|leader_user_id|null, confirmed_by

group_attendance                    -- one row per member per occurrence
  group_session_id, patient_id, status (present|late|absent|excused),
  arrived_at, excused_source (portal|clinician), marked_by, marked_at

therapy_sessions (existing)         -- one row per member who came
  + group_session_id (nullable FK)  -- session_type = 'group'; transcript stays EMPTY

notes (existing)                    -- one per member, new built-in type "group progress note":
                                    --   group_summary (copied from the signed summary, locked),
                                    --   participation, response, plan

patient_charges (existing)
  + group_session_id (soft reference, like appointment_id)
  + kind 'missed_session_fee'

scheduling_policy (existing)
  + missed_session_fee_cents        -- cancel_cutoff_hours already exists (24)
```

### Rules the model has to enforce

1. **The room recording and transcript live on `group_sessions` only.** A member's `therapy_sessions` row never holds the room transcript, because chart exports and the transcript viewer read that column. This is the single most important privacy line in the build.
2. **Drafting is privacy by construction, not by instruction.** One model call writes the shared summary and is told to name no one. Then one call per member receives only that member's own attributed speech, the leaders' speech and the shared summary. It is never given another member's words, so it has nothing to leak. Segments Pablo cannot attribute go to the "who said this" question, not into anyone's note.
3. **A deterministic name check, not a model, guards every save and every sign:** the shared summary against all roster names, each member note against the other members' names (first, last, preferred). The "No member is named" chip is the result of that check.
4. **Leaders need chart access to their members.** Adding a member should give each leader a co-treating grant on that client (`patient_clinicians`), and removing one should end it, with the usual audit entries.
5. **`group_sessions` has no `patient_id`, so the inferred row-level policy does not cover it.** It needs an explicit policy (leaders and practice admins). `group_memberships` and `group_attendance` carry `patient_id` and get the standard policy.
6. **A leader's calendar must not double-book.** The exclusion constraint is per appointment row. Either the group session writes a busy marker the constraint can see, or the overlap check in `SchedulingService` also reads `group_sessions`.
7. **Recording needs every present member's agreement** (`client_ai_consent`). One member without it means the room is not recorded and notes are written by hand. The session screen states the count it read ("All 8 members have agreed to recording").
8. **Batch charging follows the existing ledger rule:** write every row as pending first, then call the card processor one row at a time, never holding a database connection across the call. One failure does not stop the others.
9. **Patient-facing endpoints return only the caller's own membership, sessions and attendance,** plus the group's name, time, place and leader names. No roster, no count.
10. **Crisis and risk content is not auto-drafted** (existing product rule). In a group note the section is left for the leader and the note stays out of the batch.
11. **Package credits depend on the programs and packages work**. Until it exists, the Fee field's second line and the "Package credit" rows should not ship; the charge row falls back to card or balance.

### Suggested order of build

- **Step 1, no AI:** groups, members, waitlist, one calendar block, attendance, a typed shared summary, a typed line per member, batch sign, absence entries, chart and portal views.
- **Step 2:** batch charges and the missed-session rule.
- **Step 3:** one room recording to drafted summary and member notes, with the speaker question. This is the part with real technical risk (one microphone, many voices).

## What exists in code to build on

Paths are relative to the repository root.

| Need | Already there |
|---|---|
| "Group" as a session type; the group service code | `backend/app/models/enums.py:64` (`SessionType.GROUP`), `backend/app/claims/service_codes.py:28` (90853) |
| Appointments, recurrence, overlap rule | `backend/app/db/models.py:2517` (`AppointmentRow`), `backend/app/scheduling_engine/services/recurrence.py`, `scheduling.py`; request models `backend/app/models/scheduling.py:99` |
| Appointment types and fees, per-client rate | `backend/app/db/models.py:2875` (`AppointmentTypeRow`), `backend/app/scheduling_engine/services/rate_resolver.py`, `frontend/src/components/payments/ClientRateSection.tsx` |
| Notice period and late-cancel record (no fee amount yet) | `backend/app/db/models.py:2981` (`SchedulingPolicyRow.cancel_cutoff_hours`), `late_cancellation` and `cancelled_by` on appointments, `scheduling_engine/services/scheduling_policy.py` |
| Waitlist | `backend/app/db/models.py:2751` (`WaitlistEntryRow`), `backend/app/waitlist/`, `backend/app/routes/waitlist.py`, `frontend/src/components/waitlist/` |
| Sessions, notes, signing, addenda | `backend/app/db/models.py:220` (`TherapySessionRow`), `:271` (`NoteRow`), `:346` (`NoteSignatureRow`); `backend/app/notes/registry.py`, `builtin.py`, `session_formats.py` (BIRP already names group work), `practice_types.py` |
| Transcription with speaker labels | `backend/app/services/assemblyai_transcription_service.py:333`, `backend/app/models/transcript.py:27` |
| Recording consent | `backend/app/services/client_ai_consent.py`, `frontend/src/components/sessions/RecordingConsentDialog.tsx`, `NoteConsentLine.tsx` |
| Starting a recording from the web app | `frontend/src/components/dashboard/StartSessionButton.tsx`, `backend/app/routes/launch.py` (hands off to the desktop app) |
| Card on file, charges, balances | `backend/app/payments/charge.py`, `balance.py`; `backend/app/db/models.py:4357` (`PatientChargeRow`); `frontend/src/components/payments/ChargeCardSection.tsx` |
| Chart access roles | `backend/app/db/models.py:515` (`PatientClinicianRow`), `backend/app/patients/seen_by.py` |
| Row-level policy inference | `backend/app/db/rls_inference/table.py:99` |
| Side menu slot | `frontend/src/components/layout/sidebarExtensions.ts` (add after `/dashboard/patients`) |
| Calendar block, peek, status ramp | `frontend/src/components/calendar/editorial/EditorialEventCard.tsx`, `EditorialEventPeek.tsx`, `status.ts`, `editorial.css` |
| The one-client sheet that says "Group" today | `frontend/src/components/calendar/AppointmentModal.tsx:65` |
| Today row | `frontend/src/components/dashboard/TodayPanel.tsx` (`AppointmentRow`) |
| Review page, sign button | `frontend/app/(dashboard)/dashboard/sessions/[id]/page.tsx`, `frontend/src/components/sessions/FinalizeButton.tsx`, `NoteViewer.tsx` |
| Chart tabs and notes list | `frontend/src/components/patients/PatientChartTabs.tsx`, `PatientSummary.tsx` |
| Portal appointments | `frontend/src/components/portal/appointments/` (`PortalAppointments.tsx`, `AppointmentsList.tsx`), `frontend/src/components/portal-shell/modules.tsx`, `backend/app/routes/patient_appointments.py`, `backend/app/portal/modules.py` |
| Supervision and co-signing, if a registered counselor leads | `backend/app/routes/supervision.py` |

## Open questions

1. **Menu:** Groups as its own item (as drawn), or hidden until a practice creates its first group?
2. **Who said what.** In an in-person room there is one microphone. The design asks the leader when Pablo is unsure and remembers nothing about voices between sessions. Remembering voices would cut the questions but is a voiceprint, which is a bigger consent and legal step. Is "ask when unsure" acceptable for a first version, and how many questions per session is too many?
3. **A member who has not agreed to recording.** Drawn rule: the room is not recorded and notes are typed. Agreed? The alternative (record anyway and leave that member out) still captures their voice.
4. **Who signs.** One leader signs all notes (drawn). Should a co-leader co-sign? If a registered counselor leads, should the notes route through supervision?
5. **Missed-session fee.** Drawn: ticked by default, one tap to waive, excused means no fee. Is on-by-default right? Does a member on a package lose a credit when they miss without notice?
6. **When to charge.** Drawn: after signing, on its own screen. Would a leader rather charge at the end of the session, or have it happen on signing with no extra step?
7. **Education groups.** Is "shared summary plus attendance line, no personal note" acceptable as a record for a class, or does every member always need their own lines?
8. **Fixed-length programs.** A 12-week program is a group with an end date and probably a prepaid price. The design shows "Week 5 of 12" on a card but the setup page only says "No end date". This should be designed together with packages.
9. **Drop-ins and make-ups.** A client attending once, or making up a missed week in another group. Left out of this pass.
10. **Editing the shared summary after signing.** One addendum that appears in every member's note, or locked for good?
11. **Video groups.** Members see each other's names on the video service itself. Do we tell leaders to set first-name-only display, or is that outside Pablo?
12. **Group size in the portal.** Hidden as drawn. Some practices like to say "small group of 8". Leave to the practice's own words?
13. **Superbills.** Each member's superbill needs the group line (90853 for therapy groups). Education and skills groups may not be billable to a plan at all; should the superbill offer them?

## How the canvas was checked

- Every artboard was rendered in headless Chromium at its board width with a small stand-in for the canvas runtime (it handles `sc-if`, `sc-for`, `{{ }}` lookups, `onClick`, `setState`). Heights in `canvas.json` are measured from those renders. Fonts loaded from Google Fonts.
- Interactive states were clicked through: attendance marks and end of session, answering the speaker question and signing, the name replacement, removing a member and filling the place, filling a new group into its waitlist, waiving the fee and charging, the portal's "I can't make it".
- Checked by script: every element closed, every attribute quoted, no button inside a link, no images, iframes or data URIs, every `{{ }}` is a plain dotted lookup, no lookup inside a `style`, every artboard link points at a file on the canvas, no sideways scroll at 390px.
- **Not checked:** the real canvas runtime. Nothing was published. If an artboard misbehaves after publishing, the likeliest causes are the `sc-for` lists in `GroupNew` (the only artboard that uses them, one of them inside an `sc-if`) and three-level lookups such as `{{ st.dana.isPresent }}`.
- The generator that wrote the artboards is kept beside the canvas in `generator/` (`python3 build.py` rewrites `canvas/project/`; `measure.sh` re-measures heights; `validate.py` runs the checks). The `.dc.html` files stand alone without it, and `generator/` is not part of what gets published.

## Build pieces (first version)

Tracked under PABLO-cpzq.

| Piece | Bead |
|---|---|
| Tables | PABLO-cpzq.1 |
| Groups API | PABLO-cpzq.2 |
| Groups menu, setup page, group home | PABLO-cpzq.3 |
| Calendar block and Today row | PABLO-cpzq.4 |
| Run the session (attendance) | PABLO-cpzq.5 |
| Notes backend: note type, batch sign, name check, drafting seam | PABLO-cpzq.6 |
| Notes screens: enter lines, review and sign | PABLO-cpzq.7 |
| Charges review and missed-session fee | PABLO-cpzq.8 |
| Member chart and portal | PABLO-cpzq.9 |
