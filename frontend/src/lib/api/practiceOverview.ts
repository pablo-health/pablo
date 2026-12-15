// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The whole practice, for its owner and admins. Anyone else gets a 403.
 *
 * `GET /api/practice/summary` — counts and sums per clinician over a window,
 * with no client names or ids.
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
