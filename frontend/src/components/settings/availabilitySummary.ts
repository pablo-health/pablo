// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** One line of words for an availability rule, as the settings and the calendar show it. */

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
      return `${p.start_date} to ${p.end_date} blocked`
    case "block_specific_dates":
      return `${(Array.isArray(p.dates) ? p.dates : []).join(", ")} blocked`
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
