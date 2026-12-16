// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { zonedInstant } from "@/components/calendar/editorial/schedule"
import { addDays } from "@/components/portal/appointments/formatting"
import { getPracticeCalendar, type PracticeCalendarWindow } from "@/lib/api/practiceOverview"
import { queryKeys } from "@/lib/api/queryKeys"
import { useAuthQuery } from "./useAuthQuery"

/** The Monday on or before `civil` ("YYYY-MM-DD"). */
export function mondayOf(civil: string): string {
  const weekday = new Date(`${civil}T12:00:00Z`).getUTCDay()
  return addDays(civil, -((weekday + 6) % 7))
}

/** The seven days from `monday`, as civil dates. */
export function weekDays(monday: string): string[] {
  return Array.from({ length: 7 }, (_, i) => addDays(monday, i))
}

/** From `monday`'s midnight in `timeZone` to the next Monday's. */
export function weekWindow(monday: string, timeZone: string): PracticeCalendarWindow {
  const midnight = (civil: string) => new Date(zonedInstant(civil, 0, timeZone)).toISOString()
  return { start: midnight(monday), end: midnight(addDays(monday, 7)) }
}

/** Every clinician's calendar for the week from `monday`. A 403 for anyone but the owner or an admin. */
export function usePracticeCalendar(monday: string, timeZone: string) {
  const week = weekWindow(monday, timeZone)
  return useAuthQuery({
    queryKey: queryKeys.practiceCalendar.window(week.start, week.end),
    queryFn: () => getPracticeCalendar(week),
    staleTime: 60 * 1000,
  })
}
