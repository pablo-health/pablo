// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** One line of words for an availability rule, as the settings and the calendar show it. */

import { MEDIUM_DATE, formatCivilDate } from "@/lib/dates"
import { formatClockTime } from "@/lib/workingHours"
import type { SessionWords } from "@/lib/peopleTerm"
import type { AvailabilityRule } from "@/types/availability"

export const DAY_OPTIONS = [
  { value: 0, label: "Monday" },
  { value: 1, label: "Tuesday" },
  { value: 2, label: "Wednesday" },
  { value: 3, label: "Thursday" },
  { value: 4, label: "Friday" },
  { value: 5, label: "Saturday" },
  { value: 6, label: "Sunday" },
]

function dayLabel(day: unknown): string {
  return DAY_OPTIONS.find((d) => d.value === Number(day))?.label ?? "Unknown day"
}

export const WEEKDAYS = "0,1,2,3,4"

/** "9:00 AM – 5:00 PM", the way the hours grid shows a range. */
function timeRange(start: unknown, end: unknown): string {
  return `${formatClockTime(String(start))} – ${formatClockTime(String(end))}`
}

const ONE_DAY: Intl.DateTimeFormatOptions = { weekday: "short", month: "short", day: "numeric", year: "numeric" }

/** "Thu, Jan 21, 2027" for a "2027-01-21" date. */
export function oneDay(date: string): string {
  return formatCivilDate(date, ONE_DAY, "en-US")
}

function civil(value: unknown): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(value))
  return match ? new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3])) : null
}

/**
 * The days a time-off rule covers, in words: "Thu, Jan 21, 2027" for one day,
 * "Jan 21 – 28, 2027" for a range. Anything that is not a date shows as given.
 */
export function timeOffDates(rule: AvailabilityRule): string {
  const p = rule.params
  if (rule.rule_type === "block_specific_dates") {
    const dates = Array.isArray(p.dates) ? p.dates : []
    return dates.map((d) => oneDay(String(d))).join(" · ")
  }
  if (rule.rule_type !== "block_date_range") return ""
  const start = civil(p.start_date)
  const end = civil(p.end_date)
  if (!start || !end) return `${p.start_date} – ${p.end_date}`
  if (start.getTime() === end.getTime()) return oneDay(String(p.start_date))
  return new Intl.DateTimeFormat("en-US", MEDIUM_DATE).formatRange(start, end)
}

export function summarize(rule: AvailabilityRule, visit: SessionWords): string {
  const p = rule.params
  switch (rule.rule_type) {
    case "working_hours":
      return `${dayLabel(p.day_of_week)} · ${timeRange(p.start, p.end)}`
    case "block_day_of_week":
      return `${dayLabel(p.day_of_week)} blocked`
    case "block_time_range":
      return `${timeRange(p.start, p.end)} blocked every day`
    case "max_per_day": {
      const max = Number(p.max)
      return `Max ${max} appointment${max === 1 ? "" : "s"} per day`
    }
    case "max_per_week": {
      const max = Number(p.max)
      return `Max ${max} appointment${max === 1 ? "" : "s"} per week`
    }
    case "buffer_before":
      return `${p.minutes} min buffer before every appointment`
    case "buffer_after":
      return `${p.minutes} min buffer after every appointment`
    case "block_date_range":
    case "block_specific_dates":
      return `${timeOffDates(rule)} blocked`
    case "session_defaults": {
      const parts: string[] = []
      if (p.duration_minutes != null) parts.push(`${p.duration_minutes} min ${visit.many}`)
      if (p.alignment === "hour") parts.push("on the hour")
      if (p.alignment === "half_hour") parts.push("on the half hour")
      return parts.length > 0 ? parts.join(", ") : "No scheduling defaults set"
    }
    case "floating_block": {
      const days = Array.isArray(p.days_of_week) ? p.days_of_week.map(Number) : []
      const when =
        days.join(",") === WEEKDAYS
          ? "weekdays"
          : days.length === 7
            ? "every day"
            : days.map((d) => dayLabel(d)).join(", ")
      return `${p.label}: ${p.duration_minutes} min free between ${timeRange(p.window_start, p.window_end)}, ${when}`
    }
    default:
      return ""
  }
}
