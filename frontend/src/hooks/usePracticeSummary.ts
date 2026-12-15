// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { zonedInstant } from "@/components/calendar/editorial/schedule"
import { getPracticeSummary, type PracticeSummaryWindow } from "@/lib/api/practiceOverview"
import { queryKeys } from "@/lib/api/queryKeys"
import { civilDate } from "@/lib/dates"
import { useAuthQuery } from "./useAuthQuery"
import { useUserTimeZone } from "./usePreferences"

/** Notes count as late this many days after their session (the endpoint's default). */
const NOTE_DAYS = 3

/** The calendar month `now` falls in, in `timeZone`, from its first midnight to the next month's. */
export function currentMonthWindow(timeZone: string, now: Date = new Date()): PracticeSummaryWindow {
  const [year, month] = civilDate(now, timeZone).split("-").map(Number)
  // zonedInstant goes through Date.UTC, so month 13 is next January.
  const first = (m: number) => `${year}-${m}-01`
  return {
    start: new Date(zonedInstant(first(month), 0, timeZone)).toISOString(),
    end: new Date(zonedInstant(first(month + 1), 0, timeZone)).toISOString(),
    noteDays: NOTE_DAYS,
  }
}

/** This month's summary per clinician. It fails with a 403 for anyone but the owner or an admin. */
export function usePracticeSummary() {
  const month = currentMonthWindow(useUserTimeZone())
  return useAuthQuery({
    queryKey: queryKeys.practiceSummary.window(month.start, month.end, month.noteDays),
    queryFn: () => getPracticeSummary(month),
    staleTime: 60 * 1000,
  })
}
