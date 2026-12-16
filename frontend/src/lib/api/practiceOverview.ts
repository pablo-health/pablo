// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The whole practice, for its owner and admins. Anyone else gets a 403.
 *
 * `GET /api/practice/summary` — counts and sums per clinician over a window,
 * with no client names or ids.
 * `GET /api/practice/calendar` — every clinician's visits and group meetings
 * over a window, naming a client only where the caller holds a grant on them.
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
  id: string
  kind: "appointment" | "group"
  clinician_ids: string[]
  start_at: string
  end_at: string
  status: string
  /** Set only for a client the caller holds a grant on. */
  patient_id: string | null
  first_name: string | null
  last_name: string | null
  group_name: string | null
}

export interface PracticeCalendar {
  blocks: CalendarBlock[]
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
