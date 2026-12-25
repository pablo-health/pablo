// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * How much of colleagues' calendars each clinician sees. Both calls are the
 * practice owner's and its admins'; anyone else gets a 403.
 *
 * `GET /api/practice/calendar-visibility` — every clinician and their level,
 * `PUT /api/practice/calendar-visibility/{user_id}` — set one clinician's level.
 */

import { get, put } from "./client"

/** `availability` shows a colleague's visits as busy times; `full` names a client the viewer has the chart of. */
export type CalendarVisibilityLevel = "off" | "availability" | "full"

export interface ClinicianCalendarVisibility {
  user_id: string
  name: string | null
  email: string
  level: CalendarVisibilityLevel
  /** The owner or an admin, who sees every calendar whatever `level` says. */
  sees_whole_practice: boolean
}

export interface CalendarVisibilityResponse {
  clinicians: ClinicianCalendarVisibility[]
}

export async function fetchCalendarVisibility(token?: string): Promise<CalendarVisibilityResponse> {
  return get<CalendarVisibilityResponse>("/api/practice/calendar-visibility", token)
}

export async function setCalendarVisibility(
  userId: string,
  level: CalendarVisibilityLevel,
  token?: string,
): Promise<CalendarVisibilityResponse> {
  return put<CalendarVisibilityResponse>(
    `/api/practice/calendar-visibility/${userId}`,
    { level },
    token,
  )
}
