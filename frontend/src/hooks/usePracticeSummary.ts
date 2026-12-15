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
  const first = (y: number, m: number) => `${y}-${String(m).padStart(2, "0")}-01`
  const next = month === 12 ? first(year + 1, 1) : first(year, month + 1)
  return {
    start: new Date(zonedInstant(first(year, month), 0, timeZone)).toISOString(),
    end: new Date(zonedInstant(next, 0, timeZone)).toISOString(),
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
