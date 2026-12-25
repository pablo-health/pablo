// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The whole practice.
 *
 * `GET /api/practice/summary` — counts and sums per clinician over a window,
 * with no client names or ids. The owner's and admins'; anyone else gets a 403.
 * `GET /api/practice/calendar` — every clinician's visits and group meetings
 * over a window, naming a client only where the caller holds a grant on them.
 * Any other clinician sees what the owner or an admin set for them (colleagues'
 * visits as busy times, by default); a 403 with `CALENDAR_OFF` when that is off.
 */

import { get } from "./client"

export interface ClinicianSummary {
  clinician_id: string
  name: string | null
  active_clients: number
  sessions: number
  group_sessions: number
  /** Notes still unsigned some days after their session (`note_days`). */
  unfinalized_notes: number
  open_claims: number
  denied_claims: number
  collected_cents: number
  insurance_paid_cents: number
}

export interface PracticeSummary {
  clinicians: ClinicianSummary[]
  unattributed_collected_cents: number
}

export interface PracticeSummaryWindow {
  /** ISO instants; the window is `[start, end)`. */
  start: string
  end: string
  noteDays: number
}

export async function getPracticeSummary(
  { start, end, noteDays }: PracticeSummaryWindow,
  token?: string,
): Promise<PracticeSummary> {
  const params = new URLSearchParams({ start, end, note_days: String(noteDays) })
  return get<PracticeSummary>(`/api/practice/summary?${params}`, token)
}

export interface CalendarBlock {
  /** Null on a busy block. */
  id: string | null
  /** `busy`: a colleague's time, saying only who and when. */
  kind: "appointment" | "group" | "busy"
  clinician_ids: string[]
  start_at: string
  end_at: string
  status: string | null
  /** Set only for a client the caller holds a grant on. */
  patient_id: string | null
  first_name: string | null
  last_name: string | null
  group_name: string | null
  /** The caller covers this visit's client, so may start its session. */
  covered: boolean
}

export interface CalendarClinician {
  clinician_id: string
  name: string | null
}

export interface PracticeCalendar {
  blocks: CalendarBlock[]
  /** The clinicians whose calendars the caller sees. */
  clinicians: CalendarClinician[]
}

/** ISO instants with a UTC offset; the window is `[start, end)`, at most 62 days. */
export interface PracticeCalendarWindow {
  start: string
  end: string
}

export async function getPracticeCalendar(
  { start, end }: PracticeCalendarWindow,
  token?: string,
): Promise<PracticeCalendar> {
  const params = new URLSearchParams({ start, end })
  return get<PracticeCalendar>(`/api/practice/calendar?${params}`, token)
}
