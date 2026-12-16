// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** Words the groups screens share: kinds, places, the weekly time, and attendance labels. */

import { zonedInstant } from "@/components/calendar/editorial/schedule"
import { civilDate, clockToMinutes } from "@/lib/dates"
import type { SessionWords } from "@/lib/peopleTerm"
import type {
  AttendanceMark,
  AttendanceStatus,
  CalendarGroupSession,
  Group,
  GroupKind,
} from "@/types/groups"

export const KINDS: { value: GroupKind; label: string; notes: string }[] = [
  { value: "therapy", label: "Therapy", notes: "A shared summary and a short note for each member." },
  {
    value: "education",
    label: "Education",
    notes: "A shared summary and an attendance line for each member.",
  },
  { value: "skills", label: "Skills", notes: "A shared summary and a short note for each member." },
]

export const WEEKDAYS = [
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
  "Sunday",
]

export function kindLabel(kind: GroupKind): string {
  return KINDS.find((k) => k.value === kind)?.label ?? kind
}

/** "6:00 PM" from "18:00:00". */
export function clockTime(startTime: string): string {
  const [h, m] = startTime.split(":").map(Number)
  return new Date(2000, 0, 1, h, m).toLocaleTimeString(undefined, {
    hour: "numeric",
    minute: "2-digit",
  })
}

/** "Tuesdays at 6:00 PM". */
export function weeklyTime(group: Pick<Group, "weekday" | "start_time">): string {
  return `${WEEKDAYS[group.weekday]}s at ${clockTime(group.start_time)}`
}

/** The next meeting from `now` on the group's own calendar, or null when the group has ended or runs out. */
export function nextMeeting(
  group: Pick<Group, "status" | "weekday" | "start_time" | "starts_on" | "ends_on" | "time_zone">,
  now: Date,
): Date | null {
  if (group.status === "ended") return null
  const minute = clockToMinutes(group.start_time) ?? 0
  const today = civilDate(now, group.time_zone)
  const first = today < group.starts_on ? group.starts_on : today
  // A week and a day: today's meeting may already have started.
  for (let i = 0; i < 8; i++) {
    const [y, m, d] = first.split("-").map(Number)
    const day = new Date(Date.UTC(y, m - 1, d + i))
    // JS weeks start on Sunday; the API's start on Monday.
    if ((day.getUTCDay() + 6) % 7 !== group.weekday) continue
    const date = day.toISOString().slice(0, 10)
    const at = new Date(zonedInstant(date, minute, group.time_zone))
    if (at < now) continue
    return group.ends_on && date > group.ends_on ? null : at
  }
  return null
}

/** "6 of 8 members" once marks exist, "8 members" before; `short` drops the word. */
export function memberCount(
  session: Pick<CalendarGroupSession, "status" | "present_count" | "active_count">,
  short = false,
): string {
  const word = short ? "" : session.active_count === 1 ? " member" : " members"
  return session.status === "scheduled"
    ? `${session.active_count}${word}`
    : `${session.present_count} of ${session.active_count}${word}`
}

export const MARK_WORDS: Record<AttendanceStatus, string> = {
  present: "Came",
  late: "Came late",
  absent: "Missed",
  excused: "Excused",
}

const came = (s: AttendanceStatus) => s === "present" || s === "late"

/** The short line beside a member's last marks: the run they are on now. */
export function attendanceLabel(recent: AttendanceMark[], visit: SessionWords): string {
  if (recent.length === 0) return `No ${visit.many} yet`
  let run = 0
  const last = came(recent[recent.length - 1].status)
  for (let i = recent.length - 1; i >= 0 && came(recent[i].status) === last; i--) run++
  if (last) return run === 1 ? "Came last time" : `${run} in a row`
  return run === 1 ? "Missed the last one" : `Missed the last ${run}`
}
